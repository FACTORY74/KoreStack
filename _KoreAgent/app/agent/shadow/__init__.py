"""Opt-in observation only. The three engine hooks never return routing advice."""
import json
import logging
import os
import threading
import time
from dataclasses import dataclass

from .assessment import ENVIRONMENT, catalogue, compare, score_report

_lock     = threading.Lock()
_worker   = threading.BoundedSemaphore(1)
_sessions = {}
_log      = logging.getLogger(__name__)


@dataclass
class Trial:
    """Process-local counters only. Never retain prompts or tool results here."""
    compared: int = 0
    skipped:  int = 0
    failed:   int = 0
    used:     int = 0
    missed:   int = 0
    unused:   int = 0
    last:     str = "No observations yet."


def command(arg, ctx):
    session = ctx.session_id
    action  = arg.strip().lower()
    if not session or action not in ("", "status", "on", "off"):
        ctx.output("Usage in a chat: /shadow on | off | status", "dim")
        return
    with _lock:
        if action == "on":
            _sessions.setdefault(session, Trial())
        elif action == "off":
            _sessions.pop(session, None)
        trial = _sessions.get(session)
        if trial is None:
            message = "Shadow routing is off for this chat. Use /shadow on to compare decisions."
        else:
            message = (
                "Shadow routing is on for this chat until /shadow off or restart. "
                "The existing planner controls execution.\n"
                f"Compared {trial.compared}, skipped {trial.skipped}, failed {trial.failed}. "
                f"Missed {trial.missed} of {trial.used} used families, {trial.unused} selected but unused.\n"
                + trial.last
            )
    ctx.output(message, "info")


def register_shadow_command(registry, descriptions):
    registry["/shadow"]     = command
    descriptions["/shadow"] = ("on | off | status  Compare routing without changing execution. "
                               "On enables this chat until restart. Off clears counters and stops comparisons. "
                               "Status (default) shows scores and the tools in each category.")


def forget_shadow(session):
    """Reusing the name of a deleted chat must never re-enable observation."""
    with _lock:
        _sessions.pop(session, None)


class Disabled:
    def on_stop(self, clear):
        return clear

    def planned(self, *args):
        pass

    def finish(self, *args, **kwargs):
        pass


_OFF = Disabled()


def capture_shadow(session, conversation, prompt, catalog, history, summary, inventory, binding, logger):
    """Freeze only pre-plan inputs. Webchat commands use the public session ID."""
    try:
        external = str((conversation or {}).get("external_id") or "").strip()
        if external.startswith("webchat_"):
            session = external.removeprefix("webchat_")
        with _lock:
            trial = _sessions.get(session)
        if trial is None:
            if hasattr(logger, "log_file_only"):
                logger.log_file_only("[routing] Shadow off for this chat. Use /shadow on before a prompt to compare category scores.")
            return _OFF
        if hasattr(logger, "log_file_only"):
            logger.log_file_only("[routing] Shadow on. Scores follow execution. Use /shadow status for the latest comparison.")
        state = dict(environment=ENVIRONMENT, request=prompt, history=history,
                     prior_summary=summary[-1600:], working_data=inventory,
                     scheduled_delivery_configured=bool(binding))
        questions, index = catalogue(catalog)
        return Observation(session, trial, logger.file_path, json.dumps(state), questions, index, len(catalog))
    except Exception:
        _log.warning("Shadow capture unavailable", exc_info=True)
        return _OFF


class Observation:
    def __init__(self, session, trial, path, state, questions, index, size):
        self.session   = session
        self.trial     = trial
        self.path      = path
        self.state     = state
        self.questions = questions
        self.index     = index
        self.started   = time.monotonic()
        self.stopped   = False
        self.report    = dict(version=2, catalogue_size=size, planned=[])

    def on_stop(self, clear):
        # The execution loop consumes and clears its event before returning.
        def acknowledge():
            self.stopped = True
            clear()
        return acknowledge

    def planned(self, plan, decisions):
        # Snapshot before the independent completion review reuses Decisions.
        try:
            self.report.update(planner_id=decisions.call_id, planner_tokens=decisions.prompt_tokens,
                               planner_output_tokens=decisions.completion_tokens,
                               planner_seconds=round(time.monotonic() - self.started, 3),
                               mode=plan.get("mode", "fallback"), planned=list(plan.get("tools", [])))
        except Exception:
            _log.warning("Shadow planner metrics unavailable", exc_info=True)

    def active(self):
        with _lock:
            return _sessions.get(self.session) is self.trial

    def finish(self, success, outputs, stopped=False, exposed=0):
        """Drop excess observations instead of building a backlog of chat data."""
        try:
            if not self.active():
                return
            self.report.update(run_success=success, initially_exposed=exposed,
                               attempted=[item.function for item in outputs],
                               successful=[item.function for item in outputs if not item.is_error])
            stopped = stopped or self.stopped
            if stopped or not _worker.acquire(blocking=False):
                self.record("skipped", "stopped" if stopped else "worker busy")
                return
            try:
                threading.Thread(target=self.run, name="KoreAgent-shadow", daemon=True).start()
            except Exception:
                _worker.release()
                raise
        except Exception:
            _log.warning("Shadow submission unavailable", exc_info=True)

    def run(self):
        try:
            from .transport import decide, local_counts

            state = json.loads(self.state)
            if "local_research" in self.questions:
                counts = local_counts()
                if counts:
                    state["cached_source_counts"] = counts
            if not self.active():
                return
            # Never send the observed plan, tool calls or outcome to Clef.
            answers, metrics = decide(state, self.questions, self.report.get("planner_id"))
            self.report.update(metrics)
            self.report.update(compare(self.questions, self.index, answers, self.report["planned"],
                                       self.report["attempted"], self.report["successful"]))
            self.record("compared")
        except Exception as exc:
            # Transport exceptions can include request content. Log only type.
            self.record("failed", type(exc).__name__)
        finally:
            _worker.release()

    def record(self, status, reason=""):
        report = self.report
        report.update(status=status, reason=reason)
        with _lock:
            if _sessions.get(self.session) is not self.trial:
                return
            trial = self.trial
            if status == "compared":
                trial.compared += 1
                trial.used     += len(report["used_families"])
                trial.missed   += len(report["missed"])
                trial.unused   += len(report["unused"])
                trial.last      = score_report(report)
            else:
                trial.skipped += int(status == "skipped")
                trial.failed  += int(status == "failed")
                trial.last     = f"Last observation {status} ({reason})."
            detail = trial.last

        # The foreground logger may already be closed. Append to its existing
        # file only, without recreating a log removed by retention or the user.
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND)
            with os.fdopen(fd, "a", encoding="utf-8") as stream:
                stream.write(detail + "\n[shadow] " + json.dumps(report, ensure_ascii=True) + "\n")
        except OSError:
            _log.warning("Shadow report could not be appended to the run log")
