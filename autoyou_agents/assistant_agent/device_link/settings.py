# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Settings and storage location of the device service."""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import logging
import os
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from shared.secure_storage import SecureStorageError, load_secure_json, save_secure_json

LOGGER = logging.getLogger(__name__)

DIR_ENV = "AUTOYOU_ASSISTANT_DEVICES_DIR"
BIND_ENV = "AUTOYOU_ASSISTANT_DEVICES_BIND"
SETTINGS_FILENAME = "settings.json"
DEFAULT_HTTPS_PORT = 8470
DEFAULT_HTTP_PORT = 8471

DEFAULT_SETTINGS: Dict[str, Any] = {
    "enabled": False,
    "https_port": DEFAULT_HTTPS_PORT,
    "http_port": DEFAULT_HTTP_PORT,
    # Stock XiaoZhi firmware cannot pin this computer's certificate, so it
    # talks without encryption. Off unless the owner chooses it.
    "allow_stock_xiaozhi": False,
    "advertise": True,
}


def _repo_anchor() -> Path:
    return Path(__file__).resolve().parents[3] / "server.py"


def device_dir() -> Path:
    """Where paired devices and settings live; follows AUTOYOU_TEST_ROOT."""
    override = str(os.environ.get(DIR_ENV) or "").strip()
    if override:
        root = Path(override).expanduser()
    else:
        from shared.platform_runtime import get_mutable_data_dir

        root = get_mutable_data_dir("AutoYou", anchor=_repo_anchor()) / "assistant_devices"
    root.mkdir(parents=True, exist_ok=True)
    return root


def read_json(name: str, default: Any) -> Any:
    path = device_dir() / name
    if not path.exists():
        return default
    try:
        return load_secure_json(path, default=default)
    except SecureStorageError:
        raise
    except Exception as exc:  # noqa: BLE001 - a damaged file never stops the server
        LOGGER.warning("Assistant devices could not read %s: %s", name, type(exc).__name__)
        return default


def write_json(name: str, payload: Any) -> None:
    save_secure_json(device_dir() / name, payload)


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _port(value: Any, fallback: int) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError):
        return fallback
    return port if 1024 <= port <= 65535 else fallback


def normalize_settings(raw: Optional[Mapping[str, Any]], *, previous: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    result = dict(DEFAULT_SETTINGS)
    for source in (previous, raw):
        if not isinstance(source, Mapping):
            continue
        for key in ("enabled", "allow_stock_xiaozhi", "advertise"):
            if key in source:
                result[key] = _as_bool(source[key])
        for key in ("https_port", "http_port"):
            if key in source:
                result[key] = _port(source[key], result[key])
    if result["https_port"] == result["http_port"]:
        raise ValueError("The secure port and the pairing port must be different.")
    return result


def load_settings() -> Dict[str, Any]:
    try:
        return normalize_settings(read_json(SETTINGS_FILENAME, {}))
    except ValueError:
        return dict(DEFAULT_SETTINGS)


def save_settings(changes: Mapping[str, Any]) -> Dict[str, Any]:
    updated = normalize_settings(changes, previous=load_settings())
    write_json(SETTINGS_FILENAME, updated)
    return updated


def bind_host() -> str:
    """Every home-network address; tests and diagnostics narrow it to loopback."""
    return str(os.environ.get(BIND_ENV) or "").strip() or "0.0.0.0"
