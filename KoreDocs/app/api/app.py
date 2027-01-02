# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# app module. This file groups related implementation behind a focused module boundary;
# callers use its types and functions instead of duplicating its local policy or mechanics.
# MARK: FUNCTIONS
# Function inventory:
# - setup_logging: Implements the setup logging operation for this module.
# - lifespan: Implements the lifespan operation for this module.
# - list_schemas: Lists schemas for this module.
# - main: Starts this module's primary operation.
# - mcp_tool_names: Implements the mcp tool names operation for this module.
# - list_names: Lists names for this module.
# - startup_report: Implements the startup report operation for this module.
# ====================================================================================================

from __future__ import annotations

import logging
import os
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

_KORECOMMON_PARENT = next((parent for parent in Path(__file__).resolve().parents if (parent / "KoreCommon").is_dir()), None)
if _KORECOMMON_PARENT is not None and str(_KORECOMMON_PARENT) not in sys.path:
    sys.path.insert(0, str(_KORECOMMON_PARENT))

from KoreCommon.service_app import register_endpoint_manifest
from KoreCommon.service_logging import configure_service_logging
from KoreCommon.service_logging import get_service_log_path
from KoreCommon.suite_paths import get_suite_datacontrol_dir
from KoreFile import get_datauser_root
from ..config import cfg as _cfg
from KoreFile import documents as korefile
from ..mcp import FORMAT_INFO
from .middleware import AuthMiddleware
from .middleware import NoCacheMiddleware
from .routes_korefile import register_korefile_routes
from .routes_proposals import register_proposal_routes
from .routes_legacy_files import register_legacy_file_routes
from .routes_sheets import register_sheet_routes
from .routes_skills import register_skill_routes
from .routes_textedit import register_textedit_routes
from .routes_ui import register_ui_routes


BASE_DIR = Path(__file__).resolve().parents[2]
STATIC = Path(
    os.environ.get(
        'KORE_KOREDOCS_STATIC_DIR',
        str(BASE_DIR.parent / 'KoreUI' / 'KoreDocs' / 'static'),
    )
).resolve()
COMMONUI_ASSETS = Path(os.environ.get('KORE_UIELEMENTS_ASSETS_DIR', str(BASE_DIR.parent / 'KoreUI' / 'UIElements' / 'assets')))
if not COMMONUI_ASSETS.exists():
    COMMONUI_ASSETS = STATIC / 'shared'
DATA_DIR = Path(os.environ.get('KOREDOCS_DATA_DIR', str(get_datauser_root()))).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)
CONTROL_DIR = Path(os.environ.get('KOREDOCS_CONTROL_DIR', str(get_suite_datacontrol_dir() / 'koredocs')))
CONTROL_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = CONTROL_DIR / 'korefile.db'
LOG_PATH = get_service_log_path('koredocs')
LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
API_TOKEN = os.environ.get('KOREDOCS_API_TOKEN')
ALLOWED_EXTENSIONS = frozenset({'.koredoc', '.koresheet', '.korediag'})
TEXTEDIT_MAX_BYTES = 4 * 1024 * 1024

korefile.configure(DATA_DIR, DB_PATH)
(STATIC / 'korefile' / 'js').mkdir(parents=True, exist_ok=True)


def setup_logging() -> None:
    configure_service_logging('koredocs', 'INFO')


@asynccontextmanager
async def lifespan(app: FastAPI):
    korefile.init_db()
    from KoreCommon.skill_registration import start_manifest_registration
    start_manifest_registration(
        BASE_DIR / 'skill_registration.json',
        service_base_url=f"http://{_cfg['host']}:{_cfg['port']}",
        logger_name=__name__,
    )
    threading.Thread(
        target = korefile.warm_file_record_cache,
        daemon = True,
        name   = 'koredocs-file-record-warm',
    ).start()
    yield


app = FastAPI(title='KoreDocs', lifespan=lifespan)
register_endpoint_manifest(app, service_key='koredocs', service_label='KoreDocs')


app.add_middleware(NoCacheMiddleware)
app.add_middleware(AuthMiddleware, api_token=API_TOKEN)

app.mount('/static/doc',      StaticFiles(directory=STATIC / 'doc'),      name='doc')
app.mount('/static/sheet',    StaticFiles(directory=STATIC / 'sheet'),    name='sheet')
app.mount('/static/diag',     StaticFiles(directory=STATIC / 'diag'),     name='diag')
app.mount('/static/textedit', StaticFiles(directory=STATIC / 'textedit'), name='textedit')
app.mount('/static/korefile', StaticFiles(directory=STATIC / 'korefile'), name='korefile')
app.mount('/ui-elements/assets', StaticFiles(directory=COMMONUI_ASSETS),  name='ui-elements-assets')
app.mount('/static/commonui', StaticFiles(directory=COMMONUI_ASSETS),      name='commonui')
app.mount('/static/shared',   StaticFiles(directory=STATIC / 'shared'),    name='shared')

register_ui_routes(app, static_dir=STATIC)
register_legacy_file_routes(app, data_dir=DATA_DIR, allowed_extensions=ALLOWED_EXTENSIONS)
register_textedit_routes(app, textedit_max_bytes=TEXTEDIT_MAX_BYTES)
register_korefile_routes(app, data_dir=DATA_DIR)
register_proposal_routes(app)
register_sheet_routes(app)
register_skill_routes(app)


@app.get('/api/schema')
def list_schemas(type: str | None = None):
    if type is None:
        return [FORMAT_INFO[key] for key in sorted(FORMAT_INFO)]
    if type not in FORMAT_INFO:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail=f'Unknown type: {type}')
    return FORMAT_INFO[type]


def main(argv: Optional[list[str]] = None) -> int:
    import argparse
    import uvicorn

    parser = argparse.ArgumentParser(description='KoreDocs server')
    parser.add_argument('--host', default=_cfg['host'], help=f'Bind address (default: {_cfg["host"]})')
    parser.add_argument('--port', type=int, default=_cfg['port'], help=f'HTTP port (default: {_cfg["port"]})')
    args = parser.parse_args(argv)

    setup_logging()
    logging.getLogger(__name__).info('KoreDocs starting data=%s db=%s log=%s', DATA_DIR, DB_PATH, LOG_PATH)
    korefile.init_db()

    def startup_report(host: str, port: int, stream=None) -> None:
        stream = stream or sys.stdout
        url = f'http://{host}:{port}'
        print(f'[KoreDocs]  {url}/ui', file=stream)
        print(f'[KoreDocs]  Skills API: {url}/api/skills/<name>/invoke', file=stream)
        print(file=stream)

    uvicorn_kwargs = dict(app=app, host=args.host, port=args.port, access_log=False, log_config=None)

    startup_report(args.host, args.port)
    uvicorn.run(**uvicorn_kwargs)

    return 0


if __name__ == '__main__':
    setup_logging()
    try:
        raise SystemExit(main())
    except Exception:
        logging.getLogger('koredocs.service').exception('startup failed')
        raise
    finally:
        logging.getLogger('koredocs.service').info('shutdown complete')
