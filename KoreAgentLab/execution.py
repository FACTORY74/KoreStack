"""Fixed prompts and independent outcome checks for the isolated execution suite."""
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from jsonschema import ValidationError, validate


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from KoreFile import Workspace, get_datauser_root
from KoreFile.filesystem import normalize_datauser_relative_path
from KoreFile.tools import TOOLS


# An example is eligible only when the library also declares a result check.
FILE_TESTS = {name: spec for name, spec in TOOLS.items() if spec.prompt and spec.expected}
PROMPTS = {
    "get_datetime_data":    "What is the current local date, day of the week and exact time on this computer?",
    "get_system_info_dict": "Check the host system and report its operating system and Python version.",
    **{name: spec.prompt for name, spec in FILE_TESTS.items()},
}
PATHS = {name: spec.example["path"] for name, spec in FILE_TESTS.items() if "path" in spec.example}


def fixed_cases(catalogue, target=None):
    skills = {d["function"]["name"]: skill for skill, defs in catalogue.groups.items() for d in defs}
    return [dict(target=name, prompt=prompt, skill=skills.get(name), status="pending", fixed=True)
            for name, prompt in PROMPTS.items() if not target or name == target]


def dispatch(case, calls, schemas):
    """Only an actual advertised, matching native call may reach the worker, at most once."""
    target = case["target"]
    schema = next((d["function"] for d in schemas if d["function"]["name"] == target), None)
    matches = [c["function"] for c in calls if c["function"]["name"] == target]
    if target not in PROMPTS or not schema or not matches:
        return dict(ran=False, verified=False, detail="No matching advertised call")
    if len(matches) != 1:
        return dict(ran=False, verified=False, detail="Duplicate target calls blocked")
    try:
        args = matches[0].get("arguments", {})
        args = json.loads(args) if isinstance(args, str) else args
        params = schema["parameters"]
        validate(args, {**params, "type": "object", "additionalProperties": False})
        if target in PATHS:
            path = normalize_datauser_relative_path(args["path"])
            if path != PATHS[target]:
                raise ValueError("Unexpected test path")
        if len(json.dumps(args)) > 4096:
            raise ValueError("Oversized arguments")
    except (ValidationError, ValueError, TypeError, KeyError, AttributeError):
        return dict(ran=False, verified=False, detail="Rejected arguments or wrong fixture path")

    # Resolve all suite data paths before importing any Agent2 module in the child.
    # No process-wide changes to the lab or interactive Agent2 environment.
    with Workspace.temporary() as files:
        root = files.root.parent
        env  = dict(os.environ, KOREAGENT2_OFFLINE="1", KORE_SUITE_DATAROOT=str(root), KORE_SUITE_DATAUSER=str(root / "datauser"),
                    KORE_SUITE_DATACONTROL=str(root / "datacontrol"), KOREAGENT2_DATA_DIR=str(root / "agent"),
                    PYTHONIOENCODING="utf-8")
        try:
            child = subprocess.run([sys.executable, str(Path(__file__).resolve())], cwd=root, env=env,
                                   input=json.dumps([target, args]), capture_output=True, encoding="utf-8",
                                   timeout=20, check=True)
        except (subprocess.SubprocessError, OSError) as exc:
            raise ValueError(f"Execution worker unavailable ({type(exc).__name__})") from exc
        return json.loads(child.stdout)


def verify(name, result, workspace):
    if name == "get_datetime_data":
        stamp = datetime.fromisoformat(result["date"] + "T" + result["time"])
        return abs((datetime.now() - stamp).total_seconds()) < 30 and result["day_name"] == stamp.strftime("%A")
    if name == "get_system_info_dict":
        return bool(result.get("os") and result.get("python_version"))
    spec = FILE_TESTS[name]
    if name in {"file_write", "file_append"}:
        return workspace.read_text(spec.example["path"]).rstrip("\n") == spec.expected
    if name == "folder_create":
        return workspace.is_dir(spec.expected)
    if name in {"file_find", "folder_find", "folder_ls", "file_ls"}:
        return spec.expected in result.splitlines() and (name != "file_ls" or "/inbox/archive/" in result.splitlines())
    return result == spec.expected


def worker():
    root  = Path(__file__).resolve().parents[1]
    agent = root / "KoreAgent2/app"
    sys.path[:0] = [str(root), str(agent)]
    from skill_executor import execute_tool_call
    from skill_manager import skill_manager
    from skills_catalog_builder import load_skills_payload

    name, args = json.load(sys.stdin)
    workspace  = Path.cwd().resolve() / "datauser"
    if name not in PROMPTS or get_datauser_root() != workspace or skill_manager.get_tool(name):
        raise ValueError("Fixture isolation check failed")
    files = Workspace(workspace)
    files.mkdir("/inbox/archive")
    files.write_text("/inbox/receipt.txt", "Received")
    files.write_text("/brief.txt", "Weather station 47")
    files.write_text("/notes.txt", "Original line\n")
    payload = load_skills_payload(agent / "system_skills/skills_catalog.json")
    # File tools must not read or update the live default conversation's directory.
    with patch("sessions.korechat_client.get_base_url", return_value=None):
        output = execute_tool_call(name, args, payload, PROMPTS[name], active_tool_names={name})
    try:
        passed = not output.is_error and verify(name, output.result, files)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        passed = False
    detail = "Tool returned an error" if output.is_error else "Result verified" if passed else "Result mismatch"
    print(json.dumps(dict(ran=True, verified=passed, detail=detail, arguments=args)))


if __name__ == "__main__":
    worker()
