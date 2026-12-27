# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Scratchpad Datasets runtime for KoreAgent.
#
# Datasets are session-scoped structured working sets stored alongside the existing string
# scratchpad. Small datasets persist inline inside the KoreChat scratchpad JSON; larger ones spill
# over to a local SQLite store while a compact manifest stays in the persisted session payload.
# MARK: FUNCTIONS
# Function inventory:
# - _resolve_session_id: Implements the  resolve session id operation for this module.
# - _utc_now: Implements the  utc now operation for this module.
# - _validate_name: Implements the  validate name operation for this module.
# - _session_map: Implements the  session map operation for this module.
# - _coerce_records: Implements the  coerce records operation for this module.
# - _get_koredata_gateway_base_url: Implements the  get koredata gateway base url operation for this module.
# - _fetch_full_text_payload: Implements the  fetch full text payload operation for this module.
# - _expand_records_with_full_text: Implements the  expand records with full text operation for this module.
# - _infer_schema: Implements the  infer schema operation for this module.
# - _new_dataset_id: Implements the  new dataset id operation for this module.
# - _history_entry: Implements the  history entry operation for this module.
# - _serialized_size: Implements the  serialized size operation for this module.
# - _derive_storage_mode: Implements the  derive storage mode operation for this module.
# - _manifest: Implements the  manifest operation for this module.
# - _inline_entry: Implements the  inline entry operation for this module.
# - _ensure_loaded: Implements the  ensure loaded operation for this module.
# - _get_dataset: Implements the  get dataset operation for this module.
# - _project_record: Implements the  project record operation for this module.
# - _derive_name: Implements the  derive name operation for this module.
# - _coerce_non_negative_int: Implements the  coerce non negative int operation for this module.
# - _select_records: Implements the  select records operation for this module.
# - _normalise_koredocs_folder: Implements the  normalise koredocs folder operation for this module.
# - _normalise_koredoc_name: Implements the  normalise koredoc name operation for this module.
# - _format_export_value: Implements the  format export value operation for this module.
# - _dataset_records_to_markdown: Implements the  dataset records to markdown operation for this module.
# - _auto_name: Implements the  auto name operation for this module.
# - _coerce_source_args: Implements the  coerce source args operation for this module.
# - coerce_persisted_values_payload: Coerces persisted Working Data values for this module.
# - coerce_persisted_collections_payload: Coerces persisted Working Data collections for this module.
# - hydrate_working_data_state: Restores persisted Working Data into its runtime stores.
# - _write_dataset: Implements the  write dataset operation for this module.
# - _save_dataset_internal: Implements the  save dataset internal operation for this module.
# - get_prompt_collection_manifests: Returns prompt Working Data collection manifests for this module.
# - get_persisted_collections_payload: Returns persisted Working Data collections for this module.
# - _coerce_history_items: Implements the  coerce history items operation for this module.
# - _coerce_schema: Implements the  coerce schema operation for this module.
# - _restore_dataset_entry: Implements the  restore dataset entry operation for this module.
# - restore_persisted_datasets: Implements the restore persisted datasets operation for this module.
# - clear_session_datasets: Clears session datasets for this module.
# - delete_session_datasets: Deletes session datasets for this module.
# - dataset_clear: Implements the dataset clear operation for this module.
# - _format_manifest_line: Implements the  format manifest line operation for this module.
# - _missing_spillover_error: Implements the  missing spillover error operation for this module.
# - _json_dataset_error: Implements the  json dataset error operation for this module.
# - dataset_save: Implements the dataset save operation for this module.
# - dataset_rename: Implements the dataset rename operation for this module.
# - dataset_list: Implements the dataset list operation for this module.
# - dataset_inspect: Implements the dataset inspect operation for this module.
# - dataset_get: Implements the dataset get operation for this module.
# - dataset_write_koredoc: Implements the dataset write koredoc operation for this module.
# - dataset_expand_full_text: Implements the dataset expand full text operation for this module.
# - dataset_delete: Implements the dataset delete operation for this module.
# - _apply_drop_predicate: Implements the  apply drop predicate operation for this module.
# - _compare: Implements the  compare operation for this module.
# - dataset_drop_where: Implements the dataset drop where operation for this module.
# - _extract_first_json_object: Implements the  extract first json object operation for this module.
# - _call_filter_llm: Implements the  call filter llm operation for this module.
# - dataset_filter: Implements the dataset filter operation for this module.
# - ingest_auto_dataset: Implements the ingest auto dataset operation for this module.
# - auto_route_tool_result: Implements the auto route tool result operation for this module.
# ====================================================================================================

import json
import re
import threading
from datetime import datetime
from datetime import timezone
from functools import lru_cache
from contextvars import ContextVar
from uuid import uuid4

import httpx
from concurrent.futures import ThreadPoolExecutor

from KoreCommon.suite_paths import get_suite_urls_map
from system_skills.WorkingData.collections import store as datasets_store
from sessions.runtime import get_active_session_id


_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")
_DUPLICATE_RE = re.compile(r"^duplicate\s+by\s+([A-Za-z_][A-Za-z0-9_]*)$", re.IGNORECASE)
_MISSING_RE = re.compile(r"^missing\s+field\s+([A-Za-z_][A-Za-z0-9_]*)$", re.IGNORECASE)
_REGEX_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*~=\s*(.+)$")
_CMP_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*([<>])\s*(.+)$")

INLINE_THRESHOLD_BYTES = 50_000
_MANIFEST_HISTORY_LIMIT = 10
_FULL_TEXT_TIMEOUT_SECS = 60.0
_DEFAULT_RECORD_LIMIT   = 5
_DEFAULT_EXCERPT_CHARS  = 1_200
_MAX_RANKED_RECORDS     = 10
_FULL_TEXT_BATCH_SIZE   = 5
_MAX_FULL_TEXT_RECORDS  = 20
_MAX_RANK_CANDIDATES    = 30
_MAX_RANK_PAYLOAD_CHARS = 48_000
_SESSION_DATASETS: dict[str, dict[str, dict]] = {}
_DATASET_LOCK: threading.RLock = threading.RLock()


def _resolve_session_id(session_id: str | None = None) -> str:
    cleaned = str(session_id or "").strip()
    return cleaned or get_active_session_id()


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _validate_name(name: str) -> str:
    cleaned = str(name or "").strip().lower()
    if not cleaned:
        raise ValueError("Dataset name cannot be empty.")
    if not _NAME_RE.match(cleaned):
        raise ValueError(
            f"Dataset name '{name}' contains invalid characters. Use letters, digits, and underscores only."
        )
    return cleaned


def _session_map(session_id: str | None = None) -> dict[str, dict]:
    resolved = _resolve_session_id(session_id)
    with _DATASET_LOCK:
        return _SESSION_DATASETS.setdefault(resolved, {})


def _coerce_records(records: object) -> list[dict]:
    candidate = records
    if isinstance(candidate, str):
        try:
            candidate = json.loads(candidate)
        except Exception as exc:
            raise ValueError(f"records must be valid JSON when passed as a string: {exc}")
    if isinstance(candidate, dict):
        nested = candidate.get("results")
        if isinstance(nested, list):
            candidate = nested
        elif isinstance(candidate.get("records"), list):
            candidate = candidate.get("records")
    if not isinstance(candidate, list):
        raise ValueError("records must be a list of objects")
    normalized: list[dict] = []
    for index, item in enumerate(candidate):
        if not isinstance(item, dict):
            raise ValueError(f"records[{index}] is not an object")
        normalized.append(dict(item))
    return normalized


@lru_cache(maxsize=1)
def _get_koredata_gateway_base_url() -> str:
    return str(get_suite_urls_map().get("koredatagateway") or "").strip().rstrip("/")


