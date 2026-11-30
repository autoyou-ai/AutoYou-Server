# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Paired devices. Tokens are kept as SHA-256 digests only."""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import hashlib
import hmac
import re
import secrets
import threading
import time
from dataclasses import asdict, dataclass, fields
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from . import settings as device_settings

DEVICES_FILENAME = "devices.json"
MAX_DEVICES = 32
MAX_NAME_CHARS = 40
# last_seen is written at most this often per device.
SEEN_SAVE_INTERVAL = 60.0

KIND_AUTOYOU = "autoyou"
KIND_XIAOZHI = "xiaozhi"
DEVICE_CAPABILITIES = ("controls", "announce", "restart", "firmware_update")

_MAC_RE = re.compile(r"^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}$")
_CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")


def normalize_mac(value: Any) -> str:
    text = str(value or "").strip().lower().replace("-", ":")
    return text if _MAC_RE.fullmatch(text) else ""


def normalize_client_id(value: Any) -> str:
    text = str(value or "").strip()
    return text if _CLIENT_ID_RE.fullmatch(text) else ""


def clean_label(value: Any, limit: int = MAX_NAME_CHARS) -> str:
    text = "".join(ch if ch.isprintable() else " " for ch in str(value or ""))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def token_digest(token: str) -> str:
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def normalize_capabilities(value: Any) -> Optional[Dict[str, bool]]:
    if not isinstance(value, dict):
        return None
    return {key: value.get(key) is True for key in DEVICE_CAPABILITIES}


@dataclass
class Device:
    device_id: str
    mac: str
    client_id: str
    name: str
    board: str
    firmware: str
    kind: str
    token_sha256: str
    created_at: float
    last_seen: float = 0.0
    enabled: bool = True
    capabilities: Optional[Dict[str, bool]] = None

    def public(self) -> Dict[str, Any]:
        data = asdict(self)
        data.pop("token_sha256", None)
        data.pop("client_id", None)
        return data


class DeviceLimitError(ValueError):
    pass


