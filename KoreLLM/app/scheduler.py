"""Single event-loop admission controller. Provider I/O runs off the event loop."""
import asyncio
import logging
import time
from dataclasses import dataclass

from . import call_log


class Rejected(RuntimeError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


@dataclass
class Ticket:
    key: int
    request: dict
    created: float
    future: asyncio.Future
    on_token: object

    def rank(self, now):
        # Promote one level every two minutes. Oldest wins ties, including at P1.
        return max(1, self.request["priority"] - int((now - self.created) / 120)), self.key


class Scheduler:
    def __init__(self, history, settings, infer):
        self.history = history
        self.settings = settings
        self.saved = settings
        self.infer = infer
        self.paused = False
        self.managing = False
        self.waiting = {}
        self.active = {}
        self.last_demand = 0.0
        self.background = set()
        self.forecast = {}

    async def sample_capacity(self):
        while True:
            model = self.saved.chat_model
            demand = bool(self.waiting or self.active.keys() - self.background)
            try:
                sample = await asyncio.to_thread(self.history.sample, time.time(), model, demand,
                                                 self.paused or self.managing, bool(self.background))
                self.forecast = dict(sample, model=model)
            except Exception:
                logging.exception("KoreLLM capacity measurement failed")
            await asyncio.sleep(15)

    def submit(self, request, on_token=None):
        # Admission and dispatch run on the same event loop without an intervening await.
        # A deferred job must never enter the ageing queue or consume a call ID.
        if request.get("opportunistic"):
            forecast = self.forecast
            busy_period = (forecast.get("observations", 0) >= 3
                           and forecast.get("model") == self.saved.chat_model
                           and forecast["bucket"] == int(time.time() // 900) * 900
                           and forecast["demand_fraction"] >= 0.5)
            if (self.paused or self.managing or self.waiting or self.active
                    or time.monotonic() - self.last_demand < (90 if busy_period else 15)):
                raise Rejected(429, "No spare inference capacity. Retry later.")
        if len(self.waiting) >= 128:
            raise Rejected(429, "Inference queue full.")
        model = self.saved.decision_model if request["kind"] == "decision" else self.saved.chat_model
        if not model:
            raise Rejected(503, "No model configured for this request.")
        if request.get("model") and request["model"].casefold() != model.casefold():
            raise Rejected(422, "Use the configured model. Per-call model overrides are not supported.")
        request.update(model=model, queued=time.time())
        loop = asyncio.get_running_loop()
        key = self.history.enqueue(request, self.saved.model_dump())
        ticket = Ticket(key, request, loop.time(), loop.create_future(), on_token)
        self.waiting[key] = ticket
        expiry = loop.call_later(request["queue_timeout"], self.cancel, key, "expired")
        ticket.future.add_done_callback(lambda _: expiry.cancel())
        self.dispatch()
        return ticket

    def cancel(self, key, status="cancelled"):
        ticket = self.waiting.pop(key, None)
        if not ticket:
            return False
        self.history.update(key, status)
        ticket.future.set_exception(Rejected(504 if status == "expired" else 409, f"Queued request {status}."))
        return True

    def dispatch(self):
        if self.managing or (self.active and self.settings.chat_model != self.saved.chat_model):
            return
        self.settings = self.saved
        now = asyncio.get_running_loop().time()
        for ticket in sorted(self.waiting.values(), key=lambda t: t.rank(now)):
            if len(self.active) >= self.settings.concurrency:
                break
            if self.paused and ticket.request["priority"] >= 3:
                continue
            if now - ticket.created >= ticket.request["queue_timeout"]:
                self.cancel(ticket.key, "expired")
                continue
            del self.waiting[ticket.key]
            if ticket.request["kind"] != "decision" and ticket.request["model"] != self.settings.chat_model:
                ticket.request["model"] = self.settings.chat_model
                self.history.retarget(ticket.key, ticket.request, self.settings.model_dump())
            self.history.update(ticket.key, "running")
            if ticket.request.get("opportunistic"):
                self.background.add(ticket.key)
            self.active[ticket.key] = asyncio.create_task(self._run(ticket))

    async def _run(self, ticket):
        trace = {}
        try:
            with call_log.capture(trace):
                result = await asyncio.to_thread(self.infer, self.settings.model_dump(), ticket.request, ticket.on_token)
        except Exception as exc:
            code = 422 if isinstance(exc, ValueError) else 504 if isinstance(exc, TimeoutError) else 502
            trace["error"] = {"type": type(exc).__name__, "message": str(exc), "status": code}
            await asyncio.to_thread(self.history.update, ticket.key, "failed", None, trace)
            logging.error("Inference %s failed: %s", ticket.key, type(exc).__name__)
            ticket.future.set_exception(Rejected(code, str(exc)))
        else:
            await asyncio.to_thread(self.history.update, ticket.key, "completed", result, trace)
            ticket.future.set_result(result)
        finally:
            self.background.discard(ticket.key)
            if not ticket.request.get("opportunistic"):
                self.last_demand = time.monotonic()
            del self.active[ticket.key]
            self.dispatch()

    def detach(self, ticket):
        # A disconnected caller can withdraw a queued request. Never release a running
        # slot before the provider actually returns, even if the caller goes away.
        self.cancel(ticket.key)
        if ticket.future.done():
            ticket.future.exception()
        else:
            ticket.future.add_done_callback(lambda future: future.exception())