def _fetch_full_text_payload(refid: str, *, client: httpx.Client | None = None, base_url: str = "") -> dict:
    resolved_base = str(base_url or _get_koredata_gateway_base_url()).strip().rstrip("/")
    if not resolved_base:
        raise RuntimeError("KoreData gateway URL is not configured.")

    owns_client = client is None
    active_client = client or httpx.Client(timeout=_FULL_TEXT_TIMEOUT_SECS)
    try:
        response = active_client.post(f"{resolved_base}/api/full-text", json={"refid": refid})
    except httpx.HTTPError as exc:
        raise RuntimeError(f"KoreData full-text fetch failed: {exc}") from exc
    finally:
        if owns_client:
            active_client.close()

    if response.status_code != 200:
        raise RuntimeError(f"KoreData full-text fetch failed with HTTP {response.status_code}.")

    try:
        payload = response.json()
    except Exception as exc:
        raise RuntimeError(f"KoreData full-text fetch returned invalid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("KoreData full-text fetch returned a non-object payload.")
    return payload


# One cache per tool loop, shared by direct reads and overlapping ranked collections.
run_full_text = ContextVar("run_full_text", default=None)


def _expand_records_with_full_text(
    records: list[dict],
    *,
    client: httpx.Client | None = None,
    base_url: str = "",
    preserve_failed: bool = False,
) -> tuple[list[dict], list[str]]:
    resolved_base = str(base_url or _get_koredata_gateway_base_url()).strip()
    expanded: list[dict] = []
    failures: list[str] = []
    cache = run_full_text.get()
    if cache is None:
        cache = {}

    def fetch(ref: str) -> tuple[dict, str]:
        try:
            payload = _fetch_full_text_payload(ref, client=client, base_url=resolved_base)
        except (RuntimeError, httpx.HTTPError, OSError) as exc:
            return {}, f"fetch failed: {exc}"
        if payload.get("error"):
            return {}, f"fetch failed: {payload['error']}"
        return payload, ""

    def needs_text(record):
        return not any(str(record.get(k) or "").strip() for k in ("page_text", "body", "content", "text"))

    refs = list(dict.fromkeys(row["artifact_ref"] for row in records
                              if row.get("artifact_ref") and row["artifact_ref"] not in cache and needs_text(row)))
    errors = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for ref, (payload, error) in zip(refs, pool.map(fetch, refs)):
            if error:
                errors[ref] = error
            else:
                cache[ref] = payload
    for index, record in enumerate(records, 1):
        ref = record.get("artifact_ref")
        if not needs_text(record):
            expanded.append(dict(record))
        elif ref in cache:
            expanded.append({**record, **cache[ref], "artifact_ref": ref})
        else:
            failures.append(f"row {index} {errors.get(ref, 'missing artifact_ref')}")
            if preserve_failed:
                expanded.append(dict(record))

    return expanded, failures


def _infer_schema(records: list[dict]) -> list[str]:
    keys: list[str] = []
    seen: set[str] = set()
    for record in records:
        for key in record.keys():
            if key not in seen:
                seen.add(key)
                keys.append(str(key))
    return keys


def _new_dataset_id() -> str:
    return f"ds_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}"


def _history_entry(
    *,
    op: str,
    prompt: str = "",
    kept: int = 0,
    dropped: int = 0,
    fields: list[str] | None = None,
    replaced: bool = False,
) -> dict:
    return {
        "op": op,
        "prompt": (prompt or "")[:200],
        "fields": list(fields or []),
        "kept": int(kept),
        "dropped": int(dropped),
        "replaced": bool(replaced),
        "at": _utc_now(),
    }


def _serialized_size(records: list[dict], history: list[dict], meta: dict) -> int:
    payload = {
        "records": records,
        "history": history,
        "meta": meta,
    }
    return len(json.dumps(payload, ensure_ascii=False))


def _derive_storage_mode(existing_mode: str | None, records: list[dict], history: list[dict], meta: dict) -> str:
    if existing_mode == "spillover":
        return "spillover"
    return "inline" if _serialized_size(records, history, meta) < INLINE_THRESHOLD_BYTES else "spillover"


def _manifest(dataset: dict) -> dict:
    return {
        "dataset_id": dataset["dataset_id"],
        "inline": dataset.get("storage_mode") == "inline",
        "count": int(dataset.get("count", len(dataset.get("records") or []))),
        "schema": list(dataset.get("schema") or []),
        "source_tool": dataset.get("source_tool") or "",
        "source_args": _coerce_source_args(dataset.get("source_args")),
        "parent_dataset_id": dataset.get("parent_dataset_id") or "",
        "created_at": dataset.get("created_at") or "",
        "updated_at": dataset.get("updated_at") or "",
        "auto_named": bool(dataset.get("auto_named")),
        "history_tail": list((dataset.get("history") or [])[-_MANIFEST_HISTORY_LIMIT:]),
    }


def _inline_entry(dataset: dict) -> dict:
    entry = _manifest(dataset)
    entry["records"] = dataset.get("records") or []
    entry["history"] = list(dataset.get("history") or [])
    return entry


def _ensure_loaded(dataset: dict) -> dict:
    if dataset.get("records") is not None:
        return dataset
    loaded = datasets_store.load_dataset(dataset["dataset_id"])
    if loaded is None:
        dataset["missing_spillover"] = True
        raise KeyError(dataset["dataset_id"])
    dataset["records"] = loaded.get("records") or []
    dataset["schema"] = loaded.get("schema") or []
    dataset["source_tool"] = loaded.get("source_tool") or dataset.get("source_tool") or ""
    dataset["source_args"] = loaded.get("source_args")
    dataset["parent_dataset_id"] = loaded.get("parent_dataset_id") or dataset.get("parent_dataset_id") or ""
    dataset["history"] = loaded.get("history") or dataset.get("history") or []
    dataset["created_at"] = loaded.get("created_at") or dataset.get("created_at") or _utc_now()
    dataset["updated_at"] = loaded.get("updated_at") or dataset.get("updated_at") or _utc_now()
    dataset["storage_mode"] = loaded.get("storage_mode") or "spillover"
    dataset["auto_named"] = bool(loaded.get("auto_named"))
    dataset["count"] = len(dataset.get("records") or [])
    dataset.pop("missing_spillover", None)
    return dataset


def _get_dataset(name: str, session_id: str | None = None) -> dict:
    validated = _validate_name(name)
    store = _session_map(session_id)
    with _DATASET_LOCK:
        dataset = store.get(validated)
    if dataset is None:
        raise LookupError(validated)
    try:
        return _ensure_loaded(dataset)
    except KeyError as exc:
        raise FileNotFoundError(str(exc)) from exc


def _project_record(record: dict, fields: list[str] | None, excerpt_chars: int) -> dict:
    excerpt_limit = max(0, int(excerpt_chars or 0))
    if fields:
        projected = {}
        for field in fields:
            if field not in record:
                continue
            value = record.get(field)
            if isinstance(value, str) and excerpt_limit > 0:
                value = value[:excerpt_limit]
            projected[field] = value
    else:
        projected = {}
        visible = ("title", "source", "published_at", "url", "snippet", "artifact_ref")
        if "passage" in record:
            visible += ("passage",)
        if record.get("domain") == "graph":
            visible += ("start", "connection", "end")
        if record.get("route_id"):
            visible += ("route_id", "offset_chars", "citation", "quote", "book_url", "chapter_url", "passage_url")
        if record.get("artifact_ref") or record.get("domain") == "graph":
            visible += ("domain", "id", "captured_at")
            # After enrichment, show the retrieved passage instead of the original search snippet.
            for body_key in ("page_text", "body", "content", "text"):
                if isinstance(record.get(body_key), str) and record[body_key].strip():
                    visible = tuple(key for key in visible if key != "snippet") + (body_key,)
                    break
        for field in visible:
            if field in record:
                value = record.get(field)
                if isinstance(value, str) and excerpt_limit > 0:
                    value = value[:excerpt_limit]
                projected[field] = value
        if not projected:
            for key in list(record.keys())[:5]:
                projected[key] = record.get(key)
    if not projected.keys() & {"snippet", "page_text", "body", "content", "text"}:
        for body_key in ("snippet", "summary", "body", "content", "text"):
            value = record.get(body_key)
            if isinstance(value, str) and value.strip():
                projected["snippet"] = value[:excerpt_limit] if excerpt_limit > 0 else value
                break
    return projected


def _derive_name(base_name: str, suffix: str, session_id: str | None = None) -> str:
    validated_base = _validate_name(base_name)
    store = _session_map(session_id)
    suffix_clean = _validate_name(suffix)
    candidate = f"{validated_base}_{suffix_clean}"
    if candidate not in store:
        return candidate
    index = 2
    while f"{candidate}_{index}" in store:
        index += 1
    return f"{candidate}_{index}"


def _coerce_non_negative_int(value: object, default: int = 0) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def _select_records(
    records: list[dict],
    *,
    indices: list[int] | None = None,
    offset: int = 0,
    limit: int = 0,
    max_records: int = 0,
) -> tuple[list[dict], dict]:
    total = len(records)
    if indices:
        valid_indices = [index for index in indices if isinstance(index, int) and 0 <= index < total]
        selected = [records[index] for index in valid_indices]
        return selected, {
            "selection_mode": "indices",
            "indices": valid_indices,
            "offset": 0,
            "limit": len(valid_indices),
            "returned": len(selected),
            "has_more": False,
            "next_offset": None,
        }

    start = _coerce_non_negative_int(offset)
    page_size = _coerce_non_negative_int(limit) or _coerce_non_negative_int(max_records) or _DEFAULT_RECORD_LIMIT
    end = min(total, start + page_size)
    selected = records[start:end]
    has_more = end < total
    return selected, {
        "selection_mode": "page",
        "indices": [],
        "offset": start,
        "limit": page_size,
        "returned": len(selected),
        "has_more": has_more,
        "next_offset": end if has_more else None,
    }


def _normalise_koredocs_folder(folder_path: str) -> str:
    cleaned = str(folder_path or "").strip().replace("\\", "/").strip("/")
    if not cleaned:
        return ""
    if cleaned.lower() == "koredocs":
        return ""
    if cleaned.lower().startswith("koredocs/"):
        return cleaned.split("/", 1)[1]
    return cleaned


def _normalise_koredoc_name(document_name: str, fallback_name: str) -> str:
    cleaned = str(document_name or "").strip()
    if not cleaned:
        cleaned = fallback_name
    if not cleaned.lower().endswith(".koredoc"):
        cleaned += ".koredoc"
    return cleaned


def _format_export_value(value: object) -> list[str]:
    if value is None:
        return [""]
    if isinstance(value, (dict, list)):
        text = json.dumps(value, indent=2, ensure_ascii=False)
    else:
        text = str(value)
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return normalized.split("\n") or [""]


def _dataset_records_to_markdown(dataset: dict, selected: list[dict], selection: dict, fields: list[str]) -> str:
    lines = [
        f"# {dataset['name']}",
        "",
        f"- dataset_id: {dataset['dataset_id']}",
        f"- total_records: {selection['total_count']}",
        f"- exported_offset: {selection['offset']}",
        f"- exported_records: {selection['returned']}",
        "",
    ]

    start_index = selection["offset"] + 1 if selection["selection_mode"] == "page" else 1
    for ordinal, record in enumerate(selected, start=start_index):
        lines.append(f"## Record {ordinal}")
        for field in fields:
            value_lines = _format_export_value(record.get(field))
            if len(value_lines) == 1:
                lines.append(f"- **{field}:** {value_lines[0]}")
            else:
                lines.append(f"- **{field}:**")
                lines.extend(f"  {line}" for line in value_lines)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _auto_name(source_tool: str, session_id: str | None = None) -> str:
    tool_slug = re.sub(r"[^a-z0-9_]+", "_", (source_tool or "dataset").lower()).strip("_") or "dataset"
    return _derive_name(tool_slug, "1", session_id) if tool_slug in _session_map(session_id) else tool_slug + "_1"


def _coerce_source_args(source_args: object) -> object:
    if isinstance(source_args, str):
        stripped = source_args.strip()
        if not stripped:
            return None
        try:
            return json.loads(stripped)
        except Exception:
            return stripped
    return source_args


def coerce_persisted_values_payload(payload: object) -> dict[str, object]:
    if not isinstance(payload, dict):
        return {}
    named_scratch: dict[str, object] = {}
    for raw_key, raw_value in payload.items():
        key = str(raw_key)
        named_scratch[key] = raw_value
    return named_scratch


def coerce_persisted_collections_payload(payload: object) -> dict[str, dict]:
    if not isinstance(payload, dict):
        return {}
    return {
        str(raw_name): dict(entry)
        for raw_name, entry in payload.items()
        if isinstance(entry, dict)
    }


def hydrate_working_data_state(
    values_payload: object,
    session_id: str | None = None,
    *,
    collections_payload: object = None,
    values_clearer=None,
    values_restorer=None,
    warning_logger=None,
) -> dict[str, object]:
    resolved = _resolve_session_id(session_id)
    named_values          = coerce_persisted_values_payload(values_payload)
    persisted_collections = coerce_persisted_collections_payload(collections_payload)

    if values_clearer is not None:
        values_clearer(session_id=resolved)
    clear_session_datasets(resolved)
    restore_persisted_datasets(persisted_collections, resolved)

    if values_restorer is None:
        return named_values

    for value_name, value in named_values.items():
        try:
            values_restorer(value_name, str(value), session_id=resolved)
        except TypeError:
            values_restorer(value_name, str(value), resolved)
        except Exception as exc:
            if warning_logger is not None:
                warning_logger(f"could not restore Working Data value {value_name!r}: {exc}")
    return named_values


def _write_dataset(dataset: dict, session_id: str | None = None) -> None:
    resolved = _resolve_session_id(session_id)
    store = _session_map(resolved)
    with _DATASET_LOCK:
        store[dataset["name"]] = dataset
    if dataset.get("storage_mode") == "spillover":
        datasets_store.upsert_dataset(dataset)
    else:
        datasets_store.delete_dataset(dataset["dataset_id"])


def _save_dataset_internal(
    *,
    name: str,
    records: list[dict],
    source_tool: str = "",
    source_args: object = None,
    parent_dataset_id: str = "",
    history: list[dict] | None = None,
    replace: bool = False,
    auto_named: bool = False,
    existing_dataset: dict | None = None,
    session_id: str | None = None,
) -> dict:
    resolved = _resolve_session_id(session_id)
    validated_name = _validate_name(name)
    now = _utc_now()
    prior = existing_dataset
    if prior is None and replace:
        prior = _get_dataset(validated_name, resolved)

    created_at = prior.get("created_at") if prior else now
    dataset_id = prior.get("dataset_id") if prior else _new_dataset_id()
    schema = _infer_schema(records)
    history_items = list(history or (prior.get("history") if prior else []) or [])
    meta = {
        "schema": schema,
        "source_tool": source_tool,
        "source_args": _coerce_source_args(source_args),
        "parent_dataset_id": parent_dataset_id or (prior.get("parent_dataset_id") if prior else ""),
    }
    storage_mode = _derive_storage_mode(prior.get("storage_mode") if prior else None, records, history_items, meta)
    dataset = {
        "dataset_id": dataset_id,
        "session_id": resolved,
        "name": validated_name,
        "records": records,
        "count": len(records),
        "schema": schema,
        "source_tool": source_tool,
        "source_args": _coerce_source_args(source_args),
        "parent_dataset_id": parent_dataset_id or (prior.get("parent_dataset_id") if prior else ""),
        "history": history_items,
        "created_at": created_at,
        "updated_at": now,
        "storage_mode": storage_mode,
        "auto_named": bool(auto_named),
        "missing_spillover": False,
    }
    _write_dataset(dataset, resolved)
    return dataset


def get_prompt_collection_manifests(session_id: str | None = None) -> list[dict]:
    """Return compact Working Data collection manifests for prompt construction."""
    resolved = _resolve_session_id(session_id)
    with _DATASET_LOCK:
        store = _SESSION_DATASETS.get(resolved, {})
        datasets = [
            {
                **dataset,
                "count": int(dataset.get("count", len(dataset.get("records") or []))),
            }
            for dataset in store.values()
        ]
    return sorted(datasets, key=lambda item: item.get("name", ""))


def get_prompt_dataset_manifests(session_id: str | None = None) -> list[dict]:
    """Compatibility alias for the former collection-manifest helper name."""
    return get_prompt_collection_manifests(session_id)


def get_persisted_collections_payload(session_id: str | None = None) -> dict:
    payload: dict[str, dict] = {}
    for dataset in get_prompt_collection_manifests(session_id):
        if dataset.get("storage_mode") == "inline":
            payload[dataset["name"]] = _inline_entry(dataset)
            continue
        if dataset.get("records") is not None:
            try:
                datasets_store.upsert_dataset(dataset)
            except Exception as exc:
                print(f"[dataset] Warning: could not refresh spillover row '{dataset['name']}': {exc}", flush=True)
        payload[dataset["name"]] = _manifest(dataset)
    return payload


def _coerce_history_items(value: object) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value if isinstance(item, dict)]


