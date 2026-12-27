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
APP_ROOT  = REPO_ROOT / "KoreAgent" / "app"

if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from sessions import tool_state, tool_catalog
import skills_catalog_builder
from system_skills.ToolSelection import tool_selection_skill


class ToolSelectionP1Tests(unittest.TestCase):
    def test_model_tool_choices_expire_with_the_run(self):
        tools = [dict(name=name, transport="http", parameters={"type": "object"})
                 for name in ("saved", "chosen")]
        with patch.object(tool_catalog.skill_manager, "list_tools", return_value=tools), \
             patch.object(tool_catalog, "get_selected_tools", return_value=["saved"]), \
             patch.object(tool_catalog, "set_selected_tools") as persist:
            self.addCleanup(tool_catalog.clear_runtime_caches)
            current = tool_catalog.derive_active_tool_runtime({"skills": []}, planned_tools=("chosen", "invented"))
            following = tool_catalog.derive_active_tool_runtime({"skills": []})
        self.assertEqual({"saved", "chosen"}, current["active_tool_names"])
        self.assertEqual({"saved"}, following["active_tool_names"])
        persist.assert_not_called()

    def test_reader_follows_selected_search_within_schema_budget(self) -> None:
        tools = [dict(name=name, transport="http", parameters={"type": "object"})
                 for name in ("koredata_search", "koredata_get_full_text", "koredata_update_library_book")]
        with patch.object(tool_catalog.skill_manager, "list_tools", return_value=tools), \
             patch.object(tool_catalog, "get_selected_tools", return_value=["koredata_search"]):
            self.addCleanup(tool_catalog.clear_runtime_caches)
            runtime = tool_catalog.derive_active_tool_runtime({"skills": []}, session_id="research")
            self.assertEqual({"koredata_search", "koredata_get_full_text"}, runtime["active_tool_names"])
            tool_catalog.clear_runtime_caches()
            with patch.object(tool_catalog, "MAX_ACTIVE_TOOLS", 1):
                runtime = tool_catalog.derive_active_tool_runtime({"skills": []}, session_id="research")
                self.assertEqual({"koredata_search"}, runtime["active_tool_names"])

    def test_tool_schema_revision_ignores_fifo_reordering(self) -> None:
        session_id   = "tool_schema_revision_test"
        conversation = {"tools_active": ["tool_one", "tool_two"]}
        tool_state.clear_session_tools_active(session_id)

        initial_revision = tool_state.get_tool_schema_revision(session_id, conversation)
        tool_state.note_tool_used("tool_two", session_id=session_id, conversation_entry=conversation)
        reordered_revision = tool_state.get_tool_schema_revision(session_id, conversation)
        tool_state.promote_selected_tools(
            ["tool_three"],
            session_id         = session_id,
            conversation_entry = conversation,
            persist            = False,
        )
        changed_revision = tool_state.get_tool_schema_revision(session_id, conversation)

        self.assertEqual(reordered_revision, initial_revision)
        self.assertGreater(changed_revision, reordered_revision)

    def test_skills_search_returns_focused_exact_matches(self) -> None:
        payload = {
            "skills": [
                {
                    "skill_name":      "file_access",
                    "purpose":         "Read, write, and organize workspace files.",
                    "triggers":        ["files", "folders"],
                    "functions":       ["file_read(path: str)", "file_write(path: str, content: str)"],
                    "is_system_skill": False,
                },
                {
                    "skill_name":      "web_research",
                    "purpose":         "Search public web sources.",
                    "triggers":        ["research"],
                    "functions":       ["search_web(query: str)"],
                    "is_system_skill": False,
                },
            ]
        }
        registered_system_skill = {
            "name":                  "system_skills",
            "selection_description": "Built-in tools.",
            "purpose":               "Built-in tools.",
            "tools":                 [{"name": "skills_search"}],
        }
        with (
            patch.object(tool_selection_skill, "load_skills_payload", return_value=payload),
            patch.object(tool_selection_skill.skill_manager, "list_skills", return_value=[registered_system_skill]),
        ):
            result = tool_selection_skill.skills_search("workspace files")

        self.assertEqual(result["skills"][0]["name"], "file_access")
        self.assertEqual(result["skills"][0]["tool_count"], 2)
        self.assertNotIn("system_skills", [item["name"] for item in result["skills"]])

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
