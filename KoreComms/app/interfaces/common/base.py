# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Abstract base class for all KoreComms interface adapters.
#
# To add a new interface type:
#   1. Create a package under app/interfaces/<type>/.
#   2. Subclass BaseInterface and implement poll() and route_reply().
#   3. Register the type string in app/interfaces/common/registry.py.
#
# Abstract methods:
#   poll(db_path, kc_base_url) -> None     -- check for new inbound messages
#   route_reply(conversation, message_text) -> list[dict]|None  -- send an outbound reply
#
# Related modules:
#   - app/interfaces/common/registry.py    -- maps type strings to adapter classes
#   - app/poller.py                        -- calls poll() and route_reply() in the loop
# MARK: FUNCTIONS
# Primary types: BaseInterface.
# Function inventory:
# - __init__: Implements the   init   operation for this module.
# - poll: Implements the poll operation for this module.
# - route_reply: Implements the route reply operation for this module.
# - send_new: Implements the send new operation for this module.
# ====================================================================================================
from __future__ import annotations

from abc import ABC, abstractmethod


class BaseInterface(ABC):
    """Adapter contract that every interface type must satisfy."""

    def __init__(self, interface_id: int, name: str, config: dict) -> None:
        self.interface_id = interface_id
        self.name = name
        self.config = config

    @abstractmethod
    def poll(self) -> list[dict]:
        """Fetch new inbound messages from this channel.

        Returns a list of message dicts. Non-email adapters return routing
        records containing:
            external_message_id  str       – stable, unique ID for de-duplication
            external_thread_id   str       – groups messages into a conversation
            sender               str       – display name / address
            subject              str|None  – subject line if applicable
            content              str       – plain-text body
            channel_type         str       – e.g. "email", "manual"

        Email adapters return the ``email.received`` event defined
        by ``schemas/email.received.schema.json``. The poller validates and
        unwraps its ``message`` object before applying the routing contract.

        Must be idempotent (safe to call repeatedly).
        Must NOT write to the database directly.
        """
        ...

    def acknowledge_poll(self) -> None:
        """Advance any provider cursor only after the poller has persisted the batch."""

    def route_email_reply(self, conversation_id: int, content: str, parent: dict) -> list[dict] | None:
        raise NotImplementedError("This interface cannot deliver correlated email")

    @abstractmethod
    def route_reply(self, conversation_id: int, content: str) -> list[dict] | None:
        """Deliver *content* as a reply through this channel.

        *conversation_id* is the local KoreComms conversation ID. The adapter
        may read routing metadata (external thread ID, recipient, etc.) from
        the database, but must not write message content.  Adapters may return
        per-recipient delivery receipts when the channel provides them.
        """
        ...

    @abstractmethod
    def send_new(self, recipient: str, subject: str, content: str) -> dict:
        """Send a brand-new outbound message through this channel.

        Returns a dict containing at minimum:
            external_thread_id  str  – channel reference for future replies
            external_message_id str  – unique ID of the sent message
        """
        ...
