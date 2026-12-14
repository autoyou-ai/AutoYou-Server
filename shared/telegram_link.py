# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License. See LICENSE.

"""AutoYou Telegram Link: background AutoPair between an app's own bot and this computer's bot.

Telegram Bot API 10.0 lets two bots that both turned on Bot-to-Bot
Communication Mode (``setMySettings(can_communicate_with_bots=True)``) send
each other private messages with ``sendMessage(chat_id="@username")``. An
AutoYou app holds the token of a bot its owner created in @BotFather and
uses it to carry the ordinary AutoPair commands to this computer's bot, with
no Telegram app in between. The commands keep their own protection: in
Secure and Secure Professional the offer and answer are CPace/PAKE
encrypted with the pairing password, so Telegram only relays ciphertext.

Wire format (both directions, one Telegram text message per frame)::

    AYL1 <request id>.<part>/<parts>
    <part of the command text>

``request id`` is 16 lowercase hex characters chosen by the app; the reply
reuses it. A command longer than one frame is split into at most
``MAX_FRAMES`` parts in order. Only pairing commands are accepted:
``/autopair_hello``, ``/autopair`` and the ``/ayl_ping`` reachability check.

Who may ask (``policy``):

* ``approve`` (default): a device bot this computer does not know yet cannot
  start pairing. Its first message is listed for the owner as a request (bot id
  and @username, kept in memory only), and pairing is accepted once the owner
  approves it in the admin page.
* ``listed``: only device bots the owner approved or added by @username. Others
  get no reply.
* ``anyone``: any device bot may try; the pairing password decides.

The pairing password is still required in every case. A bot added by @username
is pinned to its bot id the first time it writes.

Telegram Serverless is deliberately not used: its endpoints answer only a
Mini App opened inside Telegram, and turning it on for a bot moves that
bot's updates away from this computer.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Deque, Dict, List, Optional, Tuple

LOGGER = logging.getLogger(__name__)

PROTOCOL_VERSION = 1
FRAME_PREFIX = "AYL1"
# Telegram accepts 1-4096 characters per message; leave room for the header.
CHUNK_CHARS = 3500
MAX_FRAMES = 8
MAX_MESSAGE_CHARS = CHUNK_CHARS * MAX_FRAMES
REASSEMBLY_TTL_SECONDS = 60.0
MAX_PENDING_REQUESTS = 64
PING_COMMAND = "/ayl_ping"
PONG_COMMAND = "/ayl_pong"
ERROR_COMMAND = "/ayl_error"
PAIRING_PREFIXES: Tuple[str, ...] = ("/autopair_hello\n", "/autopair\n")
SUCCESS_PREFIX = "/autopair_answer\n"
CONFIG_SECTION = "link"
MAX_DEVICES = 64

# Attempts are commands (a Tier A pair sends two). Unknown bots share one
# small pool so a crowd of throwaway bots cannot outpace a single device.
KNOWN_DEVICE_LIMIT = (30, 600.0)
NEW_DEVICE_LIMIT = (6, 600.0)
NEW_DEVICE_POOL_LIMIT = (30, 600.0)
ERROR_REPLY_INTERVAL_SECONDS = 60.0

# Requests from bots the owner has not approved. They cost this computer no
# storage, and every reply to them comes out of one shared pool.
APPROVAL_ERROR = "approval_required"
MAX_REQUESTS = 16
REQUEST_TTL_SECONDS = 1800.0
STRANGER_REPLY_LIMIT = (6, 600.0)
STRANGER_REPLY_POOL_LIMIT = (60, 600.0)
# Bound for per-sender bookkeeping, which strangers can otherwise grow.
MAX_TRACKED_SENDERS = 256

_FRAME_RE = re.compile(r"^AYL1 ([0-9a-f]{16})\.([1-9][0-9]?)/([1-9][0-9]?)\n", re.DOTALL)
_REQUEST_ID_RE = re.compile(r"^[0-9a-f]{16}$")
_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")


@dataclass(frozen=True)
class Frame:
    request_id: str
    index: int
    total: int
    chunk: str


def new_request_id() -> str:
    return secrets.token_hex(8)


def normalize_bot_username(value: Any) -> str:
    """Return a bot @username without the @, or "" when it is not a valid username."""
    text = str(value or "").strip()
    if text.lower().startswith("https://t.me/"):
        text = text[len("https://t.me/"):]
    text = text.lstrip("@").split("?", 1)[0].strip("/")
    return text if _USERNAME_RE.fullmatch(text) else ""


def encode_frames(request_id: str, text: str, *, chunk_chars: int = CHUNK_CHARS) -> List[str]:
    """Split one command into Telegram-sized frames."""
    if not _REQUEST_ID_RE.fullmatch(str(request_id or "")):
        raise ValueError("Telegram Link request ids are 16 lowercase hex characters")
    body = str(text or "")
    if not body:
        raise ValueError("Nothing to send")
    if chunk_chars < 1:
        raise ValueError("chunk_chars must be positive")
    chunks = [body[offset:offset + chunk_chars] for offset in range(0, len(body), chunk_chars)]
    if len(chunks) > MAX_FRAMES:
        raise ValueError("The pairing message is too long for Telegram Link")
    total = len(chunks)
    return [f"{FRAME_PREFIX} {request_id}.{index}/{total}\n{chunk}" for index, chunk in enumerate(chunks, start=1)]


def parse_frame(text: Any) -> Optional[Frame]:
    if not isinstance(text, str) or not text.startswith(FRAME_PREFIX + " "):
        return None
    match = _FRAME_RE.match(text)
    if not match:
        return None
    index, total = int(match.group(2)), int(match.group(3))
    if total > MAX_FRAMES or index > total:
        return None
    chunk = text[match.end():]
    if not chunk or len(chunk) > CHUNK_CHARS:
        return None
    return Frame(match.group(1), index, total, chunk)


class FrameAssembler:
    """Bounded reassembly of framed commands, keyed by sender and request id."""

    def __init__(self, *, ttl_seconds: float = REASSEMBLY_TTL_SECONDS, max_pending: int = MAX_PENDING_REQUESTS,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._ttl = float(ttl_seconds)
        self._max_pending = int(max_pending)
        self._clock = clock
        self._pending: "OrderedDict[Tuple[str, str], Dict[str, Any]]" = OrderedDict()

    def _expire(self, now: float) -> None:
        for key in [key for key, entry in self._pending.items() if now - entry["started"] > self._ttl]:
            self._pending.pop(key, None)

    def add(self, sender_key: str, frame: Frame) -> Optional[str]:
        now = self._clock()
        self._expire(now)
        if frame.total == 1:
            return frame.chunk
        key = (str(sender_key), frame.request_id)
        entry = self._pending.get(key)
        if entry is None:
            while len(self._pending) >= self._max_pending:
                self._pending.popitem(last=False)
            entry = {"started": now, "total": frame.total, "parts": {}}
            self._pending[key] = entry
        if entry["total"] != frame.total:
            self._pending.pop(key, None)
            return None
        entry["parts"][frame.index] = frame.chunk
        if len(entry["parts"]) < entry["total"]:
            return None
        self._pending.pop(key, None)
        return "".join(entry["parts"][index] for index in range(1, entry["total"] + 1))

    def pending_count(self) -> int:
        return len(self._pending)


class SlidingWindowLimiter:
    def __init__(self, limit: int, window_seconds: float, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.limit = int(limit)
        self.window = float(window_seconds)
        self._clock = clock
        self._events: Dict[str, Deque[float]] = {}

    def allow(self, key: str) -> bool:
        now = self._clock()
        events = self._events.setdefault(str(key), deque())
        while events and now - events[0] > self.window:
            events.popleft()
        if len(events) >= self.limit:
            return False
        events.append(now)
        if len(self._events) > 4096:
            for stale in [name for name, items in self._events.items() if not items]:
                self._events.pop(stale, None)
        return True


# ── Configuration ───────────────────────────────────────────────────────────


POLICY_APPROVE = "approve"
POLICY_LISTED = "listed"
POLICY_ANYONE = "anyone"
POLICIES = (POLICY_APPROVE, POLICY_LISTED, POLICY_ANYONE)
MAX_ADDED_USERNAMES = 32


def default_link_config() -> Dict[str, Any]:
    return {"enabled": True, "allow_new_devices": True, "require_approval": True, "devices": {}, "added_usernames": []}


def apply_default_link_config(cfg: Dict[str, Any]) -> bool:
    """Fill ``cfg['telegram']['link']`` defaults in place. Returns True when something changed."""
    if not isinstance(cfg, dict):
        return False
    telegram_cfg = cfg.get("telegram")
    if not isinstance(telegram_cfg, dict):
        return False
    link = telegram_cfg.get(CONFIG_SECTION)
    changed = False
    if not isinstance(link, dict):
        link = {}
        telegram_cfg[CONFIG_SECTION] = link
        changed = True
    for key, value in default_link_config().items():
        if key not in link:
            link[key] = value
            changed = True
    if not isinstance(link.get("devices"), dict):
        link["devices"] = {}
        changed = True
    if not isinstance(link.get("added_usernames"), list):
        link["added_usernames"] = []
        changed = True
    return changed


def link_config(cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """A normalized read-only view of the Telegram Link settings."""
    telegram_cfg = (cfg or {}).get("telegram") if isinstance(cfg, dict) else None
    raw = telegram_cfg.get(CONFIG_SECTION) if isinstance(telegram_cfg, dict) else None
    merged = default_link_config()
    if isinstance(raw, dict):
        merged["enabled"] = bool(raw.get("enabled", True))
        merged["allow_new_devices"] = bool(raw.get("allow_new_devices", True))
        merged["require_approval"] = bool(raw.get("require_approval", True))
        devices = raw.get("devices")
        merged["devices"] = {str(key): dict(value) for key, value in devices.items()
                             if isinstance(value, dict)} if isinstance(devices, dict) else {}
        added = raw.get("added_usernames")
        names: List[str] = []
        for item in added if isinstance(added, list) else []:
            name = normalize_bot_username(item)
            if name and name.lower() not in {existing.lower() for existing in names}:
                names.append(name)
        merged["added_usernames"] = names[:MAX_ADDED_USERNAMES]
    return merged


def link_policy(cfg: Optional[Dict[str, Any]]) -> str:
    settings = link_config(cfg)
    if not settings["allow_new_devices"]:
        return POLICY_LISTED
    return POLICY_APPROVE if settings["require_approval"] else POLICY_ANYONE


def apply_policy(link_cfg: Dict[str, Any], policy: str) -> None:
    """Set the two stored switches from one of ``POLICIES``. Mutates ``link_cfg``."""
    if policy not in POLICIES:
        raise ValueError("Choose who can connect.")
    link_cfg["allow_new_devices"] = policy != POLICY_LISTED
    link_cfg["require_approval"] = policy == POLICY_APPROVE


def added_username_match(cfg: Optional[Dict[str, Any]], username: str) -> bool:
    lower = normalize_bot_username(username).lower()
    return bool(lower) and any(name.lower() == lower for name in link_config(cfg)["added_usernames"])


def add_username(cfg: Dict[str, Any], username: str) -> str:
    """Allow a device bot by @username before it has written. Mutates ``cfg``."""
    name = normalize_bot_username(username)
    if not name:
        raise ValueError("Enter a bot username, such as @my_phone_autoyou_bot.")
    apply_default_link_config(cfg)
    link = cfg["telegram"][CONFIG_SECTION]
    if any(str((entry or {}).get("username") or "").lower() == name.lower() for entry in link["devices"].values()):
        return name
    names = [item for item in link["added_usernames"] if normalize_bot_username(item).lower() != name.lower()]
    if len(names) >= MAX_ADDED_USERNAMES:
        raise ValueError("Remove a device bot before adding another.")
    link["added_usernames"] = names + [name]
    return name


def remove_added_username(cfg: Dict[str, Any], username: str) -> bool:
    apply_default_link_config(cfg)
    link = cfg["telegram"][CONFIG_SECTION]
    lower = normalize_bot_username(username).lower()
    before = len(link["added_usernames"])
    link["added_usernames"] = [item for item in link["added_usernames"] if normalize_bot_username(item).lower() != lower]
    return len(link["added_usernames"]) != before


def bind_added_device(cfg: Dict[str, Any], bot_id: str, username: str) -> None:
    """A bot added by @username wrote for the first time: pin it to its bot id. Mutates ``cfg``."""
    remove_added_username(cfg, username)
    approve_device(cfg, bot_id, username)


def link_enabled(cfg: Optional[Dict[str, Any]]) -> bool:
    telegram_cfg = (cfg or {}).get("telegram") if isinstance(cfg, dict) else None
    if not isinstance(telegram_cfg, dict) or not str(telegram_cfg.get("bot_token") or "").strip():
        return False
    return link_config(cfg)["enabled"]


def is_known_device(cfg: Optional[Dict[str, Any]], bot_id: str) -> bool:
    return str(bot_id) in link_config(cfg)["devices"]


def sender_allowed(cfg: Optional[Dict[str, Any]], bot_id: str, username: str = "") -> bool:
    if not link_enabled(cfg):
        return False
    settings = link_config(cfg)
    return (str(bot_id) in settings["devices"] or settings["allow_new_devices"]
            or (bool(username) and added_username_match(cfg, username)))


def needs_approval(cfg: Optional[Dict[str, Any]], bot_id: str) -> bool:
    settings = link_config(cfg)
    return settings["require_approval"] and str(bot_id) not in settings["devices"]


def _device_entry(cfg: Dict[str, Any], bot_id: str, stamp: int) -> Dict[str, Any]:
    apply_default_link_config(cfg)
    devices = cfg["telegram"][CONFIG_SECTION]["devices"]
    entry = devices.get(str(bot_id)) if isinstance(devices.get(str(bot_id)), dict) else None
    if entry is None:
        if len(devices) >= MAX_DEVICES:
            oldest = min(devices, key=lambda key: int((devices[key] or {}).get("last_paired_at")
                                                      or (devices[key] or {}).get("first_paired_at") or 0))
            devices.pop(oldest, None)
        entry = {"first_paired_at": stamp, "pair_count": 0}
        devices[str(bot_id)] = entry
    return entry


def approve_device(cfg: Dict[str, Any], bot_id: str, username: str, *, now: Optional[float] = None) -> Dict[str, Any]:
    """Allow a device bot the owner approved, before its first pairing. Mutates ``cfg``."""
    entry = _device_entry(cfg, bot_id, int(time.time() if now is None else now))
    entry["username"] = normalize_bot_username(username)
    return entry


def record_device(cfg: Dict[str, Any], bot_id: str, username: str, *, now: Optional[float] = None) -> Dict[str, Any]:
    """Remember a device bot after it completed a pairing. Mutates ``cfg``."""
    stamp = int(time.time() if now is None else now)
    entry = _device_entry(cfg, bot_id, stamp)
    entry["username"] = normalize_bot_username(username)
    entry["last_paired_at"] = stamp
    entry["pair_count"] = int(entry.get("pair_count") or 0) + 1
    return entry


def remove_device(cfg: Dict[str, Any], bot_id: str) -> bool:
    apply_default_link_config(cfg)
    return cfg["telegram"][CONFIG_SECTION]["devices"].pop(str(bot_id), None) is not None


def public_status(cfg: Optional[Dict[str, Any]], *, bot_username: str = "", bot_to_bot: Optional[Dict[str, Any]] = None,
                  requests: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """What the admin page shows. Never includes a token."""
    settings = link_config(cfg)
    telegram_cfg = (cfg or {}).get("telegram") if isinstance(cfg, dict) else {}
    devices = [
        {
            "bot_id": bot_id,
            "username": str(entry.get("username") or ""),
            "first_paired_at": int(entry.get("first_paired_at") or 0),
            "last_paired_at": int(entry.get("last_paired_at") or 0),
            "pair_count": int(entry.get("pair_count") or 0),
        }
        for bot_id, entry in sorted(settings["devices"].items(),
                                    key=lambda item: -int(item[1].get("last_paired_at") or 0))
    ]
    return {
        "protocol_version": PROTOCOL_VERSION,
        "bot_configured": bool(str((telegram_cfg or {}).get("bot_token") or "").strip()),
        "bot_username": normalize_bot_username(bot_username or (telegram_cfg or {}).get("bot_username")),
        "enabled": settings["enabled"],
        "allow_new_devices": settings["allow_new_devices"],
        "require_approval": settings["require_approval"],
        "policy": link_policy(cfg),
        "added_usernames": list(settings["added_usernames"]),
        "requests": list(requests or []),
        "devices": devices,
        "bot_to_bot": dict(bot_to_bot or {"state": "unknown"}),
    }


# ── Service ────────────────────────────────────────────────────────────────


ProcessPairing = Callable[[str, str], Awaitable[Optional[str]]]


class TelegramLinkService:
    """Handles framed pairing commands that arrive from other bots.

    The service is transport-agnostic about how replies leave: it calls
    ``bot.send_message`` on the python-telegram-bot ``Bot`` it is given, which
    tests replace with a recorder.
    """

    def __init__(
        self,
        *,
        process_pairing: ProcessPairing,
        get_config: Callable[[], Optional[Dict[str, Any]]],
        remember_device: Callable[[str, str], None],
        bind_device: Optional[Callable[[str, str], None]] = None,
        fragment_consumed: str = "__autopair_fragment_consumed__",
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._process_pairing = process_pairing
        self._get_config = get_config
        self._remember_device = remember_device
        self._bind_device = bind_device
        self._fragment_consumed = fragment_consumed
        self._sleep = sleep
        self._clock = clock
        self._assembler = FrameAssembler(clock=clock)
        self._known_limiter = SlidingWindowLimiter(*KNOWN_DEVICE_LIMIT, clock=clock)
        self._new_limiter = SlidingWindowLimiter(*NEW_DEVICE_LIMIT, clock=clock)
        self._new_pool = SlidingWindowLimiter(*NEW_DEVICE_POOL_LIMIT, clock=clock)
        self._last_error_reply: Dict[str, float] = {}
        self._sender_locks: Dict[str, asyncio.Lock] = {}
        self._requests: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._stranger_limiter = SlidingWindowLimiter(*STRANGER_REPLY_LIMIT, clock=clock)
        self._stranger_pool = SlidingWindowLimiter(*STRANGER_REPLY_POOL_LIMIT, clock=clock)
        self.bot_to_bot: Dict[str, Any] = {"state": "unknown"}

    @staticmethod
    def update_sender(update: Any) -> Optional[Any]:
        message = getattr(update, "message", None)
        if message is None:
            return None
        return getattr(message, "from_user", None) or getattr(update, "effective_user", None)

    @classmethod
    def is_bot_update(cls, update: Any) -> bool:
        sender = cls.update_sender(update)
        return bool(sender is not None and getattr(sender, "is_bot", False))

    def _expire_requests(self) -> None:
        now = self._clock()
        for bot_id in [key for key, entry in self._requests.items() if now - entry["seen"] > REQUEST_TTL_SECONDS]:
            self._requests.pop(bot_id, None)

    def _note_request(self, bot_id: str, username: str) -> None:
        self._expire_requests()
        entry = self._requests.pop(bot_id, None)
        if entry is None:
            while len(self._requests) >= MAX_REQUESTS:
                self._requests.popitem(last=False)
            entry = {"requested_at": int(time.time())}
            LOGGER.info("Telegram Link: @%s is asking to connect. Approve it under Messaging Partners.", username)
        entry["username"] = username
        entry["seen"] = self._clock()
        self._requests[bot_id] = entry  # most recently seen last

    def pending_requests(self) -> List[Dict[str, Any]]:
        """Device bots waiting for the owner's approval, newest first."""
        self._expire_requests()
        return [{"bot_id": bot_id, "username": entry["username"], "requested_at": entry["requested_at"]}
                for bot_id, entry in reversed(self._requests.items())]

    def pending_username(self, bot_id: str) -> str:
        self._expire_requests()
        entry = self._requests.get(str(bot_id))
        return str(entry["username"]) if entry else ""

    def clear_request(self, bot_id: str) -> bool:
        self._last_error_reply.pop(str(bot_id), None)
        return self._requests.pop(str(bot_id), None) is not None

    async def _handle_stranger(self, bot: Any, bot_id: str, username: str, request_id: str, command: str) -> None:
        text = command.replace("\r\n", "\n")
        ping = text.strip() == PING_COMMAND
        if not ping and not text.startswith(PAIRING_PREFIXES):
            return
        self._note_request(bot_id, username)
        if not (self._stranger_limiter.allow(bot_id) and self._stranger_pool.allow("strangers")):
            return
        if ping:
            pong = json.dumps({"v": PROTOCOL_VERSION, "enrolled": False, "approval": "required"}, separators=(",", ":"))
            await self.send(bot, username, request_id, f"{PONG_COMMAND}\n{pong}")
        else:
            await self.send(bot, username, request_id, f"{ERROR_COMMAND}\n{APPROVAL_ERROR}")

    def _trim_senders(self) -> None:
        # Strangers can grow per-sender bookkeeping; keep it bounded.
        if len(self._sender_locks) > MAX_TRACKED_SENDERS:
            for key in [key for key, lock in self._sender_locks.items() if not lock.locked()]:
                self._sender_locks.pop(key, None)
        if len(self._last_error_reply) > MAX_TRACKED_SENDERS:
            self._last_error_reply.clear()

    def _rate_allowed(self, cfg: Optional[Dict[str, Any]], bot_id: str) -> bool:
        if is_known_device(cfg, bot_id):
            return self._known_limiter.allow(bot_id)
        return self._new_limiter.allow(bot_id) and self._new_pool.allow("new-devices")

    async def handle_update(self, update: Any, bot: Any) -> bool:
        """Process one update. Returns True when it came from a bot (and so is consumed here)."""
        if not self.is_bot_update(update):
            return False
        message = getattr(update, "message", None)
        sender = self.update_sender(update)
        bot_id = str(getattr(sender, "id", "") or "")
        username = normalize_bot_username(getattr(sender, "username", ""))
        frame = parse_frame(getattr(message, "text", None))
        cfg = self._get_config()
        # Bots that are not speaking this protocol, or are not allowed, get
        # nothing back: no reply means no bot-to-bot loop and no oracle.
        if frame is None or not bot_id or not username or not sender_allowed(cfg, bot_id, username):
            return True
        if not is_known_device(cfg, bot_id) and added_username_match(cfg, username):
            # Added by @username: the first bot with that name is the one, from now on by id.
            if self._bind_device is not None:
                try:
                    self._bind_device(bot_id, username)
                except Exception as exc:
                    LOGGER.warning("Telegram Link could not save the added device bot: %s", type(exc).__name__)
            cfg = self._get_config()
        self._trim_senders()
        if needs_approval(cfg, bot_id) and not is_known_device(cfg, bot_id):
            # A stranger is only told to wait for approval, so its first frame is
            # enough; it never gets space in the reassembly buffer.
            if frame.index == 1:
                await self._handle_stranger(bot, bot_id, username, frame.request_id, frame.chunk)
            return True
        command = self._assembler.add(bot_id, frame)
        if command is None:
            return True
        lock = self._sender_locks.setdefault(bot_id, asyncio.Lock())
        async with lock:
            await self._handle_command(bot, cfg, bot_id, username, frame.request_id, command)
        return True

    async def _handle_command(self, bot: Any, cfg: Optional[Dict[str, Any]], bot_id: str, username: str,
                              request_id: str, command: str) -> None:
        text = command.replace("\r\n", "\n")
        if text.strip() == PING_COMMAND:
            pong = json.dumps({"v": PROTOCOL_VERSION, "enrolled": is_known_device(cfg, bot_id)},
                              separators=(",", ":"))
            await self.send(bot, username, request_id, f"{PONG_COMMAND}\n{pong}")
            return
        if not text.startswith(PAIRING_PREFIXES):
            await self._send_error(bot, bot_id, username, request_id, "unsupported_command")
            return
        if not self._rate_allowed(cfg, bot_id):
            LOGGER.warning("Telegram Link: too many pairing attempts from a device bot; ignoring for now.")
            await self._send_error(bot, bot_id, username, request_id, "rate_limited")
            return
        try:
            response = await self._process_pairing(text, bot_id)
        except Exception as exc:  # pairing errors must never take the bot down
            LOGGER.warning("Telegram Link pairing failed: %s", type(exc).__name__)
            response = None
        if not response or response == self._fragment_consumed:
            await self._send_error(bot, bot_id, username, request_id, "unreadable_request")
            return
        if response.startswith(SUCCESS_PREFIX):
            try:
                self._remember_device(bot_id, username)
            except Exception as exc:
                LOGGER.warning("Telegram Link could not save the device bot: %s", type(exc).__name__)
        await self.send(bot, username, request_id, response)

    async def _send_error(self, bot: Any, bot_id: str, username: str, request_id: str, code: str) -> None:
        now = self._clock()
        last = self._last_error_reply.get(bot_id)
        if last is not None and now - last < ERROR_REPLY_INTERVAL_SECONDS:
            return
        self._last_error_reply[bot_id] = now
        await self.send(bot, username, request_id, f"{ERROR_COMMAND}\n{code}")

    async def send(self, bot: Any, username: str, request_id: str, text: str) -> bool:
        """Send a framed reply to ``@username``. Waits out Telegram's flood control twice at most."""
        try:
            frames = encode_frames(request_id, text)
        except ValueError:
            frames = encode_frames(request_id, f"{ERROR_COMMAND}\nresponse_too_large")
        for frame in frames:
            for attempt in range(3):
                try:
                    await bot.send_message(chat_id=f"@{username}", text=frame, disable_notification=True)
                    break
                except Exception as exc:
                    retry_after = _retry_after_seconds(exc)
                    if retry_after is None or attempt == 2:
                        LOGGER.warning("Telegram Link reply failed: %s", type(exc).__name__)
                        return False
                    await self._sleep(min(retry_after, 10.0))
        return True


def _retry_after_seconds(exc: BaseException) -> Optional[float]:
    value = getattr(exc, "retry_after", None)
    if value is None:
        return None
    try:
        seconds = value.total_seconds() if hasattr(value, "total_seconds") else float(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, seconds)


async def enable_bot_to_bot(bot: Any) -> Dict[str, Any]:
    """Turn on Bot-to-Bot Communication Mode for this computer's bot (Bot API ``setMySettings``)."""
    try:
        result = await bot.do_api_request("setMySettings", api_kwargs={"can_communicate_with_bots": True})
    except Exception as exc:
        return {"state": "failed", "error": _safe_error(exc)}
    if result is True or result == {"ok": True}:
        return {"state": "enabled"}
    return {"state": "failed", "error": "Telegram did not confirm the setting"}


def _safe_error(exc: BaseException) -> str:
    message = str(getattr(exc, "message", "") or exc or type(exc).__name__)
    # Telegram error text never contains the token, but a proxy or local
    # Bot API server URL could; keep the admin message short and generic.
    message = re.sub(r"bot\d+:[A-Za-z0-9_-]+", "bot<token>", message)
    return message[:200]
