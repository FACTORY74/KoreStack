# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Background maintenance loop for durable event state. It periodically releases abandoned worker
# claims and removes stale delivery notifications, allowing recovery after worker loss without
# burdening request handlers. The caller supplies the stop event so service lifecycle management
# remains in the API startup module.
# MARK: FUNCTIONS
# Function inventory:
# - reaper_loop: Implements the reaper loop operation for this module.
# ====================================================================================================

import logging
import threading
import time

from app import database as db
from app.runtime.stream import push_event


logger = logging.getLogger(__name__)


def reaper_loop(stop_event: threading.Event) -> None:
    next_retention = time.monotonic() + 3600
    while not stop_event.wait(60):
        try:
            db.release_stale_claims()
        except Exception as exc:
            logger.warning("Reaper error: %s", exc)
        try:
            db.clear_stale_outbound_ready()
        except Exception as exc:
            logger.warning("Reaper outbound_ready cleanup error: %s", exc)
        if time.monotonic() >= next_retention:
            next_retention = time.monotonic() + 3600
            try:
                for conversation_id in db.retention_cleanup():
                    push_event("conv_deleted", conversation_id)
            except Exception as exc:
                logger.warning("Reaper retention error: %s", exc)
