# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Admin routes for the Assistant agent's devices (ESP32 speakers).

Every route needs an admin session. Pairing, removing or controlling a device,
changing settings and sending firmware also need that admin to be on this
computer, like Assistant mode itself.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import json
import logging
from typing import Any, Callable, Dict, Optional, Tuple

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

# The device service is imported when first used: importing the agent package
# loads the agent framework, which server start-up must not depend on.

LOGGER = logging.getLogger(__name__)

LOCAL_ADMIN_ONLY_MESSAGE = (
    "Devices can only be paired or changed by an admin on this computer. "
    "Open the Admin Page on this computer (localhost) to change them."
)
MAX_JSON_BYTES = 64 * 1024


def register_routes(admin_app: FastAPI, server: Any) -> Dict[str, Callable[..., Any]]:
    def _service() -> Any:
        from autoyou_agents.assistant_agent.device_link import service

        return service.get_service(server)

    def _can_change(request: Request) -> bool:
        check = getattr(server, "_request_is_from_this_computer", None)
        return bool(check(request)) if callable(check) else False

    def _require_admin_login(request: Request) -> Optional[JSONResponse]:
        return server._require_api_login(request)

    def _require_local_admin(request: Request) -> Optional[JSONResponse]:
        refused = server._require_api_login(request)
        if refused is not None:
            return refused
        if not _can_change(request):
            return JSONResponse(
                status_code=403,
                content={"success": False, "error": LOCAL_ADMIN_ONLY_MESSAGE, "local_admin_required": True},
            )
        return None

    def _error(status: int, message: str) -> JSONResponse:
        return JSONResponse(status_code=status, content={"success": False, "error": message})

    async def _json_body(request: Request) -> Tuple[Optional[Dict[str, Any]], Optional[JSONResponse]]:
        raw = await request.body()
        if len(raw) > MAX_JSON_BYTES:
            return None, _error(413, "The request is too large.")
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            return None, _error(400, "The request is not valid JSON.")
        if not isinstance(body, dict):
            return None, _error(400, "The request must be a JSON object.")
        return body, None

    def _assistant_enabled() -> bool:
        try:
            from shared.assistant_mode import load_settings

            return bool(load_settings().get("enabled"))
        except Exception:
            return False

    def _payload(request: Request, service: Any) -> Dict[str, Any]:
        return {
            "success": True,
            "editable": _can_change(request),
            "assistant_mode_enabled": _assistant_enabled(),
            **service.status(),
            "devices": service.device_list(),
            "pending": [item.public() for item in service.pairing.pending()],
        }

    @admin_app.get("/api/assistant-devices")
    async def api_assistant_devices(request: Request):
        """Speaker device service status, paired devices, and pending pairing requests."""
        refused = _require_admin_login(request)
        if refused is not None:
            return refused
        service = _service()
        return JSONResponse(_payload(request, service))

    @admin_app.post("/api/assistant-devices/settings")
    async def api_assistant_devices_settings(request: Request):
        """Turn speaker devices on or off and change ports, discovery, or stock firmware support."""
        refused = _require_local_admin(request)
        if refused is not None:
            return refused
        body, error = await _json_body(request)
        if error is not None:
            return error
        from autoyou_agents.assistant_agent.device_link import settings as device_settings

        try:
            device_settings.save_settings(body or {})
        except ValueError as exc:
            return _error(400, str(exc))
        service = _service()
        await service.sync()
        return JSONResponse(_payload(request, service))

    @admin_app.post("/api/assistant-devices/pair")
    async def api_assistant_devices_pair(request: Request):
        """Approve the pending speaker that shows the typed 6-digit code."""
        refused = _require_local_admin(request)
        if refused is not None:
            return refused
        body, error = await _json_body(request)
        if error is not None:
            return error
        body = body or {}
        from autoyou_agents.assistant_agent.device_link.pairing import PairingError

        service = _service()
        if not service.running:
            return _error(409, "Turn on Assistant devices first.")
        try:
            item = service.pairing.approve(body.get("code"), service.ca_fingerprint(), body.get("name"))
        except PairingError as exc:
            return _error(exc.status, exc.message)
        return JSONResponse({**_payload(request, service), "approved": item.public()})

    @admin_app.post("/api/assistant-devices/pending/{pair_id}/reject")
    async def api_assistant_devices_reject(pair_id: str, request: Request):
        """Reject a pending pairing request."""
        refused = _require_local_admin(request)
        if refused is not None:
            return refused
        service = _service()
        if not service.pairing.reject(pair_id):
            return _error(404, "That pairing request is gone.")
        return JSONResponse(_payload(request, service))

    @admin_app.post("/api/assistant-devices/{device_id}")
    async def api_assistant_device_update(device_id: str, request: Request):
        """Rename, enable, or disable a paired speaker."""
        refused = _require_local_admin(request)
        if refused is not None:
            return refused
        body, error = await _json_body(request)
        if error is not None:
            return error
        body = body or {}
        service = _service()
        name = body.get("name") if isinstance(body.get("name"), str) else None
        enabled = body.get("enabled") if isinstance(body.get("enabled"), bool) else None
        try:
            device = service.registry.update(device_id, name=name, enabled=enabled)
        except ValueError as exc:
            return _error(400, str(exc))
        if device is None:
            return _error(404, "No such device.")
        if enabled is False:
            await service.hub.disconnect(device_id)
        elif name is not None:
            from autoyou_agents.assistant_agent.device_link.hub import DeviceOffline

            try:
                await service.hub.command(device_id, "rename", name=device.name)
            except DeviceOffline:
                pass
        return JSONResponse(_payload(request, service))

    @admin_app.delete("/api/assistant-devices/{device_id}")
    async def api_assistant_device_remove(device_id: str, request: Request):
        """Remove a speaker's pairing and disconnect it."""
        refused = _require_local_admin(request)
        if refused is not None:
            return refused
        service = _service()
        if not await service.remove_device(device_id):
            return _error(404, "No such device.")
        return JSONResponse(_payload(request, service))

    @admin_app.get("/api/assistant-devices/{device_id}/tools")
    async def api_assistant_device_tools(device_id: str, request: Request):
        """List the controls a connected speaker offers."""
        refused = _require_local_admin(request)
        if refused is not None:
            return refused
        from autoyou_agents.assistant_agent.device_link.hub import DeviceOffline
        from autoyou_agents.assistant_agent.device_link.mcp import McpError

        try:
            tools = await _service().hub.tools(device_id)
        except (DeviceOffline, McpError) as exc:
            return _error(409, str(exc))
        return JSONResponse({"success": True, "tools": tools})

    @admin_app.post("/api/assistant-devices/{device_id}/control")
    async def api_assistant_device_control(device_id: str, request: Request):
        """Change a setting on a connected speaker or send it a command."""
        refused = _require_local_admin(request)
        if refused is not None:
            return refused
        body, error = await _json_body(request)
        if error is not None:
            return error
        body = body or {}
        from autoyou_agents.assistant_agent.device_link.hub import DeviceOffline
        from autoyou_agents.assistant_agent.device_link.mcp import McpError

        service = _service()
        try:
            if body.get("command"):
                await service.hub.command(device_id, str(body["command"]))
                result = "Sent."
            else:
                arguments = body.get("arguments") if isinstance(body.get("arguments"), dict) else {}
                result = await service.hub.call_tool(device_id, str(body.get("tool") or ""), arguments)
        except (DeviceOffline, McpError) as exc:
            return _error(409, str(exc))
        except ValueError as exc:
            return _error(400, str(exc))
        return JSONResponse({**_payload(request, service), "result": result})

    @admin_app.post("/api/assistant-devices/{device_id}/announce")
    async def api_assistant_device_announce(device_id: str, request: Request):
        """Say a short message aloud on a connected speaker."""
        refused = _require_local_admin(request)
        if refused is not None:
            return refused
        body, error = await _json_body(request)
        if error is not None:
            return error
        from autoyou_agents.assistant_agent.device_link.hub import DeviceOffline

        try:
            await _service().hub.announce(device_id, str((body or {}).get("text") or ""))
        except (DeviceOffline, RuntimeError) as exc:
            return _error(409, str(exc))
        except ValueError as exc:
            return _error(400, str(exc))
        return JSONResponse({"success": True})

    @admin_app.post("/api/assistant-devices/{device_id}/firmware")
    async def api_assistant_device_firmware(device_id: str, request: Request):
        """Send a firmware update; the request body is the application image (xiaozhi.bin)."""
        refused = _require_local_admin(request)
        if refused is not None:
            return refused
        from autoyou_agents.assistant_agent.device_link.firmware import MAX_IMAGE_BYTES

        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > MAX_IMAGE_BYTES:
                return _error(413, "This file is larger than the device's application slot.")
        service = _service()
        try:
            info = service.set_update(device_id, bytes(data))
        except ValueError as exc:
            return _error(400, str(exc))
        from autoyou_agents.assistant_agent.device_link.hub import DeviceOffline

        installing = True
        try:
            await service.hub.command(device_id, "check_update")
        except DeviceOffline:
            installing = False
        return JSONResponse({**_payload(request, service), "update": info, "installing": installing})

    @admin_app.delete("/api/assistant-devices/{device_id}/firmware")
    async def api_assistant_device_firmware_cancel(device_id: str, request: Request):
        """Withdraw a firmware update that has not been installed."""
        refused = _require_local_admin(request)
        if refused is not None:
            return refused
        service = _service()
        service.clear_update(device_id)
        return JSONResponse(_payload(request, service))

    return {
        "api_assistant_devices": api_assistant_devices,
        "api_assistant_devices_pair": api_assistant_devices_pair,
    }
