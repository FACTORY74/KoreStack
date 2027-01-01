from agent_variant import LABEL
from datetime import date
from datetime import timedelta
from typing import Callable

from agent.orchestration.engine import request_stop
from agent.orchestration.engine import get_sandbox_enabled
from agent.orchestration.engine import set_sandbox_enabled
from input_layer.slash_command_context import SlashCommandContext
from input_layer.slash_command_handlers_scripts import register_script_slash_commands
from input_layer.slash_command_handlers_sessions import register_session_slash_commands
from utils.workspace_utils import get_logs_dir
from utils.suite_version import SUITE_VERSION
from working_data import working_data_clear


def handle(text: str, ctx: SlashCommandContext) -> bool:
    stripped = text.strip()
    if not stripped.startswith("/"):
        return False

    parts = stripped.split(None, 1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    handler = _REGISTRY.get(cmd)
    if handler is None:
        ctx.output(f"Unknown command '{cmd}'.  Type /help for available commands.", "dim")
        return True

    handler(arg, ctx)
    return True


def _cmd_help(arg: str, ctx: SlashCommandContext) -> None:
    ctx.output("Available slash commands:", "info")
    for name, description in sorted(_DESCRIPTIONS.items()):
        ctx.output(f"  {name:<16} {description}", "item")


def _cmd_rounds(arg: str, ctx: SlashCommandContext) -> None:
    if not arg:
        ctx.output(f"Usage: /rounds <n>  |  current: {ctx.config.max_iterations}", "dim")
        return
    try:
        value = int(arg.strip())
    except ValueError:
        ctx.output(f"Invalid value '{arg}' - must be a positive integer (e.g. /rounds 6).", "error")
        return
    if value < 1:
        ctx.output("Rounds must be at least 1.", "error")
        return
    old = ctx.config.max_iterations
    ctx.config.max_iterations = value
    ctx.output(f"Max tool rounds changed: {old} -> {value}", "success")


def _cmd_stoprun(arg: str, ctx: SlashCommandContext) -> None:
    request_stop("stoprun")
    ctx.output("Stop requested. Active run will halt after its current LLM round.", "info")


def _cmd_compact(arg: str, ctx: SlashCommandContext) -> None:
    if arg:
        ctx.output("Usage: /compact", "dim")
        return
    if ctx.compress_history is None:
        ctx.output("Context compaction is unavailable for this input source.", "error")
        return
    try:
        ctx.output(ctx.compress_history(), "success")
    except Exception as exc:
        ctx.output(f"Could not queue context compaction: {exc}", "error")


def _cmd_version(arg: str, ctx: SlashCommandContext) -> None:
    ctx.output(f"{LABEL} {SUITE_VERSION}", "info")


def _cmd_sandbox(arg: str, ctx: SlashCommandContext) -> None:
    sub = arg.strip().lower()
    if sub == "on":
        set_sandbox_enabled(True)
        ctx.output("Python sandbox enabled - imports restricted to the safe whitelist.", "success")
    elif sub == "off":
        set_sandbox_enabled(False)
        ctx.output("Python sandbox disabled - code snippets run with full Python access.", "success")
        ctx.output("Warning: /sandbox off allows unrestricted code execution. Re-enable with /sandbox on.", "dim")
    else:
        state = "on" if get_sandbox_enabled() else "off"
        ctx.output(f"Usage: /sandbox <on|off>  |  current: {state}", "dim")


def _cmd_deletelogs(arg: str, ctx: SlashCommandContext) -> None:
    import re
    import shutil

    if not arg.strip():
        ctx.output("Usage: /deletelogs <days>  |  delete log date-folders older than N days", "dim")
        return
    try:
        days = int(arg.strip())
    except ValueError:
        ctx.output(f"Invalid value '{arg}' - must be an integer number of days.", "error")
        return
    if days < 1:
        ctx.output("Days must be at least 1.", "error")
        return

    cutoff = date.today() - timedelta(days=days)
    date_re = re.compile(r"^\d{4}-\d{2}-\d{2}$")
    deleted = []
    errors = []
    for base_dir in (get_logs_dir(),):
        if not base_dir.exists():
            continue
        for folder in sorted(base_dir.iterdir()):
            if not folder.is_dir() or not date_re.match(folder.name):
                continue
            try:
                folder_date = date.fromisoformat(folder.name)
            except ValueError:
                continue
            if folder_date <= cutoff:
                try:
                    shutil.rmtree(folder)
                    deleted.append(f"{base_dir.name}/{folder.name}")
                except Exception as exc:
                    errors.append(f"{base_dir.name}/{folder.name}: {exc}")

    stray_deleted = []
    stray_errors = []
    for base_dir in (get_logs_dir(),):
        if not base_dir.exists():
            continue
        for item in sorted(base_dir.iterdir()):
            if item.is_file():
                try:
                    item.unlink()
                    stray_deleted.append(f"{base_dir.name}/{item.name}")
                except Exception as exc:
                    stray_errors.append(f"{base_dir.name}/{item.name}: {exc}")

    if deleted:
        ctx.output(f"Deleted {len(deleted)} date-folder(s):", "success")
        for entry in deleted:
            ctx.output(f"  {entry}", "item")
    else:
        ctx.output(f"No date-folders older than {days} day(s) found.", "dim")
    if stray_deleted:
        ctx.output(f"Deleted {len(stray_deleted)} stray file(s):", "success")
        for entry in stray_deleted:
            ctx.output(f"  {entry}", "item")
    for err in errors + stray_errors:
        ctx.output(f"Error deleting {err}", "error")


def _cmd_workspace(arg: str, ctx: SlashCommandContext) -> None:
    if arg.strip().lower() != "clear":
        ctx.output("Usage: /workspace clear", "dim")
        return
    if not ctx.session_id:
        ctx.output("No active chat workspace is available to clear.", "error")
        return
    working_data_result = working_data_clear(ctx.session_id)
    ctx.clear_history()
    ctx.output(f"Workspace and conversation history cleared: {working_data_result}", "success")


_REGISTRY: dict[str, Callable] = {
    "/help": _cmd_help,
    "/rounds": _cmd_rounds,
    "/stoprun": _cmd_stoprun,
    "/compact": _cmd_compact,
    "/version": _cmd_version,
    "/sandbox": _cmd_sandbox,
    "/deletelogs": _cmd_deletelogs,
    "/workspace": _cmd_workspace,
}

_DESCRIPTIONS: dict[str, str] = {
    "/help": "List available slash commands",
    "/rounds": "<n>  Set max tool-call rounds per prompt (e.g. /rounds 6)",
    "/stoprun": "Cancel the active LLM run (after its current round) and clear all pending queued prompts",
    "/compact": "Run immediate semantic compaction of this conversation's older context",
    "/version": "Show framework version, active model, and context size",
    "/sandbox": "<on|off>  Enable/disable Python code execution sandbox (import whitelist + blocked builtins)",
    "/deletelogs": "<days>  Delete log date-folders older than N days (e.g. /deletelogs 10)",
    "/workspace": "clear  Reset this chat's history and Working Data",
}

register_script_slash_commands(_REGISTRY, _DESCRIPTIONS)
register_session_slash_commands(_REGISTRY, _DESCRIPTIONS)
