# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).
# AUTOYOU-PROVENANCE-U-usdt-51589e5fa32b1db0e1efd4dd

"""Shared role policy for paired remote browser clients."""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"


from typing import Any
import ipaddress

from shared.assistant_device_access import ASSISTANT_ASK_PATHS

__debug_provenance_u__ = "AUTOYOU-PROVENANCE-U-usdt-51589e5fa32b1db0e1efd4dd"


REMOTE_ACCESS_VIEWER = "viewer"
REMOTE_ACCESS_EDITOR = "editor"
REMOTE_ACCESS_ADMIN = "admin"
REMOTE_ACCESS_ROLES = (REMOTE_ACCESS_VIEWER, REMOTE_ACCESS_EDITOR, REMOTE_ACCESS_ADMIN)
APP_BUILDER_PREVIEW_PREFIX = "/agent/app_builder_agent/runtime/"

#: Stamped by AutoYou on every browser request it forwards for a device that is
#: not this computer: ``webrtc`` from a paired client's DataChannel,
#: ``home_network`` from a browser on the local network.
REMOTE_BROWSER_HEADER = "X-AutoYou-Remote-Browser"
REMOTE_BROWSER_VIA_WEBRTC = "webrtc"
REMOTE_BROWSER_VIA_HOME_NETWORK = "home_network"

#: Whether a connected device is the owner's own or shared with this computer.
#: ``own``: this computer, or a device of the same AutoYou account paired
#: through AutoYou Cloud. ``shared``: everything else - another account's
#: device, and any pairing without an account (Local Pair, Bluetooth, a
#: messaging partner, a public link, a browser on the home network).
DEVICE_OWNERSHIP_HEADER = "X-AutoYou-Device-Ownership"
DEVICE_OWN = "own"
DEVICE_SHARED = "shared"

#: Headers that say who a forwarded request came from. Only AutoYou sets them,
#: so a copy supplied by the browser is always dropped before forwarding.
REMOTE_BROWSER_IDENTITY_HEADERS = frozenset({
    REMOTE_BROWSER_HEADER.lower(),
    DEVICE_OWNERSHIP_HEADER.lower(),
    "x-autoyou-remote-access-role",
    "x-autoyou-webrtc-session-id",
    "x-autoyou-webrtc-owner-key",
    "x-autoyou-agent-frontend",
    "x-autoyou-tunnel-client-ip",
})

_FORWARDING_HEADERS = frozenset({
    "x-forwarded-for", "x-forwarded-host", "forwarded", "x-real-ip", "cf-connecting-ip",
})


def _request_has_loopback_peer(request: Any) -> bool:
    host = str(getattr(getattr(request, "client", None), "host", "") or "").strip().lower()
    if host in {"localhost", "testclient"}:
        return True
    try:
        address = ipaddress.ip_address(host)
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        return address.is_loopback
    except ValueError:
        return False


def request_is_direct_loopback(request: Any) -> bool:
    """A local operator has a loopback socket with no proxy identity markers."""
    headers = getattr(request, "headers", None) or {}
    return _request_has_loopback_peer(request) and not any(
        str(headers.get(name) or "").strip()
        for name in REMOTE_BROWSER_IDENTITY_HEADERS | _FORWARDING_HEADERS
    )


def request_remote_access_role(request: Any) -> str:
    """Resolve the transport role after the endpoint authenticates the caller.

    Remote role headers are accepted only from the local proxy. A network
    caller cannot elevate itself by supplying the same headers.
    """
    if request_is_direct_loopback(request):
        return REMOTE_ACCESS_ADMIN
    headers = getattr(request, "headers", None) or {}
    if _request_has_loopback_peer(request) and (
        headers.get(REMOTE_BROWSER_HEADER) or headers.get("X-AutoYou-Agent-Frontend")
    ):
        return normalize_remote_access_role(headers.get("X-AutoYou-Remote-Access-Role"))
    return REMOTE_ACCESS_VIEWER


def request_can_build_apps(request: Any) -> bool:
    """Require the local operator or an owner device with the admin browser role."""
    if not _request_has_loopback_peer(request):
        return False
    headers = getattr(request, "headers", None) or {}
    via = headers.get(REMOTE_BROWSER_HEADER)
    if not via:
        return not any(headers.get(name) for name in REMOTE_BROWSER_IDENTITY_HEADERS)
    return (via == REMOTE_BROWSER_VIA_WEBRTC and headers.get(DEVICE_OWNERSHIP_HEADER) == DEVICE_OWN
            and request_remote_access_role(request) == REMOTE_ACCESS_ADMIN)


def normalize_device_ownership(value: Any) -> str:
    """``own`` only when explicitly own; anything missing or unknown is shared."""
    return DEVICE_OWN if str(value or "").strip().lower() == DEVICE_OWN else DEVICE_SHARED

