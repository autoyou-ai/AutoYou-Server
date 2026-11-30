# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""The device service's two listeners (see ``PROTOCOL.md``).

The secure listener serves paired devices over TLS. The pairing listener is
plain HTTP: it hands out the certificate authority and the first two pairing
steps (protected by the code itself), serves stock XiaoZhi firmware only when
the owner allows it, and lets the AI worker on this computer control devices
with the internal API token.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import asyncio
import hmac
import ipaddress
import json
import logging
import time
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import FileResponse, JSONResponse, Response

from .mcp import McpError
from .hub import ControlLink, DeviceOffline
from .pairing import PairingError
from .registry import KIND_AUTOYOU, KIND_XIAOZHI, Device, DeviceLimitError, normalize_mac
from .session import VoiceSession

LOGGER = logging.getLogger(__name__)

MAX_BODY_BYTES = 40 * 1024
PREFIX = "/autoyou/device/v1"


def client_allowed(host: str, *, allow_vpn: bool = False) -> bool:
    """Home-network and local callers only."""
    text = str(host or "").strip().strip("[]").split("%", 1)[0]
    if text in {"testclient", "localhost"}:
        return True
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    address = getattr(address, "ipv4_mapped", None) or address
    if address.is_loopback or address.is_link_local:
        return True
    if allow_vpn and address.version == 4 and address in ipaddress.ip_network("100.64.0.0/10"):
        return True
    return address.is_private and not address.is_unspecified


def _is_loopback(host: str) -> bool:
    text = str(host or "").strip().strip("[]").split("%", 1)[0]
    if text in {"testclient", "localhost"}:
        return True
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    return (getattr(address, "ipv4_mapped", None) or address).is_loopback


def bearer(headers: Any) -> str:
    value = str(headers.get("authorization") or "")
    scheme, _, token = value.partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def public_host(scope: Dict[str, Any], headers: Any) -> str:
    """The address the device used to reach this computer, for the URLs we send back."""
    raw = str(headers.get("host") or "").strip()
    if raw.startswith("["):
        name = raw[1:].split("]", 1)[0]
    else:
        name = raw.rsplit(":", 1)[0] if raw.count(":") == 1 else raw
    lowered = name.lower()
    if lowered and all(ch.isalnum() or ch in ".-:" for ch in lowered):
        if lowered.endswith(".local") or lowered == "localhost" or client_allowed(lowered):
            return f"[{name}]" if ":" in name else name
    server = scope.get("server") or ("127.0.0.1", 0)
    address = str(server[0])
    return f"[{address}]" if ":" in address else address


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"success": False, "message": message})


async def _json_body(request: Request) -> Tuple[Dict[str, Any], Optional[JSONResponse]]:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        return {}, _error(413, "The request is too large.")
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_BODY_BYTES:
            return {}, _error(413, "The request is too large.")
    if not raw.strip():
        return {}, None
    try:
        body = json.loads(bytes(raw))
    except ValueError:
        return {}, _error(400, "The request is not valid JSON.")
    if not isinstance(body, dict):
        return {}, _error(400, "The request must be a JSON object.")
    return body, None


def _hex(value: Any, size: int) -> bytes:
    text = str(value or "")
    if len(text) != size * 2:
        return b""
    try:
        return bytes.fromhex(text)
    except ValueError:
        return b""


def _device_report(body: Dict[str, Any]) -> Dict[str, str]:
    application = body.get("application") if isinstance(body.get("application"), dict) else {}
    board = body.get("board") if isinstance(body.get("board"), dict) else {}
    return {
        "firmware": str(application.get("version") or ""),
        "elf_sha256": str(application.get("elf_sha256") or "").lower(),
        "board": str(board.get("name") or board.get("type") or ""),
        "chip": str(body.get("chip_model_name") or ""),
    }