def _coerce_schema(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item or "").strip()]


def _restore_dataset_entry(validated_name: str, entry: dict, resolved: str) -> dict:
    inline = bool(entry.get("inline"))
    records = None
    if inline:
        try:
            records = _coerce_records(entry.get("records") or [])
        except ValueError as exc:
            raise ValueError(f"invalid inline records: {exc}") from exc

    history = _coerce_history_items(entry.get("history")) or _coerce_history_items(entry.get("history_tail"))
    dataset_id = str(entry.get("dataset_id") or _new_dataset_id()).strip() or _new_dataset_id()
    return {
        "dataset_id": dataset_id,
        "session_id": resolved,
        "name": validated_name,
        "records": records,
        "count": _coerce_non_negative_int(entry.get("count"), len(records or [])),
        "schema": _coerce_schema(entry.get("schema")),
        "source_tool": str(entry.get("source_tool") or ""),
        "source_args": _coerce_source_args(entry.get("source_args")),
        "parent_dataset_id": str(entry.get("parent_dataset_id") or ""),
        "history": history,
        "created_at": str(entry.get("created_at") or _utc_now()),
        "updated_at": str(entry.get("updated_at") or _utc_now()),
        "storage_mode": "inline" if inline else "spillover",
        "auto_named": bool(entry.get("auto_named")),
        "missing_spillover": bool(entry.get("missing_spillover")),
    }