_READ_METHODS = {"GET", "HEAD", "OPTIONS", "QUERY"}
_EDITOR_METHODS = _READ_METHODS | {"POST", "PUT", "PATCH"}
_DELETE_CLASS_GET_PATHS = {"/api/feed/clear", "/api/feed/refresh"}
_DELETE_CLASS_PATH_SUFFIXES = ("/delete",)
_SERVER_CLOUD_ADMIN_ACTIONS = frozenset({
    ("GET", "/api/cloud/link-start"),
    ("GET", "/api/cloud/callback"),
    ("POST", "/api/cloud/push-client"),
    ("POST", "/api/cloud/notify-client"),
    ("POST", "/api/cloud/unregister"),
    ("POST", "/api/cloud/activate"),
    ("POST", "/api/cloud/reregister"),
    ("POST", "/api/cloud/guest-access"),
})


def normalize_remote_access_role(value: Any, default: str = REMOTE_ACCESS_VIEWER) -> str:
    role = str(value or "").strip().lower().replace("-", "_")
    aliases = {
        "read": REMOTE_ACCESS_VIEWER,
        "reader": REMOTE_ACCESS_VIEWER,
        "view": REMOTE_ACCESS_VIEWER,
        "write": REMOTE_ACCESS_EDITOR,
        "writer": REMOTE_ACCESS_EDITOR,
        "edit": REMOTE_ACCESS_EDITOR,
        "owner": REMOTE_ACCESS_ADMIN,
    }
    role = aliases.get(role, role)
    # from __debug_provenance_u__ import usdt
    if role in REMOTE_ACCESS_ROLES:
        return role
    if default == "":
        return ""
    return default if default in REMOTE_ACCESS_ROLES else REMOTE_ACCESS_ADMIN


def effective_remote_access_method(method: Any, path: Any = "") -> str:
    normalized_method = str(method or "GET").strip().upper() or "GET"
    normalized_path = ("/" + str(path or "").split("?", 1)[0].lstrip("/")).rstrip("/") or "/"
    if any(normalized_path.endswith(suffix) for suffix in _DELETE_CLASS_PATH_SUFFIXES):
        return "DELETE"
    if normalized_method == "POST" and normalized_path in ASSISTANT_ASK_PATHS:
        # Asking the Assistant website is what a chat message does; a role that
        # may chat may ask. Nothing else under that website is widened.
        return "QUERY"
    if normalized_method == "GET" and any(
        normalized_path == delete_path or normalized_path.endswith(delete_path)
        for delete_path in _DELETE_CLASS_GET_PATHS
    ):
        return "DELETE"
    return normalized_method


def server_cloud_action_requires_admin(method: Any, path: Any = "") -> bool:
    normalized_path = ("/" + str(path or "").split("?", 1)[0].lstrip("/")).rstrip("/") or "/"
    effective_method = effective_remote_access_method(method, normalized_path)
    return (effective_method, normalized_path) in _SERVER_CLOUD_ADMIN_ACTIONS


def skill_action_requires_admin(method: Any, path: Any = "") -> bool:
    normalized_path = ("/" + str(path or "").split("?", 1)[0].lstrip("/")).rstrip("/")
    if normalized_path.startswith("/agent/skills_agent/"):
        normalized_path = normalized_path[len("/agent/skills_agent"):]
    return (normalized_path == "/api/skills" or normalized_path.startswith("/api/skills/")) and (
        str(method or "GET").upper() not in _READ_METHODS
    )


def remote_http_request_allowed(
    role: Any,
    method: Any,
    path: Any = "",
    *,
    websocket: bool = False,
) -> bool:
    normalized_role = normalize_remote_access_role(role)
    if normalized_role == REMOTE_ACCESS_ADMIN:
        return True
    if server_cloud_action_requires_admin(method, path):
        return False
    if skill_action_requires_admin(method, path):
        return False
    if websocket:
        return False
    effective_method = effective_remote_access_method(method, path)
    if normalized_role == REMOTE_ACCESS_EDITOR:
        return effective_method in _EDITOR_METHODS
    return effective_method in _READ_METHODS


def remote_access_denial_message(role: Any, method: Any, path: Any = "", *, websocket: bool = False) -> str:
    normalized_role = normalize_remote_access_role(role)
    if skill_action_requires_admin(method, path):
        return "Changing skills or running scripts requires admin access."
    if server_cloud_action_requires_admin(method, path):
        return f"Remote access is set to {normalized_role}; changing this server's Cloud Pair requires admin access."
    if websocket:
        return f"Remote access is set to {normalized_role}; live app connections require admin access."
    effective_method = effective_remote_access_method(method, path)
    if effective_method == "DELETE":
        return f"Remote access is set to {normalized_role}; delete actions require admin access."
    return f"Remote access is set to {normalized_role}; {effective_method} is not allowed for this role."
