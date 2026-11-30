# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Pairing by a six-digit code, without an account.

For ``autoyou-esp32`` the code is a short authentication string: both sides
derive it from this computer's certificate authority, the device's identity and
two nonces, with the server committing to its nonce first. A machine on the
network that swaps the certificate gets a different code, so the owner's typed
code matches nothing. See ``PROTOCOL.md``.

Stock XiaoZhi firmware only knows upstream activation: it displays a code this
server picks. That path is unencrypted and off unless the owner allows it.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import hashlib
import hmac
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Deque, Dict, List, Optional

from .registry import KIND_AUTOYOU, KIND_XIAOZHI, clean_label, normalize_client_id, normalize_mac

CODE_DOMAIN = b"autoyou-device-pair-v1\0"
NONCE_BYTES = 16
SECRET_BYTES = 32
PENDING_TTL = 10 * 60.0
MAX_PENDING = 8
MAX_PENDING_PER_ADDRESS = 3
MAX_WRONG_CODES = 8
WRONG_CODE_WINDOW = 10 * 60.0


class PairingError(Exception):
    """A refused pairing step; ``status`` is the HTTP status to answer with."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _lp(value: bytes) -> bytes:
    return len(value).to_bytes(2, "big") + value


def derive_code(
    ca_fingerprint: bytes,
    device_id: str,
    client_id: str,
    secret_hash: bytes,
    device_nonce: bytes,
    server_nonce: bytes,
) -> str:
    transcript = CODE_DOMAIN + b"".join(
        _lp(part)
        for part in (
            ca_fingerprint,
            device_id.encode("utf-8"),
            client_id.encode("utf-8"),
            secret_hash,
            device_nonce,
            server_nonce,
        )
    )
    value = int.from_bytes(hashlib.sha256(transcript).digest()[:8], "big")
    return f"{value % 1_000_000:06d}"


def normalize_code(value: Any) -> str:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    return digits if len(digits) == 6 else ""


@dataclass
class Pending:
    pair_id: str
    kind: str
    mac: str
    client_id: str
    name: str
    board: str
    firmware: str
    address: str
    created_at: float
    expires_at: float
    secret_hash: bytes = b""
    server_nonce: bytes = b""
    device_nonce: bytes = b""
    code: str = ""  # stock firmware only: the code it displays
    challenge: str = ""
    approved: bool = False
    approved_name: str = ""

    @property
    def revealed(self) -> bool:
        return self.kind == KIND_XIAOZHI or bool(self.device_nonce)

    def public(self) -> Dict[str, Any]:
        # Never the code: the owner reads it from the device's screen.
        return {
            "pair_id": self.pair_id,
            "kind": self.kind,
            "mac": self.mac,
            "name": self.name,
            "board": self.board,
            "firmware": self.firmware,
            "address": self.address,
            "expires_at": self.expires_at,
            "ready": self.revealed,
            "approved": self.approved,
        }


class PairingManager:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._pending: Dict[str, Pending] = {}
        self._wrong: Deque[float] = deque()

    def _prune(self, now: float) -> None:
        for key in [key for key, item in self._pending.items() if item.expires_at <= now]:
            self._pending.pop(key, None)
        while self._wrong and self._wrong[0] <= now - WRONG_CODE_WINDOW:
            self._wrong.popleft()

    def _identity(self, mac: Any, client_id: Any) -> tuple:
        mac_text = normalize_mac(mac)
        client_text = normalize_client_id(client_id)
        if not mac_text or not client_text:
            raise PairingError(400, "device_id and client_id are required.")
        return mac_text, client_text

    def _make_room(self, mac: str, address: str) -> None:
        # A device that starts again replaces its own earlier request.
        for key in [key for key, item in self._pending.items() if item.mac == mac]:
            self._pending.pop(key, None)
        if sum(1 for item in self._pending.values() if item.address == address) >= MAX_PENDING_PER_ADDRESS:
            raise PairingError(429, "Too many pairing requests from this address. Wait a few minutes.")
        if len(self._pending) >= MAX_PENDING:
            raise PairingError(429, "Too many pairing requests. Wait a few minutes.")

    # -- autoyou-esp32 --------------------------------------------------------

    def start(
        self,
        *,
        mac: Any,
        client_id: Any,
        secret_hash: bytes,
        name: Any = "",
        board: Any = "",
        firmware: Any = "",
        address: str = "",
    ) -> Pending:
        mac_text, client_text = self._identity(mac, client_id)
        if len(secret_hash) != 32:
            raise PairingError(400, "secret_hash must be 32 bytes.")
        now = self._clock()
        with self._lock:
            self._prune(now)
            self._make_room(mac_text, address)
            item = Pending(
                pair_id=secrets.token_urlsafe(18),
                kind=KIND_AUTOYOU,
                mac=mac_text,
                client_id=client_text,
                name=clean_label(name),
                board=clean_label(board, 64),
                firmware=clean_label(firmware, 32),
                address=address,
                created_at=now,
                expires_at=now + PENDING_TTL,
                secret_hash=bytes(secret_hash),
                server_nonce=secrets.token_bytes(NONCE_BYTES),
            )
            self._pending[item.pair_id] = item
        return item

    @staticmethod
    def commitment(item: Pending) -> bytes:
        return hashlib.sha256(item.server_nonce).digest()

    def reveal(self, pair_id: str, device_nonce: bytes) -> bytes:
        if len(device_nonce) != NONCE_BYTES:
            raise PairingError(400, "device_nonce must be 16 bytes.")
        with self._lock:
            self._prune(self._clock())
            item = self._pending.get(str(pair_id or ""))
            if item is None or item.kind != KIND_AUTOYOU:
                raise PairingError(410, "This pairing request has expired. Start again.")
            if item.device_nonce and item.device_nonce != device_nonce:
                # A second, different nonce would let someone search for a code.
                self._pending.pop(item.pair_id, None)
                raise PairingError(409, "This pairing request was already answered. Start again.")
            item.device_nonce = bytes(device_nonce)
            return item.server_nonce

    def complete(self, pair_id: str, device_secret: bytes) -> Optional[Pending]:
        """The approved request, removed so its token is issued once; None while pending."""
        with self._lock:
            self._prune(self._clock())
            item = self._pending.get(str(pair_id or ""))
            if item is None or item.kind != KIND_AUTOYOU:
                raise PairingError(410, "This pairing request has expired. Start again.")
            if not hmac.compare_digest(hashlib.sha256(device_secret).digest(), item.secret_hash):
                raise PairingError(403, "This device did not start that pairing request.")
            if not item.approved:
                return None
            return self._pending.pop(item.pair_id)

    # -- stock XiaoZhi activation ---------------------------------------------

    def start_stock(
        self, *, mac: Any, client_id: Any, board: Any = "", firmware: Any = "", address: str = ""
    ) -> Pending:
        """The activation for this device: the same code until it expires."""
        mac_text, client_text = self._identity(mac, client_id)
        now = self._clock()
        with self._lock:
            self._prune(now)
            for item in self._pending.values():
                if item.kind == KIND_XIAOZHI and item.mac == mac_text and item.client_id == client_text:
                    return item
            self._make_room(mac_text, address)
            used = {item.code for item in self._pending.values() if item.code}
            code = f"{secrets.randbelow(1_000_000):06d}"
            while code in used:
                code = f"{secrets.randbelow(1_000_000):06d}"
            item = Pending(
                pair_id=secrets.token_urlsafe(18),
                kind=KIND_XIAOZHI,
                mac=mac_text,
                client_id=client_text,
                name="",
                board=clean_label(board, 64),
                firmware=clean_label(firmware, 32),
                address=address,
                created_at=now,
                expires_at=now + PENDING_TTL,
                code=code,
                challenge=secrets.token_urlsafe(24),
            )
            self._pending[item.pair_id] = item
        return item

    def find_stock(self, mac: Any, client_id: Any) -> Optional[Pending]:
        mac_text = normalize_mac(mac)
        with self._lock:
            self._prune(self._clock())
            for item in self._pending.values():
                if item.kind == KIND_XIAOZHI and item.mac == mac_text and item.client_id == str(client_id or ""):
                    return item
        return None

    def take_stock(self, pair_id: str) -> Optional[Pending]:
        with self._lock:
            return self._pending.pop(pair_id, None)

    # -- the owner -------------------------------------------------------------

    def locked_for(self) -> float:
        with self._lock:
            now = self._clock()
            self._prune(now)
            if len(self._wrong) < MAX_WRONG_CODES:
                return 0.0
            return max(0.0, self._wrong[0] + WRONG_CODE_WINDOW - now)

    def approve(self, code: Any, ca_fingerprint: bytes, name: Any = "") -> Pending:
        wanted = normalize_code(code)
        if not wanted:
            raise PairingError(400, "Enter the 6-digit code shown on the device.")
        now = self._clock()
        with self._lock:
            self._prune(now)
            if len(self._wrong) >= MAX_WRONG_CODES:
                raise PairingError(429, "Too many wrong codes. Wait a few minutes and try again.")
            matches: List[Pending] = []
            for item in self._pending.values():
                if item.approved or not item.revealed:
                    continue
                expected = item.code if item.kind == KIND_XIAOZHI else derive_code(
                    ca_fingerprint,
                    item.mac,
                    item.client_id,
                    item.secret_hash,
                    item.device_nonce,
                    item.server_nonce,
                )
                if hmac.compare_digest(expected, wanted):
                    matches.append(item)
            if len(matches) != 1:
                self._wrong.append(now)
                raise PairingError(404, "No waiting device shows that code. Check the screen and try again.")
            item = matches[0]
            item.approved = True
            item.approved_name = clean_label(name)
            # Time for the device to collect its token.
            item.expires_at = max(item.expires_at, now + 120.0)
            return item

    def reject(self, pair_id: str) -> bool:
        with self._lock:
            return self._pending.pop(str(pair_id or ""), None) is not None

    def pending(self) -> List[Pending]:
        with self._lock:
            self._prune(self._clock())
            return sorted(self._pending.values(), key=lambda item: item.created_at)
