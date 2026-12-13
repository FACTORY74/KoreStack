from __future__ import annotations

# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Workspace artifacts helpers for KoreCode/app.
# Provides the focused helpers and module-level behaviour grouped into this file.
# MARK: FUNCTIONS
# Function inventory:
# - rebuild_workspace_artifacts: Implements the rebuild workspace artifacts operation for this module.
# - read_workspace_artifact_status: Reads workspace artifact status for this module.
# ====================================================================================================

from pathlib import Path

from .workspace_index import build_workspace_index, scan_workspace
from .workspace_index import read_workspace_index_status
from .workspace_menu import build_workspace_menu


def rebuild_workspace_artifacts(root: Path) -> dict:
    inventory = scan_workspace(root.resolve())
    menu      = build_workspace_menu(root, inventory=inventory)
    index     = build_workspace_index(root, inventory=inventory)
    return {
        **menu,
        "index": index,
    }


def read_workspace_artifact_status(root: Path) -> dict:
    menu_path = root.resolve() / "KoreCodeWorkspace.md"
    return {
        "menu_exists":      menu_path.exists(),
        "menu_path":        str(menu_path),
        "index":            read_workspace_index_status(root),
    }
