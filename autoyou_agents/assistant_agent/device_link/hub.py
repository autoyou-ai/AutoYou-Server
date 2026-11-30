# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Connected devices: voice sessions, control links, tools and announcements."""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import asyncio
import json
import logging
import secrets
import time
from typing import Any, Dict, List, Optional, Tuple

from fastapi import WebSocket

from . import audio, protocol
from .mcp import McpClient, McpError
from .registry import Device, DeviceRegistry, clean_label, normalize_capabilities

LOGGER = logging.getLogger(__name__)

CONTROL_FIRST_ID = 1_000_000
STATUS_INTERVAL = 30
LINK_IDLE_TIMEOUT = 100.0
ANNOUNCEMENT_TTL = 5 * 60.0
MAX_ANNOUNCEMENTS = 16
MAX_ANNOUNCEMENT_CHARS = 600
STATUS_KEYS = (
    "volume", "brightness", "display", "theme", "battery", "charging", "rssi", "ip", "ssid", "state", "free_heap",
    "uptime_s", "mode", "robot_view", "robot_full", "robot_world",
)
COMMANDS = ("reboot", "check_update", "unpair", "rename")


class DeviceOffline(RuntimeError):
    pass


def clean_status(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    result: Dict[str, Any] = {}
    for key in STATUS_KEYS:
        value = raw.get(key)
        if isinstance(value, bool) or isinstance(value, (int, float)):
            result[key] = value
        elif isinstance(value, str):
            result[key] = clean_label(value, 64)
    return result


class ControlLink:
    """The idle connection from an autoyou-esp32 device."""

    def __init__(self, websocket: WebSocket, device: Device, hub: "DeviceHub", public_base: str) -> None:
        self.ws = websocket
        self.device = device
        self.hub = hub
        self.public_base = public_base  # https://host:port as this device reaches us
        self.status: Dict[str, Any] = {}
        self.connected_at = time.time()
        self.wake_revision = ""  # the server wake word this speaker listens for
        self.wake_supported: Optional[bool] = None  # unknown until the speaker reports itself
        self.wake_active: Optional[bool] = None
        self.appearance_revision: Optional[str] = None
        # Older firmware has no capability object and keeps its existing behavior.
        self.capabilities: Optional[Dict[str, bool]] = None
        self._send_lock = asyncio.Lock()
        self.mcp = McpClient(self._send_mcp, first_id=CONTROL_FIRST_ID)

    async def send(self, payload: Dict[str, Any]) -> None:
        async with self._send_lock:
            await self.ws.send_text(json.dumps(payload, ensure_ascii=False))

    async def _send_mcp(self, payload: Dict[str, Any]) -> None:
        await self.send({"type": "mcp", "payload": payload})

    async def close(self) -> None:
        try:
            await self.ws.close()
        except Exception:  # noqa: BLE001 - already gone
            pass

    async def run(self) -> None:
        self.hub.attach_link(self)
        try:
            await self.send({"type": "hello", "server_name": self.hub.server_name(),
                             "status_interval": STATUS_INTERVAL,
                             "wake_revision": await asyncio.to_thread(self.hub.wake_revision),
                             "appearance_revision": self.hub.appearance_revision()})
            while True:
                event = await asyncio.wait_for(self.ws.receive(), LINK_IDLE_TIMEOUT)
                if event.get("type") == "websocket.disconnect":
                    break
                payload = protocol.parse_text(event.get("text") or "")
                if payload is None:
                    continue
                kind = payload.get("type")
                if kind == "mcp":
                    self.mcp.handle(payload.get("payload"))
                    continue
                if kind in ("hello", "status"):
                    self.status = clean_status(payload.get("status")) or self.status
                    capabilities = payload.get("capabilities")
                    if isinstance(capabilities, dict):
                        self.capabilities = normalize_capabilities(capabilities)
                        self.hub.registry.set_capabilities(self.device.device_id, self.capabilities)
                    elif kind == "hello":
                        self.capabilities = None
                        self.hub.registry.set_capabilities(self.device.device_id, None)
                    self.hub.registry.seen(
                        self.device.device_id,
                        firmware=str(payload.get("firmware") or ""),
                        board=str(payload.get("board") or ""),
                    )
                    reported = payload.get("wake_revision")
                    if isinstance(payload.get("wake_active"), bool):
                        self.wake_active = payload["wake_active"]
                    appearance = payload.get("appearance_revision")
                    if isinstance(appearance, str):
                        self.appearance_revision = appearance[:64]
                        ready = self.hub.appearance_revision()
                        if kind == "status" and ready and ready != self.appearance_revision:
                            await self.send({"type": "command", "command": "appearance", "appearance_revision": ready})
                    if kind == "hello":
                        self.wake_supported = isinstance(reported, str)
                    if isinstance(reported, str):
                        self.wake_supported = True
                        self.wake_revision = reported[:64]
                        current = await asyncio.to_thread(self.hub.wake_revision)
                        # The speaker fetches the new model while it is idle.
                        if kind == "status" and current != self.wake_revision:
                            await self.send({"type": "command", "command": "wake", "wake_revision": current})
                if kind == "hello" and (self.capabilities is None or self.capabilities["controls"]):
                    self.mcp.start_discovery()
        except asyncio.TimeoutError:
            LOGGER.info("Assistant device %s stopped reporting", self.device.device_id)
        except Exception as exc:  # noqa: BLE001 - a broken connection ends the link
            LOGGER.debug("Assistant device link ended: %s", type(exc).__name__)
        finally:
            self.mcp.close()
            self.hub.detach_link(self)
            await self.close()


class DeviceHub:
    def __init__(self, registry: DeviceRegistry, backend: Any, appearance: Any = None) -> None:
        self.registry = registry
        self.backend = backend
        self.appearance = appearance
        self.links: Dict[str, ControlLink] = {}
        self.voices: Dict[str, Any] = {}
        self.active: Dict[str, float] = {}
        self._announcements: Dict[str, Tuple[bytes, float]] = {}

    def server_name(self) -> str:
        return self.backend.server_name()

    def wake_revision(self) -> str:
        try:
            return self.backend.wake_revision()
        except Exception as exc:  # noqa: BLE001 - the speaker keeps its present word
            LOGGER.warning("Assistant device wake word unavailable: %s", type(exc).__name__)
            return ""

    def appearance_revision(self) -> str:
        return self.appearance.revision if self.appearance is not None else ""

    async def broadcast_appearance(self, revision: str) -> None:
        if not revision:
            return
        for link in list(self.links.values()):
            if link.appearance_revision is not None and link.appearance_revision != revision:
                try:
                    await link.send({"type": "command", "command": "appearance", "appearance_revision": revision})
                except Exception as exc:  # noqa: BLE001 - a disconnected device retries on reconnect
                    LOGGER.debug("Could not notify speaker about appearance: %s", type(exc).__name__)

    # -- connections ------------------------------------------------------------

    def attach_link(self, link: ControlLink) -> None:
        previous = self.links.get(link.device.device_id)
        self.links[link.device.device_id] = link
        if previous is not None and previous is not link:
            asyncio.ensure_future(previous.close())

    def detach_link(self, link: ControlLink) -> None:
        if self.links.get(link.device.device_id) is link:
            self.links.pop(link.device.device_id, None)

    def attach_voice(self, session: Any) -> None:
        previous = self.voices.get(session.device.device_id)
        self.voices[session.device.device_id] = session
        self.touch(session.device.device_id)
        if previous is not None and previous is not session:
            asyncio.ensure_future(previous.close())

    def detach_voice(self, session: Any) -> None:
        if self.voices.get(session.device.device_id) is session:
            self.voices.pop(session.device.device_id, None)

    def touch(self, device_id: str) -> None:
        self.active[device_id] = time.time()

    async def disconnect(self, device_id: str) -> None:
        link = self.links.get(device_id)
        voice = self.voices.get(device_id)
        if link is not None:
            await link.close()
        if voice is not None:
            await voice.close(1008)

    async def close(self) -> None:
        for device_id in list(set(self.links) | set(self.voices)):
            await self.disconnect(device_id)
        self._announcements.clear()

    def state(self, device_id: str) -> Dict[str, Any]:
        link = self.links.get(device_id)
        voice = self.voices.get(device_id)
        device = self.registry.get(device_id)
        capabilities = link.capabilities if link is not None else device.capabilities if device is not None else None
        return {
            "online": link is not None or voice is not None,
            "in_conversation": voice is not None,
            "controllable": bool(link is not None and (link.capabilities is None or link.capabilities["controls"]))
            or bool(voice is not None and voice.mcp is not None),
            "capabilities": dict(capabilities) if capabilities is not None else None,
            "status": dict(link.status) if link is not None else {},
            "wake_revision": link.wake_revision if link is not None else "",
            "wake_supported": link.wake_supported if link is not None else None,
            "wake_active": link.wake_active if link is not None else None,
            "appearance_revision": link.appearance_revision if link is not None else None,
            "last_conversation": self.active.get(device_id, 0.0),
        }

    # -- control ------------------------------------------------------------------

    def _mcp(self, device_id: str) -> McpClient:
        link = self.links.get(device_id)
        if link is not None:
            if link.capabilities is not None and not link.capabilities["controls"]:
                raise McpError("This device does not provide remote settings.")
            return link.mcp
        voice = self.voices.get(device_id)
        if voice is not None and voice.mcp is not None:
            return voice.mcp
        raise DeviceOffline("This device is not connected right now.")

    async def tools(self, device_id: str) -> List[Dict[str, Any]]:
        return await self._mcp(device_id).ready_tools()

    async def call_tool(self, device_id: str, name: str, arguments: Optional[Dict[str, Any]] = None) -> str:
        client = self._mcp(device_id)
        tools = await client.ready_tools()
        if name not in {tool.get("name") for tool in tools}:
            raise McpError("This device does not offer that control.")
        result = await client.call(name, arguments)
        if name == "self.screen.set_robot_view" and str(result).strip().lower() == "false":
            raise McpError("This view is not installed on the speaker.")
        link = self.links.get(device_id)
        if link is not None:
            # Reflect the change before the next periodic status.
            key = {"self.audio_speaker.set_volume": "volume", "self.screen.set_brightness": "brightness",
                   "self.screen.set_theme": "theme", "self.screen.set_robot_view": "robot_view"}.get(name)
            if key and arguments and key in arguments:
                link.status[key] = arguments[key]
        return result

    async def command(self, device_id: str, command: str, **fields: Any) -> None:
        if command not in COMMANDS:
            raise ValueError("Unknown device command.")
        link = self.links.get(device_id)
        if link is None:
            raise DeviceOffline("This device is not connected right now.")
        capability = {"reboot": "restart", "check_update": "firmware_update"}.get(command)
        if capability and link.capabilities is not None and not link.capabilities[capability]:
            raise ValueError("This device does not support that action.")
        await link.send({"type": "command", "command": command, **fields})

    # -- announcements ------------------------------------------------------------

    def _prune_announcements(self) -> None:
        now = time.monotonic()
        for key in [key for key, (_data, expires) in self._announcements.items() if expires <= now]:
            self._announcements.pop(key, None)
        while len(self._announcements) >= MAX_ANNOUNCEMENTS:
            self._announcements.pop(next(iter(self._announcements)))

    def announcement(self, key: str) -> Optional[bytes]:
        self._prune_announcements()
        item = self._announcements.get(key)
        return item[0] if item else None

    async def announce(self, device_id: str, text: str) -> None:
        """Speak ``text`` on an idle device."""
        link = self.links.get(device_id)
        if link is None:
            raise DeviceOffline("This device is not connected right now.")
        if link.capabilities is not None and not link.capabilities["announce"]:
            raise ValueError("This device does not support announcements.")
        parts = protocol.sentences(str(text or "")[:MAX_ANNOUNCEMENT_CHARS])
        if not parts:
            raise ValueError("Type something to announce.")
        pcm = bytearray()
        subtitles: List[Dict[str, Any]] = []
        for sentence in parts:
            spoken = await self.backend.synthesize(sentence)
            if not spoken:
                raise RuntimeError("Speech is not available on this server.")
            subtitles.append({"start_ms": int(audio.pcm_seconds(bytes(pcm), audio.DOWNLINK_RATE) * 1000),
                              "text": sentence})
            pcm.extend(spoken)
        data = await asyncio.to_thread(audio.pcm_to_ogg_opus, bytes(pcm))
        self._prune_announcements()
        key = secrets.token_urlsafe(24)
        self._announcements[key] = (data, time.monotonic() + ANNOUNCEMENT_TTL)
        await link.send({
            "type": "notify",
            "audio_url": f"{link.public_base}/autoyou/device/v1/audio/{key}",
            "subtitles": subtitles,
        })
        self.touch(device_id)

    def default_device(self) -> Optional[str]:
        """The device that spoke most recently, else the only connected one."""
        connected = [key for key in set(self.links) | set(self.voices)]
        recent = sorted((key for key in connected if key in self.active), key=self.active.get, reverse=True)
        if recent:
            return recent[0]
        return connected[0] if len(connected) == 1 else None