def server_time() -> Dict[str, int]:
    offset = datetime.now().astimezone().utcoffset()
    minutes = int(offset.total_seconds() // 60) if offset else 0
    return {"timestamp": int(time.time() * 1000), "timezone_offset": minutes}


def _guard(app: FastAPI, service: Any) -> None:
    @app.middleware("http")
    async def _home_network_only(request: Request, call_next):
        host = request.client.host if request.client else ""
        if not client_allowed(host, allow_vpn=service.allow_vpn()):
            return _error(403, "Devices connect from the home network only.")
        response = await call_next(request)
        response.headers.setdefault("Cache-Control", "no-store")
        return response


def _info(service: Any) -> Dict[str, Any]:
    settings = service.settings
    return {
        "service": "autoyou-device",
        "version": 1,
        "server_name": service.backend.server_name(),
        "server_id": service.server_id(),
        "https_port": settings["https_port"],
        "http_port": settings["http_port"],
        "xiaozhi_compat": settings["allow_stock_xiaozhi"],
    }


async def _voice(websocket: WebSocket, service: Any, *, stock_only: bool) -> None:
    host = websocket.client.host if websocket.client else ""
    if not client_allowed(host, allow_vpn=service.allow_vpn()):
        await websocket.close(1008)
        return
    mac = websocket.headers.get("device-id", "")
    device = service.registry.authenticate(
        bearer(websocket.headers), mac=mac, client_id=websocket.headers.get("client-id", "")
    )
    if device is None or (stock_only and device.kind != KIND_XIAOZHI):
        if stock_only:
            # Stock firmware keeps no token it can refresh on its own: offer
            # activation again at its next start.
            service.stale_stock.add(normalize_mac(mac))
        await websocket.close(1008)
        return
    try:
        version = int(websocket.headers.get("protocol-version") or 1)
    except ValueError:
        version = 1
    await websocket.accept()
    service.registry.seen(device.device_id)
    await VoiceSession(websocket, device, service.hub, service.backend, version=version).run()


def create_secure_app(service: Any) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    _guard(app, service)

    def _authenticated(request: Request) -> Optional[Device]:
        return service.registry.authenticate(
            bearer(request.headers),
            mac=request.headers.get("device-id", ""),
            client_id=request.headers.get("client-id", ""),
        )

    @app.get(PREFIX + "/info")
    async def info():
        return _info(service)

    @app.post(PREFIX + "/pair/complete")
    async def pair_complete(request: Request):
        body, error = await _json_body(request)
        if error is not None:
            return error
        secret = _hex(body.get("device_secret"), 32)
        if not secret:
            return _error(400, "device_secret must be 32 bytes in hexadecimal.")
        try:
            pending = service.pairing.complete(str(body.get("pair_id") or ""), secret)
            if pending is None:
                return JSONResponse(status_code=202, content={"status": "pending"})
            device, token = service.registry.add(
                mac=pending.mac,
                client_id=pending.client_id,
                name=pending.approved_name or pending.name,
                board=pending.board,
                firmware=pending.firmware,
                kind=KIND_AUTOYOU,
            )
        except PairingError as exc:
            return _error(exc.status, exc.message)
        except DeviceLimitError as exc:
            return _error(409, str(exc))
        service.stale_stock.discard(device.mac)
        host = public_host(request.scope, request.headers)
        port = service.settings["https_port"]
        LOGGER.info("Assistant device paired: %s (%s)", device.device_id, device.board)
        return {
            "status": "paired",
            "token": token,
            "device_id": device.device_id,
            "name": device.name,
            "server_name": service.backend.server_name(),
            "server_id": service.server_id(),
            "ota_url": f"https://{host}:{port}/xiaozhi/ota/",
            "link_url": f"wss://{host}:{port}{PREFIX}/link",
        }

    async def ota(request: Request):
        device = _authenticated(request)
        if device is None:
            return _error(401, "This device is not paired.")
        body, error = await _json_body(request)
        if error is not None:
            return error
        report = _device_report(body)
        service.registry.seen(device.device_id, firmware=report["firmware"], board=report["board"])
        host = public_host(request.scope, request.headers)
        port = service.settings["https_port"]
        firmware = {"version": report["firmware"] or device.firmware or "0.0.0", "url": ""}
        update = service.offer_update(device.device_id, report)
        if update is not None:
            firmware = {"version": update["version"], "url": f"https://{host}:{port}{PREFIX}/firmware", "force": 1}
        return {
            "websocket": {"url": f"wss://{host}:{port}/xiaozhi/v1/", "token": bearer(request.headers), "version": 1},
            "server_time": server_time(),
            "firmware": firmware,
            "autoyou": {
                "server_name": service.backend.server_name(),
                "server_id": service.server_id(),
                "device_name": device.name,
                "link_url": f"wss://{host}:{port}{PREFIX}/link",
            },
        }

    app.add_api_route("/xiaozhi/ota/", ota, methods=["POST"])
    app.add_api_route("/xiaozhi/ota", ota, methods=["POST"])

    @app.post("/xiaozhi/ota/activate")
    async def activate(request: Request):
        if _authenticated(request) is None:
            return _error(401, "This device is not paired.")
        return {"message": "Device activated"}

    @app.get(PREFIX + "/firmware")
    async def firmware(request: Request):
        device = service.registry.authenticate(bearer(request.headers))
        if device is None:
            return _error(401, "This device is not paired.")
        path = service.update_file(device.device_id)
        if path is None:
            return _error(404, "No update is waiting for this device.")
        return FileResponse(path, media_type="application/octet-stream")

    @app.get(PREFIX + "/wake")
    async def wake(request: Request):
        if _authenticated(request) is None:
            return _error(401, "This device is not paired.")
        return await asyncio.to_thread(service.backend.wake_word)

    @app.get(PREFIX + "/appearance/{revision}")
    async def appearance(revision: str, request: Request):
        device = _authenticated(request)
        if device is None or device.kind != KIND_AUTOYOU:
            return _error(401, "This device is not paired.")
        path = service.appearance.file_for(revision)
        if path is None:
            return _error(404, "That appearance is not available.")
        return FileResponse(path, media_type="application/octet-stream")

    @app.get(PREFIX + "/audio/{key}")
    async def announcement(key: str):
        data = service.hub.announcement(key) if len(key) <= 64 else None
        if data is None:
            return _error(404, "That announcement has expired.")
        return Response(data, media_type="audio/ogg")

    @app.websocket("/xiaozhi/v1/")
    async def voice(websocket: WebSocket):
        await _voice(websocket, service, stock_only=False)

    @app.websocket(PREFIX + "/link")
    async def link(websocket: WebSocket):
        host = websocket.client.host if websocket.client else ""
        device = None
        if client_allowed(host, allow_vpn=service.allow_vpn()):
            device = service.registry.authenticate(bearer(websocket.headers))
        if device is None:
            await websocket.close(1008)
            return
        await websocket.accept()
        address = public_host(websocket.scope, websocket.headers)
        base = f"https://{address}:{service.settings['https_port']}"
        await ControlLink(websocket, device, service.hub, base).run()

    return app


def create_pairing_app(service: Any) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    _guard(app, service)

    @app.get(PREFIX + "/info")
    async def info():
        return _info(service)

    @app.post(PREFIX + "/pair/start")
    async def pair_start(request: Request):
        body, error = await _json_body(request)
        if error is not None:
            return error
        try:
            item = service.pairing.start(
                mac=body.get("device_id"),
                client_id=body.get("client_id"),
                secret_hash=_hex(body.get("secret_hash"), 32),
                name=body.get("name"),
                board=body.get("board"),
                firmware=body.get("firmware"),
                address=request.client.host if request.client else "",
            )
        except PairingError as exc:
            return _error(exc.status, exc.message)
        return {
            "pair_id": item.pair_id,
            "ca_pem": service.ca_pem(),
            "commit": service.pairing.commitment(item).hex(),
            "server_name": service.backend.server_name(),
            "server_id": service.server_id(),
            "https_port": service.settings["https_port"],
            "expires_in": int(item.expires_at - item.created_at),
        }

    @app.post(PREFIX + "/pair/reveal")
    async def pair_reveal(request: Request):
        body, error = await _json_body(request)
        if error is not None:
            return error
        try:
            nonce = service.pairing.reveal(str(body.get("pair_id") or ""), _hex(body.get("device_nonce"), 16))
        except PairingError as exc:
            return _error(exc.status, exc.message)
        return {"server_nonce": nonce.hex()}

    # -- stock XiaoZhi firmware, only when the owner allows it -----------------

    def _stock_refused() -> Optional[JSONResponse]:
        if service.settings["allow_stock_xiaozhi"]:
            return None
        return _error(403, "Stock XiaoZhi firmware is not allowed. Turn it on in AutoYou under Assistant devices.")

    async def stock_ota(request: Request):
        refused = _stock_refused()
        if refused is not None:
            return refused
        body, error = await _json_body(request)
        if error is not None:
            return error
        report = _device_report(body)
        mac = request.headers.get("device-id", "")
        client_id = request.headers.get("client-id", "")
        host = public_host(request.scope, request.headers)
        url = f"ws://{host}:{service.settings['http_port']}/xiaozhi/v1/"
        response: Dict[str, Any] = {
            "server_time": server_time(),
            "firmware": {"version": report["firmware"] or "0.0.0", "url": ""},
        }
        known = service.registry.find_hardware(mac, client_id)
        pending = service.pairing.find_stock(mac, client_id)
        if pending is not None and pending.approved:
            try:
                taken = service.pairing.take_stock(pending.pair_id)
                if taken is None:
                    return _error(409, "Try again.")
                device, token = service.registry.add(
                    mac=taken.mac, client_id=taken.client_id, name=taken.approved_name,
                    board=report["board"] or taken.board, firmware=report["firmware"] or taken.firmware,
                    kind=KIND_XIAOZHI,
                )
            except (DeviceLimitError, ValueError) as exc:
                return _error(409, str(exc))
            service.stale_stock.discard(device.mac)
            LOGGER.info("Stock XiaoZhi device paired: %s (%s)", device.device_id, device.board)
            response["websocket"] = {"url": url, "token": token, "version": 1}
            return response
        if known is not None and known.kind == KIND_XIAOZHI and known.mac not in service.stale_stock:
            if not known.enabled:
                return _error(403, "This device is turned off in AutoYou.")
            service.registry.seen(known.device_id, firmware=report["firmware"], board=report["board"])
            # The token it stored at pairing stays; only the address may change.
            response["websocket"] = {"url": url, "version": 1}
            return response
        try:
            item = service.pairing.start_stock(
                mac=mac, client_id=client_id, board=report["board"], firmware=report["firmware"],
                address=request.client.host if request.client else "",
            )
        except PairingError as exc:
            return _error(exc.status, exc.message)
        response["activation"] = {
            "code": item.code,
            "message": f"AutoYou\n{item.code}",
            "challenge": item.challenge,
            "timeout_ms": 30000,
        }
        return response

    app.add_api_route("/xiaozhi/ota/", stock_ota, methods=["POST"])
    app.add_api_route("/xiaozhi/ota", stock_ota, methods=["POST"])

    @app.post("/xiaozhi/ota/activate")
    async def stock_activate(request: Request):
        refused = _stock_refused()
        if refused is not None:
            return refused
        mac = request.headers.get("device-id", "")
        client_id = request.headers.get("client-id", "")
        pending = service.pairing.find_stock(mac, client_id)
        if pending is None:
            return _error(410, "The activation code expired.")
        if not pending.approved:
            return JSONResponse(status_code=202, content={"message": "Waiting for the code to be entered"})
        return {"message": "Device activated"}

    @app.websocket("/xiaozhi/v1/")
    async def stock_voice(websocket: WebSocket):
        if not service.settings["allow_stock_xiaozhi"]:
            await websocket.close(1008)
            return
        await _voice(websocket, service, stock_only=True)

    # -- the AI worker on this computer ------------------------------------------

    def _require_worker(request: Request) -> Optional[JSONResponse]:
        host = request.client.host if request.client else ""
        forwarded = request.headers.get("x-forwarded-for") or request.headers.get("forwarded")
        expected = service.internal_token()
        if (
            not _is_loopback(host)
            or forwarded
            or not expected
            or not hmac.compare_digest(bearer(request.headers).encode("utf-8"), expected.encode("utf-8"))
        ):
            return _error(403, "Only AutoYou's own agent on this computer may do this.")
        return None

    @app.get("/autoyou/device/internal/devices")
    async def internal_devices(request: Request):
        refused = _require_worker(request)
        if refused is not None:
            return refused
        return {"success": True, "devices": service.device_list(), "default": service.hub.default_device()}

    @app.post("/autoyou/device/internal/control")
    async def internal_control(request: Request):
        refused = _require_worker(request)
        if refused is not None:
            return refused
        body, error = await _json_body(request)
        if error is not None:
            return error
        device_id = service.find_device_id(str(body.get("device") or ""))
        if not device_id:
            return _error(404, "No such device is connected.")
        try:
            if body.get("announce"):
                await service.hub.announce(device_id, str(body["announce"]))
                result = "Announced."
            else:
                arguments = body.get("arguments") if isinstance(body.get("arguments"), dict) else {}
                result = await service.hub.call_tool(device_id, str(body.get("tool") or ""), arguments)
        except (DeviceOffline, McpError, ValueError, RuntimeError) as exc:
            return _error(409, str(exc))
        device = service.registry.get(device_id)
        return {"success": True, "device": device.name if device else device_id, "result": result}

    return app