def restore_persisted_datasets(payload: object, session_id: str | None = None) -> None:
    resolved = _resolve_session_id(session_id)
    if not isinstance(payload, dict):
        return
    restored: dict[str, dict] = {}
    for raw_name, entry in payload.items():
        try:
            validated_name = _validate_name(raw_name)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            print(f"[dataset] Warning: skipping persisted dataset '{validated_name}' because its payload is not an object.", flush=True)
            continue
        try:
            dataset = _restore_dataset_entry(validated_name, entry, resolved)
        except ValueError as exc:
            print(f"[dataset] Warning: skipping persisted dataset '{validated_name}': {exc}", flush=True)
            continue
        restored[validated_name] = dataset
    with _DATASET_LOCK:
        _SESSION_DATASETS[resolved] = restored


def clear_session_datasets(session_id: str | None = None) -> None:
    resolved = _resolve_session_id(session_id)
    with _DATASET_LOCK:
        _SESSION_DATASETS[resolved] = {}


def delete_session_datasets(session_id: str | None = None) -> None:
    resolved = _resolve_session_id(session_id)
    clear_session_datasets(resolved)
    datasets_store.delete_session_datasets(resolved)


def dataset_clear(session_id: str | None = None) -> str:
    """Delete every dataset, including spillover records, in one session."""
    resolved = _resolve_session_id(session_id)
    with _DATASET_LOCK:
        count = len(_SESSION_DATASETS.get(resolved, {}))
    delete_session_datasets(resolved)
    return f"Cleared {count} dataset(s)."


def _format_manifest_line(dataset: dict) -> str:
    fields = ",".join((dataset.get("schema") or [])[:5])
    last_history = (dataset.get("history") or [])[-1] if dataset.get("history") else {}
    last_op = last_history.get("op", "save")
    return (
        f"  {dataset['name']:<24} {int(dataset.get('count', len(dataset.get('records') or []))):>4} records  "
        f"fields=[{fields}]  last={last_op}"
    )


def _missing_spillover_error(name: str, dataset_id: str) -> str:
    return (
        f"Dataset '{name}' refers to missing spillover row {dataset_id}. "
        "Re-fetch the source data or delete this dataset handle."
    )


def _json_dataset_error(name: str, error_text: str) -> str:
    return json.dumps(
        {
            "ok": False,
            "name": str(name or "").strip().lower(),
            "error": error_text,
        },
        indent=2,
        ensure_ascii=False,
    )


def dataset_save(
    name: str,
    records: list[dict],
    source_tool: str = "",
    source_args: dict = None,
    replace: bool = False,
    session_id: str | None = None,
) -> str:
    """Create a named dataset from structured records."""
    try:
        normalized_records = _coerce_records(records)
        dataset = _save_dataset_internal(
            name=name,
            records=normalized_records,
            source_tool=source_tool,
            source_args=source_args,
            history=[_history_entry(op="save", kept=len(normalized_records), dropped=0, replaced=replace)],
            replace=replace,
            session_id=session_id,
        )
    except ValueError as exc:
        return f"Error: {exc}"
    except LookupError:
        return f"Dataset '{_validate_name(name)}' not found."
    fields = ",".join(dataset.get("schema") or [])
    return f"Saved dataset '{dataset['name']}' ({len(normalized_records)} records, id={dataset['dataset_id']}, fields=[{fields}])."


def dataset_rename(name: str, new_name: str, session_id: str | None = None) -> str:
    """Rename a dataset without changing its immutable dataset_id."""
    validated_old = ""
    try:
        validated_old = _validate_name(name)
        dataset = _get_dataset(validated_old, session_id)
        validated_new = _validate_name(new_name)
    except ValueError as exc:
        return f"Error: {exc}"
    except LookupError:
        return f"Dataset '{validated_old or str(name).strip().lower()}' not found."
    except FileNotFoundError:
        store = _session_map(session_id)
        dataset_stub = store.get(validated_old, {})
        return _missing_spillover_error(validated_old, str(dataset_stub.get("dataset_id", "unknown")))

    store = _session_map(session_id)
    with _DATASET_LOCK:
        if validated_new in store:
            return f"Error: dataset '{validated_new}' already exists."
        old_name = dataset["name"]
        del store[old_name]
        dataset["name"] = validated_new
        dataset["updated_at"] = _utc_now()
        dataset.setdefault("history", []).append(_history_entry(op="rename", kept=len(dataset.get("records") or []), dropped=0))
        store[validated_new] = dataset
    if dataset.get("storage_mode") == "spillover":
        datasets_store.upsert_dataset(dataset)
    return f"Renamed dataset '{old_name}' -> '{validated_new}' (id={dataset['dataset_id']})."


