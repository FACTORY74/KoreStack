# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Focused regression tests for P1 tool-selection performance and usability behaviour.
# ====================================================================================================

from __future__ import annotations

import sys
import tempfile
import unittest
import os
from pathlib import Path
from unittest.mock import patch


REPO_ROOT = Path(os.environ["KORESTACK_ROOT"])
APP_ROOT  = REPO_ROOT / "KoreAgent2" / "app"

if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

import skills_catalog_builder
from KoreAgent2.catalogue import Catalogue


class ToolSelectionP1Tests(unittest.TestCase):
    def test_selected_tools_expire_and_blocked_tools_stay_hidden(self):
        skills = [dict(name="Documents", selection_description="Read documents", tools=[
            dict(name=name, transport="http", parameters={"type": "object"}) for name in ("search", "read")
        ])]
        current = Catalogue({"skills": []}, False, registered_skills=skills)
        current.select({"documents": {"noul": 1}})
        self.assertEqual([d["function"]["name"] for d in current.definitions({"search"})], ["read"])
        following = Catalogue({"skills": []}, False, registered_skills=skills)
        self.assertEqual(following.definitions(set()), [])

    def test_catalog_freshness_check_is_cached_between_tool_selections(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            catalog_path = Path(temp_dir) / "skills_catalog.json"
            catalog_path.write_text('{"skills": []}', encoding="utf-8")
            skills_catalog_builder._FRESHNESS_CHECK_CACHE.clear()
            with patch.object(skills_catalog_builder, "find_skill_files", return_value=[]) as find_skill_files:
                skills_catalog_builder._rebuild_skills_catalog_if_stale(catalog_path)
                skills_catalog_builder._rebuild_skills_catalog_if_stale(catalog_path)

        self.assertEqual(find_skill_files.call_count, 1)


if __name__ == "__main__":
    unittest.main()
