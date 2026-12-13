# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Approve-once pairing for devices without a keyboard (TVs first).

Typing the server password and a 30-second authenticator code with a TV remote
is the hard part of Local Pair. Here the TV asks to join instead, and the owner
approves it from somewhere they are already signed in (the admin page). The TV
then holds a secret of its own and reconnects with it through the same CPace
handshake a password uses, so nothing is typed on the TV, ever.

The exchange
------------
1. ``start``: the TV sends an X25519 public key and a *commitment* to a random
   nonce (SHA-256 of it). The server answers with its own X25519 key and nonce.
2. ``reveal``: the TV reveals its nonce. Both sides now derive the same 6-digit
   check number from the transcript (both keys, both nonces), and the TV shows it.
3. The owner compares it with the number on the admin page and chooses Allow.
4. ``poll``: the TV collects its device secret, sealed with a key from the X25519
   exchange (ChaCha20-Poly1305), and stores it. Reconnects run CPace with it.

Why a commitment: a party in the middle that saw both public keys first could
try key after key until the two check numbers matched. The TV commits to its
nonce before it sees the server's, and the server's nonce is fixed before the
TV reveals its own, so neither number can be steered; a party in the middle
matches them with probability 1 in 1,000,000 per attempt, and every attempt
needs the owner to press Allow. This is the structure of Bluetooth LE Secure
Connections numeric comparison.

Every helper here is pure or holds its state in memory; the server wires the
trusted-device list to its encrypted configuration.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from shared.native_libsodium import ensure_libsodium_loadable

ensure_libsodium_loadable()

import pysodium  # noqa: E402  (must follow ensure_libsodium_loadable())

PROTOCOL = "autoyou-device-approval-v1"
REQUEST_TTL_SECONDS = 180
MAX_WAITING_REQUESTS = 4
MAX_TRUSTED_DEVICES = 64
NAME_MAX_LENGTH = 60
PLATFORM_MAX_LENGTH = 24
LAST_SEEN_WRITE_INTERVAL_SECONDS = 600

_KEY_BYTES = 32
_NONCE_BYTES = 32
_AEAD_NONCE_BYTES = 12
_DEVICE_ID_PATTERN = re.compile(r"^dev_[A-Za-z0-9_-]{16,64}$")
_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_SEAL_INFO = b"autoyou device secret seal v1"

NOT_APPROVED_MESSAGE = "This device is no longer approved on this computer. Pair it again."


class DeviceApprovalError(ValueError):
    """A request the caller can be told about (bad input, limits, wrong state)."""


def b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(bytes(data)).rstrip(b"=").decode("ascii")


def b64d(text: Any) -> bytes:
    value = str(text or "").strip()
    try:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except Exception as exc:
        raise DeviceApprovalError("Invalid encoding") from exc


def _length_prefixed(*parts: bytes) -> bytes:
    return b"".join(len(part).to_bytes(4, "big") + part for part in parts)


def nonce_commitment(nonce: bytes) -> bytes:
    """What the device sends before it may see the server's nonce."""
    return hashlib.sha256(b"autoyou-device-commit\x00" + bytes(nonce)).digest()


def approval_transcript(client_key: bytes, server_key: bytes, client_nonce: bytes, server_nonce: bytes) -> bytes:
    return _length_prefixed(PROTOCOL.encode("ascii"), client_key, server_key, client_nonce, server_nonce)


def check_number(transcript: bytes) -> str:
    """The 6-digit number both screens show."""
    digest = hashlib.sha256(b"autoyou-device-check\x00" + transcript).digest()
    return f"{int.from_bytes(digest[:4], 'big') % 1_000_000:06d}"


def seal_key(shared_secret: bytes, transcript: bytes) -> bytes:
    """HKDF-SHA256 (RFC 5869) of the X25519 secret, salted with the transcript."""
    salt = hashlib.sha256(transcript).digest()
    prk = hmac.new(salt, shared_secret, hashlib.sha256).digest()
    return hmac.new(prk, _SEAL_INFO + b"\x01", hashlib.sha256).digest()


def _clean_label(value: Any, limit: int, fallback: str) -> str:
    text = " ".join("".join(ch for ch in str(value or "") if ch.isprintable()).split())
    return text[:limit] or fallback


def is_device_id(value: Any) -> bool:
    return bool(_DEVICE_ID_PATTERN.match(str(value or "")))


def new_device_id() -> str:
    return "dev_" + b64e(os.urandom(18))


def new_device_secret() -> str:
    return b64e(os.urandom(32))