def dataset_list(session_id: str | None = None) -> str:
    """List active dataset manifests for the session."""
    manifests = get_prompt_collection_manifests(session_id)
    if not manifests:
        return "No datasets stored."
    return "Datasets:\n" + "\n".join(_format_manifest_line(item) for item in manifests)


def dataset_inspect(name: str, session_id: str | None = None) -> str:
    """Return a compact manifest plus sample records for one dataset."""
    try:
        dataset = _get_dataset(name, session_id)
    except ValueError as exc:
        return _json_dataset_error(name, f"Error: {exc}")
    except LookupError:
        return _json_dataset_error(name, f"Dataset '{_validate_name(name)}' not found.")
    except FileNotFoundError as exc:
        return _json_dataset_error(name, _missing_spillover_error(_validate_name(name), str(exc)))

    sample = [_project_record(record, list(dataset.get("schema") or [])[:5], 250) for record in (dataset.get("records") or [])[:3]]
    payload = {
        "ok": True,
        "dataset_id": dataset["dataset_id"],
        "name": dataset["name"],
        "count": len(dataset.get("records") or []),
        "schema": dataset.get("schema") or [],
        "source_tool": dataset.get("source_tool") or "",
        "parent_dataset_id": dataset.get("parent_dataset_id") or "",
        "updated_at": dataset.get("updated_at") or "",
        "storage_mode": dataset.get("storage_mode") or "inline",
        "history_tail": (dataset.get("history") or [])[-3:],
        "sample": sample,
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)


def dataset_get(
    name: str,
    indices: list[int] = None,
    max_records: int = 0,
    fields: list[str] = None,
    offset: int = 0,
    limit: int = 0,
    excerpt_chars: int = _DEFAULT_EXCERPT_CHARS,
    session_id: str | None = None,
) -> str:
    """Return a bounded, projected slice from a dataset; large text fields are excerpted."""
    try:
        dataset = _get_dataset(name, session_id)
    except ValueError as exc:
        return _json_dataset_error(name, f"Error: {exc}")
    except LookupError:
        return _json_dataset_error(name, f"Dataset '{_validate_name(name)}' not found.")
    except FileNotFoundError as exc:
        return _json_dataset_error(name, _missing_spillover_error(_validate_name(name), str(exc)))

    records = dataset.get("records") or []
    selected, selection = _select_records(records, indices=indices, offset=offset, limit=limit, max_records=max_records)
    selected = [_project_record(record, fields, excerpt_chars) for record in selected]
    payload = {
        "ok": True,
        "dataset_id": dataset["dataset_id"],
        "name": dataset["name"],
        "total_count": len(records),
        "fields": list(fields or []),
        "excerpt_chars": max(0, int(excerpt_chars or 0)),
        **selection,
        "records": selected,
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)


def dataset_write_koredoc(
    name: str,
    folder_path: str,
    document_name: str = "",
    fields: list[str] = None,
    offset: int = 0,
    limit: int = 0,
    session_id: str | None = None,
) -> str:
    """Write dataset records directly to a KoreDocs .koredoc file without model-side reformatting."""
    try:
        dataset = _get_dataset(name, session_id)
    except ValueError as exc:
        return f"Error: {exc}"
    except LookupError:
        return f"Dataset '{_validate_name(name)}' not found."
    except FileNotFoundError as exc:
        return _missing_spillover_error(_validate_name(name), str(exc))

    export_fields = list(fields or dataset.get("schema") or _infer_schema(dataset.get("records") or []))
    records = dataset.get("records") or []
    start = _coerce_non_negative_int(offset)
    export_limit = _coerce_non_negative_int(limit)
    if export_limit <= 0:
        export_limit = max(0, len(records) - start)
    selected, selection = _select_records(records, offset=start, limit=export_limit)
    selection["total_count"] = len(records)
    markdown = _dataset_records_to_markdown(dataset, selected, selection, export_fields)

    target_folder = _normalise_koredocs_folder(folder_path)
    target_name = _normalise_koredoc_name(document_name, dataset["name"])

    from system_skills.FileAccess.file_access_skill import file_write

    target_path = f"{target_folder}/{target_name}" if target_folder else target_name
    write_result = file_write(target_path, markdown, skip_content_guard=True)
    if write_result.startswith("Error:"):
        return write_result

    # Dataset exports are reproducible intermediary artefacts.  Attach provenance
    # through KoreDocs when that service is active; retaining the successful file
    # write keeps this exporter usable in isolated FileAccess-only environments.
    try:
        from KoreDocs.app.documents.korefile import service as korefile

        matches = korefile.list_files(folder_path=f'/{target_folder}' if target_folder else '/', name=target_name)
        if matches:
            korefile.update_file(
                matches[0]['id'],
                metadata={
                    'artefact_type': 'dataset_export',
                    'status':        'published',
                    'producer':      {'service': 'KoreAgent', 'operation': 'dataset_write_koredoc'},
                    'source_refs':   [{'kind': 'dataset', 'dataset_id': dataset['dataset_id'], 'name': dataset['name']}],
                    'selection':     selection,
                    'fields':        export_fields,
                },
            )
    except Exception:
        pass

    exported_range_start = selection["offset"] + 1 if selection["returned"] else 0
    exported_range_end = selection["offset"] + selection["returned"]
    return (
        f"Exported dataset '{dataset['name']}' records {exported_range_start}-{exported_range_end} "
        f"of {len(records)} to KoreDocs document '{target_name}' at '{target_path}'."
    )


def dataset_select(
    name: str,
    indices: list[int],
    save_as: str = "",
    session_id: str | None = None,
) -> str:
    """Create a named dataset containing only explicitly selected source records."""
    try:
        dataset = _get_dataset(name, session_id)
    except ValueError as exc:
        return f"Error: {exc}"
    except LookupError:
        return f"Dataset '{_validate_name(name)}' not found."
    except FileNotFoundError as exc:
        return _missing_spillover_error(_validate_name(name), str(exc))

    selected, selection = _select_records(dataset.get("records") or [], indices=indices)
    if not selected:
        return f"Error: dataset '{dataset['name']}' selection is empty."

    target_name = save_as.strip().lower() if save_as else _derive_name(dataset["name"], "selected", session_id)
    history = list(dataset.get("history") or [])
    history.append(
        _history_entry(
            op="select",
            prompt=f"indices={selection['indices']}",
            kept=len(selected),
            dropped=len(dataset.get("records") or []) - len(selected),
        )
    )
    saved = _save_dataset_internal(
        name=target_name,
        records=selected,
        source_tool=dataset.get("source_tool") or "",
        source_args=dataset.get("source_args"),
        parent_dataset_id=dataset["dataset_id"],
        history=history,
        replace=False,
        session_id=session_id,
    )
    return (
        f"Created dataset '{saved['name']}' from '{dataset['name']}' with "
        f"{len(selected)} selected record(s), source indices={selection['indices']}."
    )


