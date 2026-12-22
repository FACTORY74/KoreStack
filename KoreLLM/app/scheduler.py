"""Single event-loop admission controller. Provider I/O runs off the event loop."""
import asyncio
import logging
import time
from dataclasses import dataclass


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
        self.infer = infer
        self.paused = False
        self.managing = False
        self.waiting = {}
        self.active = {}

    def submit(self, request, on_token=None):
        if len(self.waiting) >= 128:
            raise Rejected(429, "Inference queue full.")
        model = self.settings.decision_model if request["kind"] == "decision" else self.settings.chat_model
        if not model:
            raise Rejected(503, "No model configured for this request.")
        if request.get("model") and request["model"].casefold() != model.casefold():
            raise Rejected(422, "Use the configured model. Per-call model overrides are not supported.")
        request.update(model=model, queued=time.time())
        loop = asyncio.get_running_loop()
        key = self.history.enqueue(request)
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
        if self.managing:
            return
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
            self.history.update(ticket.key, "running")
            self.active[ticket.key] = asyncio.create_task(self._run(ticket))

    async def _run(self, ticket):
        try:
            result = await asyncio.to_thread(self.infer, self.settings.model_dump(), ticket.request, ticket.on_token)
        except Exception as exc:
            self.history.update(ticket.key, "failed")
            logging.error("Inference %s failed: %s", ticket.key, type(exc).__name__)
            code = 422 if isinstance(exc, ValueError) else 504 if isinstance(exc, TimeoutError) else 502
            ticket.future.set_exception(Rejected(code, str(exc)))
        else:
            self.history.update(ticket.key, "completed", result)
            ticket.future.set_result(result)
        finally:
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
