# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License; see LICENSE.

"""Order AI turns and outbox history writes against ADK's session revision."""

from __future__ import annotations

import asyncio
from functools import wraps
import logging
import uuid
import weakref

_LOCKS = weakref.WeakKeyDictionary()
LOGGER = logging.getLogger(__name__)


def conversation_write_lock(user_id: str, session_id: str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    locks = _LOCKS.setdefault(loop, weakref.WeakValueDictionary())
    key = (str(user_id), str(session_id))
    lock = locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        locks[key] = lock
    return lock


def serialize_conversation_turn(function):
    @wraps(function)
    async def wrapped(request, *args, **kwargs):
        if not request.session_id:
            request.session_id = str(uuid.uuid4())
        user_id, session_id = str(request.user_id or ""), str(request.session_id or "")
        lock = conversation_write_lock(user_id, session_id)
        try:
            async with lock:
                return await function(request, *args, **kwargs)
        finally:
            # A tool can queue a notice while this turn holds the session. The
            # outbox must not append to ADK's independently loaded revision then.
            try:
                from shared.scheduler_service import flush_pending_notifications_for_owner
                await flush_pending_notifications_for_owner(canonical_user_id=user_id)
            except Exception:
                LOGGER.exception("Conversation follow-ups remain queued for retry")
    return wrapped