class TrustedDeviceStore:
    """Approved devices, kept in the server's encrypted configuration.

    ``load`` returns the stored list and ``save`` writes a new one; the store
    never keeps its own copy, so a config reload is seen at once.
    """

    def __init__(self, load: Callable[[], Optional[List[Dict[str, Any]]]], save: Callable[[List[Dict[str, Any]]], None]):
        self._load = load
        self._save = save
        self._lock = threading.RLock()
        self._last_seen_pending: Dict[str, float] = {}

    def _entries(self) -> List[Dict[str, Any]]:
        entries = self._load() or []
        return [dict(entry) for entry in entries if isinstance(entry, dict) and is_device_id(entry.get("device_id"))]

    def list_public(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [
                {
                    "device_id": entry["device_id"],
                    "name": str(entry.get("name") or "Device"),
                    "platform": str(entry.get("platform") or ""),
                    "approved_at": entry.get("approved_at"),
                    "last_seen_at": self._last_seen_pending.get(entry["device_id"]) or entry.get("last_seen_at"),
                }
                for entry in self._entries()
            ]

    def secret_for(self, device_id: str) -> Optional[str]:
        if not is_device_id(device_id):
            return None
        with self._lock:
            for entry in self._entries():
                if hmac.compare_digest(str(entry["device_id"]), str(device_id)):
                    secret = str(entry.get("secret") or "")
                    return secret or None
        return None

    def add(self, *, device_id: str, secret: str, name: str, platform: str) -> Dict[str, Any]:
        with self._lock:
            entries = self._entries()
            if len(entries) >= MAX_TRUSTED_DEVICES:
                raise DeviceApprovalError("Too many approved devices. Remove one you no longer use first.")
            entry = {
                "device_id": device_id,
                "secret": secret,
                "name": name,
                "platform": platform,
                "approved_at": int(time.time()),
                "last_seen_at": None,
            }
            entries.append(entry)
            self._save(entries)
            return {key: value for key, value in entry.items() if key != "secret"}

    def remove(self, device_id: str) -> bool:
        with self._lock:
            entries = self._entries()
            kept = [entry for entry in entries if entry["device_id"] != device_id]
            if len(kept) == len(entries):
                return False
            self._last_seen_pending.pop(device_id, None)
            self._save(kept)
            return True

    def touch(self, device_id: str, *, now: Optional[float] = None) -> None:
        """Record a connection; written to disk at most every ten minutes."""
        moment = float(now if now is not None else time.time())
        with self._lock:
            self._last_seen_pending[device_id] = int(moment)
            entries = self._entries()
            for entry in entries:
                if entry["device_id"] == device_id:
                    previous = float(entry.get("last_seen_at") or 0)
                    if moment - previous >= LAST_SEEN_WRITE_INTERVAL_SECONDS:
                        entry["last_seen_at"] = int(moment)
                        self._save(entries)
                    return


@dataclass
class _Request:
    request_id: str
    name: str
    platform: str
    address: str
    client_key: bytes
    commitment: bytes
    server_public: bytes
    server_private: Optional[bytes]
    server_nonce: bytes
    created_at: float
    expires_at: float
    status: str = "started"  # started -> waiting -> approved/denied
    check: Optional[str] = None
    key: Optional[bytes] = None
    sealed: Optional[Dict[str, str]] = None
    device_id: Optional[str] = None
    extra: Dict[str, Any] = field(default_factory=dict)


class DeviceApprovalBroker:
    """Pending join requests, held in memory for a few minutes each."""

    def __init__(self, store: TrustedDeviceStore, *, clock: Callable[[], float] = time.time):
        self.store = store
        self._clock = clock
        self._lock = threading.RLock()
        self._requests: Dict[str, _Request] = {}

    def _prune(self, now: float) -> None:
        for request_id, request in list(self._requests.items()):
            if request.expires_at > now:
                continue
            if request.status == "approved" and request.device_id:
                # Approved but never collected: the device never got its secret.
                self.store.remove(request.device_id)
            del self._requests[request_id]

    def start(self, *, name: Any, platform: Any, public_key: Any, commitment: Any, address: str = "") -> Dict[str, Any]:
        client_key = b64d(public_key)
        commit = b64d(commitment)
        if len(client_key) != _KEY_BYTES or not any(client_key):
            raise DeviceApprovalError("Invalid device key")
        if len(commit) != 32:
            raise DeviceApprovalError("Invalid commitment")
        now = self._clock()
        with self._lock:
            self._prune(now)
            # One open request per device address: asking again replaces it.
            for request_id, request in list(self._requests.items()):
                if address and request.address == address and request.status in {"started", "waiting"}:
                    del self._requests[request_id]
            open_requests = [r for r in self._requests.values() if r.status in {"started", "waiting"}]
            if len(open_requests) >= MAX_WAITING_REQUESTS:
                raise DeviceApprovalError("Too many devices are waiting for approval. Try again in a few minutes.")
            server_public, server_private = pysodium.crypto_box_keypair()
            request = _Request(
                request_id=b64e(os.urandom(18)),
                name=_clean_label(name, NAME_MAX_LENGTH, "TV"),
                platform=_clean_label(platform, PLATFORM_MAX_LENGTH, "tv").lower(),
                address=str(address or ""),
                client_key=client_key,
                commitment=commit,
                server_public=server_public,
                server_private=server_private,
                server_nonce=os.urandom(_NONCE_BYTES),
                created_at=now,
                expires_at=now + REQUEST_TTL_SECONDS,
            )
            self._requests[request.request_id] = request
            return {
                "request_id": request.request_id,
                "server_public_key": b64e(server_public),
                "server_nonce": b64e(request.server_nonce),
                "expires_in": REQUEST_TTL_SECONDS,
            }

    def _get(self, request_id: Any) -> _Request:
        key = str(request_id or "")
        if not _REQUEST_ID_PATTERN.match(key):
            raise DeviceApprovalError("Unknown request")
        request = self._requests.get(key)
        if request is None:
            raise DeviceApprovalError("This request has expired. Start again on the device.")
        return request

    def reveal(self, *, request_id: Any, nonce: Any) -> Dict[str, Any]:
        client_nonce = b64d(nonce)
        now = self._clock()
        with self._lock:
            self._prune(now)
            request = self._get(request_id)
            if request.status != "started" or request.server_private is None:
                raise DeviceApprovalError("This request was already answered")
            if len(client_nonce) != _NONCE_BYTES or not hmac.compare_digest(nonce_commitment(client_nonce), request.commitment):
                # A wrong reveal ends the request: the commitment is single-use.
                del self._requests[request.request_id]
                raise DeviceApprovalError("The device's answer did not match. Start again on the device.")
            try:
                shared = pysodium.crypto_scalarmult_curve25519(request.server_private, request.client_key)
            except Exception as exc:
                del self._requests[request.request_id]
                raise DeviceApprovalError("Invalid device key") from exc
            transcript = approval_transcript(request.client_key, request.server_public, client_nonce, request.server_nonce)
            request.check = check_number(transcript)
            request.key = seal_key(shared, transcript)
            request.server_private = None
            request.status = "waiting"
            return {"check_code": request.check, "expires_in": max(0, int(request.expires_at - now))}

    def waiting(self) -> List[Dict[str, Any]]:
        now = self._clock()
        with self._lock:
            self._prune(now)
            return [
                {
                    "request_id": request.request_id,
                    "name": request.name,
                    "platform": request.platform,
                    "address": request.address,
                    "check_code": request.check,
                    "expires_in": max(0, int(request.expires_at - now)),
                }
                for request in sorted(self._requests.values(), key=lambda r: r.created_at)
                if request.status == "waiting"
            ]

    def approve(self, request_id: Any, *, server_name: str = "") -> Dict[str, Any]:
        now = self._clock()
        with self._lock:
            self._prune(now)
            request = self._get(request_id)
            if request.status != "waiting" or request.key is None:
                raise DeviceApprovalError("This request is not waiting for approval")
            device_id = new_device_id()
            secret = new_device_secret()
            device = self.store.add(device_id=device_id, secret=secret, name=request.name, platform=request.platform)
            plaintext = json.dumps(
                {"device_id": device_id, "secret": secret, "server_name": str(server_name or "")},
                separators=(",", ":"),
            ).encode("utf-8")
            aead_nonce = os.urandom(_AEAD_NONCE_BYTES)
            sealed = pysodium.crypto_aead_chacha20poly1305_ietf_encrypt(
                plaintext, request.request_id.encode("ascii"), aead_nonce, request.key
            )
            request.sealed = {"nonce": b64e(aead_nonce), "box": b64e(sealed)}
            request.device_id = device_id
            request.key = None
            request.status = "approved"
            # Give the device a full window to collect it from here.
            request.expires_at = now + REQUEST_TTL_SECONDS
            return device

    def deny(self, request_id: Any) -> None:
        with self._lock:
            request = self._get(request_id)
            if request.status not in {"started", "waiting"}:
                raise DeviceApprovalError("This request is not waiting for approval")
            request.status = "denied"
            request.key = None
            request.server_private = None

    def poll(self, request_id: Any) -> Dict[str, Any]:
        now = self._clock()
        with self._lock:
            self._prune(now)
            try:
                request = self._get(request_id)
            except DeviceApprovalError:
                return {"status": "expired"}
            if request.status == "approved" and request.sealed:
                sealed = request.sealed
                # Delivered once; the request is finished.
                del self._requests[request.request_id]
                return {"status": "approved", "sealed": sealed}
            if request.status == "denied":
                del self._requests[request.request_id]
                return {"status": "denied"}
            return {"status": "waiting", "expires_in": max(0, int(request.expires_at - now))}
