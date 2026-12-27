"""Mechanical formatting must never infer intent from English prose."""
import unittest
import sys
import os
from pathlib import Path

sys.path.insert(0, str(Path(os.environ["KORESTACK_ROOT"]) / "KoreAgent" / "app"))

from agent.tool_runtime.formatting import format_candidate, strip_cot_preamble


def test_strip_cot_preamble():
    assert strip_cot_preamble("<think>private</think>\nAnswer") == "Answer"
    assert strip_cot_preamble("<think>unfinished") == ""
    for text in ("We should keep this paragraph.\n\nConclusion.", "Let me help.\n## Details"):
        assert strip_cot_preamble(text) == text


class FormattingTests(unittest.TestCase):
    def test_delimited_only(self):
        test_strip_cot_preamble()

    def test_only_normalise_requested_json(self):
        text = 'Example\n```json\n{"ok":true}\n```'
        self.assertEqual(text, format_candidate(text, {}))
        self.assertEqual('{"ok":true}', format_candidate(text, {"json_only": True}))
