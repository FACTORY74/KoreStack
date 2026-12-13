from __future__ import annotations

# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Shared FastAPI route helpers for KoreStack services.
#
# Keeps every service from reimplementing the same suite-shell endpoints:
#   - /__endpoint_manifest
#   - /suite-config.js
#   - /ui-elements/assets/{asset_path:path}
# MARK: FUNCTIONS
# Function inventory:
# - register_endpoint_manifest: Registers endpoint manifest for this module.
# - endpoint_manifest: Implements the endpoint manifest operation for this module.
# - register_suite_config_js: Registers suite config js for this module.
# - suite_config_js: Implements the suite config js operation for this module.
# - register_ui_elements_assets: Registers ui elements assets for this module.
# - serve_ui_elements_asset: Serves ui elements asset for this module.
# - register_suite_shell_routes: Registers suite shell routes for this module.
# ====================================================================================================

import json
import logging
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from KoreCommon.endpoint_manifest import build_endpoint_manifest
from KoreCommon.suite_paths import get_suite_urls_map


RouteHost = FastAPI | APIRouter
_LOGGER = logging.getLogger(__name__)
_HTTP_ERROR_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: "invalid_request",
    429: "rate_limited",
    500: "internal_error",
    502: "bad_gateway",
    503: "service_unavailable",
    504: "gateway_timeout",
}