class DeviceRegistry:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.RLock()
        self._devices: Dict[str, Device] = {}
        self._updates: Dict[str, Dict[str, Any]] = {}
        self._seen_saved: Dict[str, float] = {}
        self._load()

    def _load(self) -> None:
        stored = device_settings.read_json(DEVICES_FILENAME, {})
        if not isinstance(stored, Mapping):
            return
        names = {item.name for item in fields(Device)}
        for raw in stored.get("devices") or []:
            if not isinstance(raw, Mapping):
                continue
            try:
                device = Device(**{key: raw[key] for key in names if key in raw})
            except TypeError:
                continue
            device.capabilities = normalize_capabilities(device.capabilities)
            if device.device_id and device.token_sha256:
                self._devices[device.device_id] = device
        updates = stored.get("updates")
        if isinstance(updates, Mapping):
            self._updates = {str(k): dict(v) for k, v in updates.items() if isinstance(v, Mapping)}

    def _save(self) -> None:
        device_settings.write_json(
            DEVICES_FILENAME,
            {
                "version": 1,
                "devices": [asdict(item) for item in self._devices.values()],
                "updates": self._updates,
            },
        )

    def list(self) -> List[Device]:
        with self._lock:
            return sorted(self._devices.values(), key=lambda item: item.created_at)

    def get(self, device_id: str) -> Optional[Device]:
        with self._lock:
            return self._devices.get(str(device_id or ""))

    def add(self, *, mac: str, client_id: str, name: str, board: str, firmware: str, kind: str) -> Tuple[Device, str]:
        """Pair a device and return it with its new token (shown only once).

        Pairing the same hardware again replaces its earlier entry, so the old
        token stops working.
        """
        mac = normalize_mac(mac)
        client_id = normalize_client_id(client_id)
        if not mac or not client_id:
            raise ValueError("A device needs its address and client id.")
        token = secrets.token_urlsafe(32)
        with self._lock:
            replaced = [item for item in self._devices.values() if item.mac == mac]
            if len(self._devices) - len(replaced) >= MAX_DEVICES:
                raise DeviceLimitError(f"At most {MAX_DEVICES} devices can be paired. Remove one first.")
            previous_name = replaced[0].name if replaced else ""
            for item in replaced:
                self._devices.pop(item.device_id, None)
                self._updates.pop(item.device_id, None)
            device = Device(
                device_id="dev_" + secrets.token_hex(6),
                mac=mac,
                client_id=client_id,
                name=clean_label(name) or previous_name or self._default_name(mac),
                board=clean_label(board, 64),
                firmware=clean_label(firmware, 32),
                kind=KIND_XIAOZHI if kind == KIND_XIAOZHI else KIND_AUTOYOU,
                token_sha256=token_digest(token),
                created_at=self._clock(),
            )
            self._devices[device.device_id] = device
            self._save()
        return device, token

    @staticmethod
    def _default_name(mac: str) -> str:
        return "Speaker " + mac.replace(":", "")[-4:].upper()

    def authenticate(self, token: str, *, mac: str = "", client_id: str = "") -> Optional[Device]:
        """The enabled device holding ``token``; its hardware ids must match when sent."""
        if not token:
            return None
        digest = token_digest(token)
        with self._lock:
            found = None
            for item in self._devices.values():
                if hmac.compare_digest(item.token_sha256, digest):
                    found = item
                    break
        if found is None or not found.enabled:
            return None
        if mac and normalize_mac(mac) != found.mac:
            return None
        if client_id and client_id != found.client_id:
            return None
        return found

    def find_hardware(self, mac: str, client_id: str) -> Optional[Device]:
        mac = normalize_mac(mac)
        with self._lock:
            for item in self._devices.values():
                if item.mac == mac and item.client_id == client_id:
                    return item
        return None

    def seen(self, device_id: str, *, firmware: str = "", board: str = "") -> None:
        now = self._clock()
        with self._lock:
            device = self._devices.get(device_id)
            if device is None:
                return
            changed = False
            if firmware and clean_label(firmware, 32) != device.firmware:
                device.firmware = clean_label(firmware, 32)
                changed = True
            if board and clean_label(board, 64) != device.board:
                device.board = clean_label(board, 64)
                changed = True
            device.last_seen = now
            if changed or now - self._seen_saved.get(device_id, 0.0) >= SEEN_SAVE_INTERVAL:
                self._seen_saved[device_id] = now
                self._save()

    def update(self, device_id: str, *, name: Optional[str] = None, enabled: Optional[bool] = None) -> Optional[Device]:
        with self._lock:
            device = self._devices.get(device_id)
            if device is None:
                return None
            if name is not None:
                cleaned = clean_label(name)
                if not cleaned:
                    raise ValueError("A device name cannot be empty.")
                device.name = cleaned
            if enabled is not None:
                device.enabled = bool(enabled)
            self._save()
            return device

    def remove(self, device_id: str) -> bool:
        with self._lock:
            if self._devices.pop(device_id, None) is None:
                return False
            self._updates.pop(device_id, None)
            self._save()
            return True

    def set_capabilities(self, device_id: str, capabilities: Optional[Dict[str, bool]]) -> None:
        with self._lock:
            device = self._devices.get(device_id)
            normalized = normalize_capabilities(capabilities)
            if device is not None and device.capabilities != normalized:
                device.capabilities = normalized
                self._save()

    # -- firmware updates chosen by the owner ---------------------------------

    def pending_update(self, device_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            item = self._updates.get(device_id)
            return dict(item) if item else None

    def set_update(self, device_id: str, update: Optional[Mapping[str, Any]]) -> None:
        with self._lock:
            if update is None:
                self._updates.pop(device_id, None)
            elif device_id in self._devices:
                self._updates[device_id] = dict(update)
            self._save()