def dataset_fetch_full_text(
    name: str,
    indices: list[int] = None,
    save_as: str = "",
    session_id: str | None = None,
) -> str:
    """Fetch full text for up to 20 explicit indices in batches of five and save the enriched dataset."""
    try:
        dataset = _get_dataset(name, session_id)
    except ValueError as exc:
        return f"Error: {exc}"
    except LookupError:
        return f"Dataset '{_validate_name(name)}' not found."
    except FileNotFoundError as exc:
        return _missing_spillover_error(_validate_name(name), str(exc))

    records = dataset.get("records") or []
    if indices is None:
        if len(records) > _FULL_TEXT_BATCH_SIZE:
            return (
                f"Error: dataset '{dataset['name']}' has {len(records)} records. "
                f"Pass up to {_MAX_FULL_TEXT_RECORDS} explicit indices, or select a smaller dataset first."
            )
        indices = list(range(len(records)))
    selected, selection = _select_records(records, indices=indices)
    if not selected:
        return f"Error: dataset '{dataset['name']}' selection is empty."
    if len(selected) > _MAX_FULL_TEXT_RECORDS:
        return f"Error: select at most {_MAX_FULL_TEXT_RECORDS} explicit records per request."

    expanded_records, failures = [], []
    try:
        with httpx.Client(timeout=_FULL_TEXT_TIMEOUT_SECS) as client:
            for start in range(0, len(selected), _FULL_TEXT_BATCH_SIZE):
                batch = selected[start:start + _FULL_TEXT_BATCH_SIZE]
                rows, errors = _expand_records_with_full_text(batch, client=client)
                expanded_records.extend(rows)
                failures.extend(errors)
    except Exception as exc:
        return f"Error during full-text retrieval: {exc}"
    if not expanded_records:
        detail = f" First failure: {failures[0]}." if failures else ""
        return f"Error during full-text retrieval: no records were retrieved.{detail}"

    target_name = save_as.strip().lower() if save_as else _derive_name(dataset["name"], "fulltext", session_id)
    history = list(dataset.get("history") or [])
    history.append(
        _history_entry(
            op="fetch_full_text",
            prompt=f"indices={selection['indices']}",
            kept=len(expanded_records),
            dropped=len(selected) - len(expanded_records),
            fields=["artifact_ref"],
        )
    )
    saved = _save_dataset_internal(
        name=target_name,
        records=expanded_records,
        source_tool="dataset_fetch_full_text",
        source_args={"from_dataset": dataset["name"], "indices": selection["indices"]},
        parent_dataset_id=dataset["dataset_id"],
        history=history,
        replace=False,
        session_id=session_id,
    )
    message = (
        f"Created dataset '{saved['name']}' from '{dataset['name']}' with full text for "
        f"{len(expanded_records)}/{len(selected)} selected record(s)."
    )
    message += (
        f" Full text is stored in Working Data; call working_data_get(name='{saved['name']}') "
        "to read it before answering the user."
    )
    if failures:
        message += f" Skipped {len(failures)} record(s): {'; '.join(failures[:3])}"
    return message


def dataset_expand_full_text(
    name: str,
    save_as: str = "",
    replace: bool = False,
    offset: int = 0,
    limit: int = 0,
    session_id: str | None = None,
) -> str:
    """Fetch full-text payloads for dataset rows that carry KoreData artifact_ref values."""
    if replace and save_as:
        return "Error: save_as and replace=True cannot be used together."
    try:
        dataset = _get_dataset(name, session_id)
    except ValueError as exc:
        return f"Error: {exc}"
    except LookupError:
        return f"Dataset '{_validate_name(name)}' not found."
    except FileNotFoundError as exc:
        return _missing_spillover_error(_validate_name(name), str(exc))

    records = dataset.get("records") or []
    start = _coerce_non_negative_int(offset)
    expand_limit = _coerce_non_negative_int(limit)
    if expand_limit <= 0:
        expand_limit = max(0, len(records) - start)
    selected, selection = _select_records(records, offset=start, limit=expand_limit)
    if not selected:
        return f"Error: dataset '{dataset['name']}' selection is empty."

    try:
        with httpx.Client(timeout=_FULL_TEXT_TIMEOUT_SECS) as client:
            expanded_records, failures = _expand_records_with_full_text(selected, client=client, preserve_failed=replace)
    except Exception as exc:
        return f"Error during dataset_expand_full_text: {exc}"

    successful = len(selected) - len(failures)
    if not successful:
        detail = f" First failure: {failures[0]}." if failures else ""
        return f"Error during dataset_expand_full_text: no records were expanded.{detail}"

    if replace:
        expanded_records = records[:start] + expanded_records + records[start + len(selected):]
    target_name = dataset["name"] if replace else (save_as.strip().lower() if save_as else _derive_name(dataset["name"], "fulltext", session_id))
    history = list(dataset.get("history") or [])
    history.append(
        _history_entry(
            op="expand_full_text",
            prompt=f"offset={selection['offset']}, limit={selection['limit']}",
            kept=len(expanded_records),
            dropped=0 if replace else len(failures),
            fields=["artifact_ref"],
            replaced=replace,
        )
    )
    saved = _save_dataset_internal(
        name=target_name,
        records=expanded_records,
        source_tool="dataset_expand_full_text",
        source_args={
            "from_dataset": dataset["name"],
            "offset": selection["offset"],
            "limit": selection["limit"],
        },
        parent_dataset_id="" if replace else dataset["dataset_id"],
        history=history,
        replace=replace,
        existing_dataset=dataset if replace else None,
        session_id=session_id,
    )
    action = "Replaced" if replace else "Created"
    message = (
        f"{action} dataset '{saved['name']}' from '{dataset['name']}' via full-text expansion - "
        f"expanded {successful}/{len(selected)} selected records."
    )
    message += (
        f" Full text is stored in Working Data; call working_data_get(name='{saved['name']}') "
        "to read it before answering the user."
    )
    if failures:
        message += f" Skipped {len(failures)} record(s): {'; '.join(failures[:3])}"
        if len(failures) > 3:
            message += " ..."
    return message


def dataset_delete(name: str, session_id: str | None = None) -> str:
    """Delete one dataset and its spillover row if present."""
    try:
        validated = _validate_name(name)
    except ValueError as exc:
        return f"Error: {exc}"
    store = _session_map(session_id)
    with _DATASET_LOCK:
        dataset = store.pop(validated, None)
    if dataset is None:
        return f"Dataset '{validated}' not found - nothing deleted."
    datasets_store.delete_dataset(dataset["dataset_id"])
    return f"Deleted dataset '{validated}'."


def _apply_drop_predicate(records: list[dict], predicate: str) -> tuple[list[dict], int, int]:
    cleaned = (predicate or "").strip()
    match = _DUPLICATE_RE.match(cleaned)
    if match:
        field = match.group(1)
        seen: set[str] = set()
        kept_records: list[dict] = []
        dropped = 0
        for record in records:
            value = str(record.get(field, "")).strip().lower()
            if value and value in seen:
                dropped += 1
                continue
            if value:
                seen.add(value)
            kept_records.append(record)
        return kept_records, len(kept_records), dropped

    match = _MISSING_RE.match(cleaned)
    if match:
        field = match.group(1)
        kept_records = [record for record in records if str(record.get(field, "")).strip()]
        return kept_records, len(kept_records), len(records) - len(kept_records)

    match = _REGEX_RE.match(cleaned)
    if match:
        field, pattern = match.groups()
        regex = re.compile(pattern, re.IGNORECASE)
        kept_records = [record for record in records if not regex.search(str(record.get(field, "")))]
        return kept_records, len(kept_records), len(records) - len(kept_records)

    match = _CMP_RE.match(cleaned)
    if match:
        field, operator, raw_value = match.groups()
        raw_value = raw_value.strip()

        def _compare(candidate: object) -> bool:
            left = candidate
            right: object = raw_value
            try:
                left_num = float(left)
                right_num = float(raw_value)
                return left_num < right_num if operator == "<" else left_num > right_num
            except Exception:
                left_text = str(left or "")
                return left_text < str(right) if operator == "<" else left_text > str(right)

        kept_records = [record for record in records if not _compare(record.get(field))]
        return kept_records, len(kept_records), len(records) - len(kept_records)

    raise ValueError(
        "Unsupported predicate. Use 'duplicate by <field>', 'missing field <field>', '<field> ~= <regex>', '<field> < <value>', or '<field> > <value>'."
    )