def _error_content(code: str, message: str, details: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    return {"error": error}


def _http_error_code(status_code: int) -> str:
    return _HTTP_ERROR_CODES.get(status_code, "http_error")


def _handle_http_exception(_request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, StarletteHTTPException):
        raise exc
    detail = exc.detail
    if isinstance(detail, dict):
        code = str(detail.get("code") or _http_error_code(exc.status_code))
        message = str(detail.get("message") or "Request failed")
        details = detail.get("details")
    else:
        code = _http_error_code(exc.status_code)
        message = str(detail)
        details = None
    return JSONResponse(
        status_code=exc.status_code,
        content=_error_content(code, message, details),
        headers=exc.headers,
    )


def _handle_validation_exception(_request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, RequestValidationError):
        raise exc
    details = [
        {
            "location": list(error.get("loc", ())),
            "message": str(error.get("msg") or "Invalid value"),
            "type": str(error.get("type") or "value_error"),
        }
        for error in exc.errors()
    ]
    return JSONResponse(
        status_code=422,
        content=_error_content("invalid_request", "Request validation failed", details),
    )


def _handle_unexpected_exception(_request: Request, exc: Exception) -> JSONResponse:
    _LOGGER.error(
        "Unhandled service API error",
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    return JSONResponse(
        status_code=500,
        content=_error_content("internal_error", "Internal server error"),
    )


def _register_service_contracts(app: FastAPI) -> None:
    if getattr(app.state, "service_contracts_registered", False):
        return
    app.state.service_contracts_registered = True
    app.add_exception_handler(StarletteHTTPException, _handle_http_exception)
    app.add_exception_handler(RequestValidationError, _handle_validation_exception)
    app.add_exception_handler(Exception, _handle_unexpected_exception)

    original_openapi = app.openapi

    def service_openapi() -> dict[str, Any]:
        if app.openapi_schema is not None:
            return app.openapi_schema

        schema = original_openapi()
        schema.setdefault("info", {})["version"] = "unversioned"
        components = schema.setdefault("components", {}).setdefault("schemas", {})
        components["ServiceError"] = {
            "type": "object",
            "required": ["error"],
            "properties": {
                "error": {"$ref": "#/components/schemas/ServiceErrorDetail"},
            },
        }
        components["ServiceErrorDetail"] = {
            "type": "object",
            "required": ["code", "message"],
            "properties": {
                "code": {"type": "string"},
                "message": {"type": "string"},
                "details": {},
            },
        }
        error_response = {
            "description": "Structured service error",
            "content": {
                "application/json": {
                    "schema": {"$ref": "#/components/schemas/ServiceError"},
                },
            },
        }
        for path_item in schema.get("paths", {}).values():
            for operation in path_item.values():
                if not isinstance(operation, dict):
                    continue
                responses = operation.get("responses")
                if not isinstance(responses, dict):
                    continue
                for response_code, response in responses.items():
                    try:
                        is_error = int(response_code) >= 400
                    except (TypeError, ValueError):
                        is_error = response_code == "default"
                    if is_error:
                        description = (
                            response.get("description", error_response["description"])
                            if isinstance(response, dict)
                            else error_response["description"]
                        )
                        responses[response_code] = {**error_response, "description": description}
                responses.setdefault("default", error_response)
                for method, policy in {
                    "get": "read_only",
                    "head": "read_only",
                    "options": "read_only",
                    "put": "operation_defined_idempotency",
                    "delete": "operation_defined_idempotency",
                    "post": "not_retryable",
                    "patch": "not_retryable",
                }.items():
                    if method in path_item:
                        path_item[method]["x-kore-call-policy"] = {
                            "timeout": "finite_and_operation_appropriate",
                            "retry": (
                                "bounded_with_backoff"
                                if policy == "read_only"
                                else "do_not_retry_after_uncertain_outcome"
                            ),
                            "idempotency": policy,
                        }

        app.openapi_schema = schema
        return schema

    app.openapi = service_openapi


def register_endpoint_manifest(
    app: RouteHost,
    *,
    service_key: str,
    service_label: str,
    readiness_getter: Callable[[], dict[str, Any]] | None = None,
) -> None:
    if isinstance(app, FastAPI):
        _register_service_contracts(app)

    @app.get("/__endpoint_manifest", include_in_schema=False)
    def endpoint_manifest() -> dict:
        return build_endpoint_manifest(app, service_key=service_key, service_label=service_label)

    @app.get("/health/live", include_in_schema=False)
    def health_live() -> dict[str, str]:
        return {"service": service_key, "status": "alive"}

    @app.get("/health/ready", include_in_schema=False)
    def health_ready(response: Response) -> dict[str, Any]:
        readiness = readiness_getter() if readiness_getter is not None else {}
        status = str(readiness.get("status") or "ready").strip().lower()
        if status not in {"ready", "degraded", "starting", "unready"}:
            status = "reachable"
        response.status_code = 503 if status in {"starting", "unready"} else 200
        return {**readiness, "service": service_key, "status": status}

def register_suite_config_js(app: RouteHost, *, urls_getter: Callable[[], dict[str, str]] = get_suite_urls_map) -> None:
    @app.get("/suite-config.js", include_in_schema=False)
    def suite_config_js() -> Response:
        urls = json.dumps(urls_getter())
        return Response(
            content     = f"window.__koreSuiteUrls = {urls};",
            media_type  = "application/javascript",
            headers     = {"Cache-Control": "no-store"},
        )


def register_ui_elements_assets(app: RouteHost, assets_dir: Path | str) -> None:
    root = Path(assets_dir).resolve()

    @app.get("/ui-elements/assets/{asset_path:path}", include_in_schema=False)
    def serve_ui_elements_asset(asset_path: str) -> FileResponse:
        candidate = (root / asset_path).resolve()
        if candidate != root and root not in candidate.parents:
            raise HTTPException(status_code=404, detail="Asset not found")
        if not candidate.exists() or not candidate.is_file():
            raise HTTPException(status_code=404, detail="Asset not found")
        return FileResponse(str(candidate), headers={"Cache-Control": "no-store"})


def register_suite_shell_routes(
    app: RouteHost,
    *,
    service_key: str,
    service_label: str,
    ui_elements_assets_dir: Path | str | None = None,
    urls_getter: Callable[[], dict[str, str]] = get_suite_urls_map,
    readiness_getter: Callable[[], dict[str, Any]] | None = None,
) -> None:
    register_endpoint_manifest(
        app,
        service_key=service_key,
        service_label=service_label,
        readiness_getter=readiness_getter,
    )
    register_suite_config_js(app, urls_getter=urls_getter)
    if ui_elements_assets_dir is not None:
        register_ui_elements_assets(app, ui_elements_assets_dir)


__all__ = [
    "register_endpoint_manifest",
    "register_suite_config_js",
    "register_ui_elements_assets",
    "register_suite_shell_routes",
]
