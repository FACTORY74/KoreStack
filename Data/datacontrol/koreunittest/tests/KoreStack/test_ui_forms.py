import os
import unittest
from pathlib import Path

from bs4 import BeautifulSoup


class UIFormTests(unittest.TestCase):
    def test_field_actions_use_standard_size_controls(self):
        ui = Path(os.environ["KORESTACK_ROOT"]) / "KoreUI"
        rows = ("kcui-field-action-row", "kcui-grid-input-action", "kcui-grid-input-2action")
        for path in ui.rglob("*.html"):
            text = path.read_text(encoding="utf-8-sig")
            if not any(name in text for name in rows):
                continue
            page = BeautifulSoup(text, "html.parser")
            for row in page.find_all(class_=list(rows)):
                for action in row.select("button, a.kcui-btn, a.btn"):
                    with self.subTest(template=str(path.relative_to(ui)), line=action.sourceline):
                        classes = set(action.get("class", []))
                        if classes.intersection({"kcui-icon-button", "kcui-btn-icon"}):
                            continue
                        self.assertIn("kcui-btn", classes)
                        self.assertFalse(classes.intersection({"btn", "btn-sm", "kcui-btn-sm"}))
                        self.assertNotRegex(action.get("style", ""), r"(?i)(?:^|;)\s*(?:min-height|height|padding|font-size)\s*:")