def dataset_drop_where(
    name: str,
    predicate: str,
    save_as: str = "",
    replace: bool = False,
    session_id: str | None = None,
) -> str:
    """Apply a deterministic drop predicate to a dataset."""
    try:
        dataset = _get_dataset(name, session_id)
        new_records, kept, dropped = _apply_drop_predicate(dataset.get("records") or [], predicate)
    except ValueError as exc:
        return f"Error: {exc}"
    except LookupError:
        return f"Dataset '{_validate_name(name)}' not found."
    except FileNotFoundError as exc:
        return _missing_spillover_error(_validate_name(name), str(exc))

    if replace and save_as:
        return "Error: save_as and replace=True cannot be used together."

    target_name = dataset["name"] if replace else (save_as.strip().lower() if save_as else _derive_name(dataset["name"], "drop", session_id))
    history = list(dataset.get("history") or [])
    history.append(_history_entry(op="drop_where", prompt=predicate, kept=kept, dropped=dropped, replaced=replace))
    saved = _save_dataset_internal(
        name=target_name,
        records=new_records,
        source_tool=dataset.get("source_tool") or "",
        source_args=dataset.get("source_args"),
        parent_dataset_id="" if replace else dataset["dataset_id"],
        history=history,
        replace=replace,
        existing_dataset=dataset if replace else None,
        session_id=session_id,
    )
    action = "Replaced" if replace else "Created"
    return f"{action} dataset '{saved['name']}' from '{dataset['name']}' via drop predicate '{predicate}' - kept {kept}/{kept + dropped} records."


def _extract_first_json_object(text: str) -> str:
    start = text.find("{")
    if start < 0:
        raise ValueError("No JSON object found")
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start:index + 1]
    raise ValueError("Incomplete JSON object")


def _extract_rank_indices(text: str) -> list[object]:
    """Read the ranking indices from JSON or a concise labelled fallback response."""
    response = str(text or "").strip()
    try:
        parsed = json.loads(_extract_first_json_object(response))
        raw_indices = parsed.get("indices") if isinstance(parsed, dict) else None
        if isinstance(raw_indices, list):
            return raw_indices
    except (TypeError, ValueError, json.JSONDecodeError):
        pass

    labelled = re.search(r"\bindices\s*[:=]\s*(\[[^\]]*\])", response, flags=re.IGNORECASE)
    if labelled:
        try:
            raw_indices = json.loads(labelled.group(1))
            if isinstance(raw_indices, list):
                return raw_indices
        except json.JSONDecodeError:
            pass
    raise ValueError("response did not include a JSON indices array")


def _call_filter_llm(filter_prompt: str, projected_record: dict) -> tuple[bool, str]:
    try:
        from korellm_client import call_llm_chat as _call_llm_chat
        from korellm_client import get_active_model as _get_active_model
        from korellm_client import get_active_num_ctx as _get_active_num_ctx
    except Exception as exc:
        raise RuntimeError(f"Error importing LLM client: {exc}") from exc

    model = _get_active_model()
    num_ctx = _get_active_num_ctx()
    if not model:
        raise RuntimeError("no active model available. Run a prompt first.")

    messages = [
        {
            "role": "system",
            "content": (
                "You are a strict record filter. Given a user filter instruction and one projected record, "
                "return ONLY a JSON object with keys keep (boolean) and reason (string)."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Instruction: {filter_prompt}\n\n"
                f"Record:\n{json.dumps(projected_record, ensure_ascii=False)}\n\n"
                "Return JSON only."
            ),
        },
    ]
    result = _call_llm_chat(messages=messages, tools=None, num_ctx=min(num_ctx, 8192))
    raw = (result.response or "").strip()
    if not raw:
        raise RuntimeError("LLM returned an empty response")
    try:
        parsed = json.loads(_extract_first_json_object(raw))
    except Exception:
        lowered = raw.lower()
        return ("true" in lowered or lowered.startswith("keep"), raw[:120])
    return bool(parsed.get("keep")), str(parsed.get("reason") or "")[:120]


def dataset_filter(
    name: str,
    prompt: str,
    save_as: str = "",
    replace: bool = False,
    fields: list[str] = None,
    excerpt_chars: int = 300,
    session_id: str | None = None,
) -> str:
    """Apply one LLM-driven keep/drop pass over projected records."""
    if not prompt or not str(prompt).strip():
        return "Error: prompt cannot be empty."
    if replace and save_as:
        return "Error: save_as and replace=True cannot be used together."
    try:
        dataset = _get_dataset(name, session_id)
    except ValueError as exc:
        return f"Error: {exc}"
    except LookupError:
        return f"Dataset '{_validate_name(name)}' not found."
    except FileNotFoundError as exc:
        return _missing_spillover_error(_validate_name(name), str(exc))

    projected_fields = list(fields or [])
    kept_records: list[dict] = []
    dropped = 0
    for record in dataset.get("records") or []:
        projected = _project_record(record, projected_fields or None, int(excerpt_chars or 0))
        try:
            keep, _reason = _call_filter_llm(prompt, projected)
        except Exception as exc:
            return f"Error during dataset_filter: {exc}"
        if keep:
            kept_records.append(record)
        else:
            dropped += 1

    target_name = dataset["name"] if replace else (save_as.strip().lower() if save_as else _derive_name(dataset["name"], "filter", session_id))
    history = list(dataset.get("history") or [])
    history.append(
        _history_entry(
            op="filter",
            prompt=prompt,
            kept=len(kept_records),
            dropped=dropped,
            fields=projected_fields or list((_project_record((dataset.get("records") or [{}])[0], None, int(excerpt_chars or 0))).keys()),
            replaced=replace,
        )
    )
    saved = _save_dataset_internal(
        name=target_name,
        records=kept_records,
        source_tool=dataset.get("source_tool") or "",
        source_args=dataset.get("source_args"),
        parent_dataset_id="" if replace else dataset["dataset_id"],
        history=history,
        replace=replace,
        existing_dataset=dataset if replace else None,
        session_id=session_id,
    )
    action = "Replaced" if replace else "Created"
    return f"{action} dataset '{saved['name']}' from '{dataset['name']}' via filter - kept {len(kept_records)}/{len(dataset.get('records') or [])} records."


