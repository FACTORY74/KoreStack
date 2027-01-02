"""Mechanical formatting must never infer intent from English prose."""
import sys
import os
from pathlib import Path

sys.path.insert(0, str(Path(os.environ["KORESTACK_ROOT"]) / "KoreAgent2" / "app"))

from agent.tool_runtime.formatting import strip_cot_preamble


def test_strip_cot_preamble():
    assert strip_cot_preamble("<think>private</think>\nAnswer") == "Answer"
    assert strip_cot_preamble("<think>unfinished") == ""
    for text in ("We should keep this paragraph.\n\nConclusion.", "Let me help.\n## Details"):
        assert strip_cot_preamble(text) == text


def test_preserves_fenced_json_after_reasoning():
    text = 'Example\n```json\n{"ok":true}\n```'
    assert strip_cot_preamble("<think>private</think>\n" + text) == text