def dataset_rank(
    name: str,
    criteria: str,
    count: int = 5,
    save_as: str = "",
    fields: list[str] = None,
    excerpt_chars: int = 700,
    offset: int = 0,
    limit: int = 0,
    session_id: str | None = None,
) -> str:
    """Rank records and save the top bounded subset; score uses direct numeric ordering."""
    if not str(criteria or "").strip():
        return "Error: criteria cannot be empty."
    requested_count = _coerce_non_negative_int(count)
    if not 1 <= requested_count <= _MAX_RANKED_RECORDS:
        return f"Error: count must be between 1 and {_MAX_RANKED_RECORDS}."
    try:
        dataset = _get_dataset(name, session_id)
    except ValueError as exc:
        return f"Error: {exc}"
    except LookupError:
        return f"Dataset '{_validate_name(name)}' not found."
    except FileNotFoundError as exc:
        return _missing_spillover_error(_validate_name(name), str(exc))

    records = dataset.get("records") or []
    if not records:
        return f"Error: dataset '{dataset['name']}' is empty."
    start = _coerce_non_negative_int(offset)
    candidate_limit = _coerce_non_negative_int(limit) or len(records)
    candidate_slice, selection = _select_records(records, offset=start, limit=candidate_limit)
    if not candidate_slice:
        return f"Error: dataset '{dataset['name']}' ranking selection is empty."
    requested_count = min(requested_count, len(candidate_slice))

    ranking_criteria = str(criteria).strip().lower()
    ranked_indices: list[int] = []
    if ranking_criteria == "score":
        try:
            ranked_indices = [
                index
                for index, _ in sorted(
                    (
                        (index, float(record["score"]))
                        for index, record in enumerate(candidate_slice, start=selection["offset"])
                    ),
                    key     = lambda item: item[1],
                    reverse = True,
                )[:requested_count]
            ]
        except (KeyError, TypeError, ValueError):
            return "Error: score ranking requires a numeric score on every selected record."

    cursor = start if not ranked_indices else start + len(candidate_slice)
    end = start + len(candidate_slice)
    safe_excerpt_chars = min(max(0, _coerce_non_negative_int(excerpt_chars)), 700)
    while cursor < end:
        stop = min(end, cursor + _MAX_RANK_CANDIDATES - len(ranked_indices))
        batch = ranked_indices + list(range(cursor, stop))
        candidate_payload = json.dumps([
            {**_project_record(records[i], fields, safe_excerpt_chars), "index": i} for i in batch
        ], ensure_ascii=False)
        if len(candidate_payload) > _MAX_RANK_PAYLOAD_CHARS:
            return "Error: ranking batch too large. Narrow fields or reduce excerpt_chars."
        cursor = stop
        try:
            from korellm_client import call_llm_chat as _call_llm_chat
            from korellm_client import get_active_model as _get_active_model
            from korellm_client import get_active_num_ctx as _get_active_num_ctx

            model = _get_active_model()
            if not model:
                return "Error: no active model available. Run a prompt first."
            messages = [
                {
                    "role": "system",
                    "content": (
                        "Rank the supplied source records. Reply with exactly one JSON object in this form: "
                        "{\"indices\":[0,1]}. The array must contain the requested number of distinct source "
                        "indices ordered most significant first. Do not write prose, Markdown, explanations, "
                        "or facts not present in the records."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Criteria: {str(criteria).strip()}\n"
                        f"Select exactly {requested_count} records.\n"
                        f"Records:\n{candidate_payload}"
                    ),
                },
            ]
            result = _call_llm_chat(
                messages=messages,
                tools=None,
                num_ctx=min(_get_active_num_ctx(), 16_384),
            )
            raw_indices = _extract_rank_indices(str(result.response or ""))
        except Exception as exc:
            return f"Error during dataset ranking: {exc}"

        ranked_indices = []
        for raw_index in raw_indices:
            if type(raw_index) is int and raw_index in batch and raw_index not in ranked_indices:
                ranked_indices.append(raw_index)
            if len(ranked_indices) >= requested_count:
                break
        if len(ranked_indices) != requested_count:
            return f"Error during dataset ranking: expected {requested_count} valid distinct indices, got {len(ranked_indices)}."

    selected = [records[index] for index in ranked_indices]
    target_name = save_as.strip().lower() if save_as else _derive_name(dataset["name"], "ranked", session_id)
    history = list(dataset.get("history") or [])
    history.append(
        _history_entry(
            op="rank",
            prompt=str(criteria).strip(),
            kept=len(selected),
            dropped=len(records) - len(selected),
            fields=list(fields or []),
        )
    )
    saved = _save_dataset_internal(
        name=target_name,
        records=selected,
        source_tool="dataset_rank",
        source_args={"from_dataset": dataset["name"], "criteria": str(criteria).strip(), "indices": ranked_indices},
        parent_dataset_id=dataset["dataset_id"],
        history=history,
        replace=False,
        session_id=session_id,
    )
    return (
        f"Created ranked dataset '{saved['name']}' from '{dataset['name']}' with "
        f"{len(selected)} record(s), source indices={ranked_indices}."
    )


def ingest_auto_dataset(source_tool: str, source_args: dict, records: list[dict], session_id: str | None = None) -> str:
    auto_name = _auto_name(source_tool, session_id)
    normalized_records = _coerce_records(records)
    dataset = _save_dataset_internal(
        name=auto_name,
        records=normalized_records,
        source_tool=source_tool,
        source_args=source_args,
        history=[_history_entry(op="save", kept=len(normalized_records), dropped=0, replaced=False)],
        replace=False,
        auto_named=True,
        session_id=session_id,
    )
    fields = ",".join(dataset.get("schema") or [])
    return (
        f"Dataset '{dataset['name']}' created: {len(normalized_records)} records, fields=[{fields}]. "
        "If the user asked for a specific dataset name, use working_data_rename on this dataset "
        "instead of rebuilding records from a truncated preview."
    )


def auto_route_tool_result(tool_name: str, arguments: dict, raw_result: object, session_id: str | None = None) -> str | None:
    normalized_tool = str(tool_name or "").strip().lower()
    if normalized_tool.startswith(("dataset_", "working_data_")):
        return None

    records: list[dict] | None = None
    parsed_result = raw_result
    if isinstance(parsed_result, str):
        stripped = parsed_result.strip()
        if stripped.startswith("{") or stripped.startswith("["):
            try:
                parsed_result = json.loads(stripped)
            except Exception:
                parsed_result = raw_result
    if isinstance(parsed_result, list) and parsed_result and all(isinstance(item, dict) for item in parsed_result):
        records = [dict(item) for item in parsed_result]
    elif isinstance(parsed_result, dict):
        nested = parsed_result.get("results")
        if isinstance(nested, list) and nested and all(isinstance(item, dict) for item in nested):
            records = [dict(item) for item in nested]
    if not records or (len(records) < 5 and normalized_tool != "koredata_research"):
        return None
    shared_keys = set(records[0].keys()) if records else set()
    for item in records[1:]:
        shared_keys &= set(item.keys())
    search_result = normalized_tool in {"koredata_search", "koredata_search_recent", "koredata_savedsearch_run", "koredata_research"}
    # A reference article and a graph edge can share only a domain field.
    if not search_result and not shared_keys.intersection({"id", "url", "guid", "slug", "title", "published_at"}):
        return None
    manifest = ingest_auto_dataset(tool_name, arguments, records, session_id=session_id)
    if search_result and isinstance(parsed_result, dict):
        # Keep coverage and recovery information visible when the rows move out of the prompt.
        coverage = {key: parsed_result[key] for key in (
            "status", "domains_searched", "result_counts_by_domain", "time_window", "warnings", "follow_up", "assessment", "searches"
        ) if parsed_result.get(key)}
        failures = {domain: info for domain, info in parsed_result.get("domain_statuses", {}).items()
                    if info.get("status") != "ok"}
        if failures:
            coverage["domain_statuses"] = failures
        if coverage:
            manifest += "\n" + json.dumps(coverage, ensure_ascii=False, separators=(",", ":"))
    if normalized_tool == "koredata_research":
        manifest += "\nRead full passages with working_data_get before citing. Passage previews in result order:"
        for i, row in enumerate(records, 1):
            passage = row.get("passage") or {}
            preview = str(passage.get("text") or "")[:300]
            manifest += f"\n{i}. {str(row.get('title') or '')[:100]} - {preview}"
    return manifest
