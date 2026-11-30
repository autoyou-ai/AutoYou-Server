# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""The Assistant agent's side of device control.

The agent runs in the AI worker process; connected devices live in the server
process. These calls reach the device service on this computer with the same
internal token the AI worker already uses.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import os
from typing import Any, Dict, Optional

from . import settings as device_settings

TOKEN_ENV = "AUTOYOU_AI_INTERNAL_API_TOKEN"
OFF_REPLY = "Speakers are turned off. Turn on Assistant devices in AutoYou on your computer."
UNREACHABLE_REPLY = "The speaker service on this computer is not answering."

_CONTROLS = {
    "volume": ("self.audio_speaker.set_volume", "volume"),
    "brightness": ("self.screen.set_brightness", "brightness"),
    "theme": ("self.screen.set_theme", "theme"),
}


async def _request(method: str, path: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    import aiohttp

    configured = device_settings.load_settings()
    if not configured["enabled"]:
        return {"success": False, "status": "off", "reply": OFF_REPLY}
    token = str(os.environ.get(TOKEN_ENV) or "").strip()
    url = f"http://127.0.0.1:{configured['http_port']}/autoyou/device/internal/{path}"
    try:
        async with aiohttp.ClientSession(trust_env=False) as session:
            async with session.request(
                method, url, json=payload, headers={"Authorization": f"Bearer {token}"},
                timeout=aiohttp.ClientTimeout(total=45),
            ) as response:
                data = await response.json(content_type=None)
                if response.status >= 400 or not isinstance(data, dict):
                    message = data.get("message") if isinstance(data, dict) else ""
                    return {"success": False, "status": "refused", "reply": str(message or UNREACHABLE_REPLY)}
                return data
    except (aiohttp.ClientError, TimeoutError, ValueError, OSError):
        return {"success": False, "status": "unreachable", "reply": UNREACHABLE_REPLY}


async def list_speakers() -> Dict[str, Any]:
    result = await _request("GET", "devices")
    if not result.get("success"):
        return result
    speakers = []
    for item in result.get("devices") or []:
        status = item.get("status") or {}
        speakers.append({
            "id": item.get("device_id"),
            "name": item.get("name"),
            "online": bool(item.get("online")),
            "spoke_last": item.get("device_id") == result.get("default"),
            "volume": status.get("volume"),
            "brightness": status.get("brightness"),
            "theme": status.get("theme"),
            "battery": status.get("battery"),
        })
    return {"success": True, "speakers": speakers}


async def control_speaker(setting: str, value: str, device: str = "") -> Dict[str, Any]:
    key = str(setting or "").strip().lower()
    if key not in _CONTROLS:
        return {"success": False, "reply": "I can change a speaker's volume, brightness or theme."}
    tool, argument = _CONTROLS[key]
    text = str(value or "").strip().lower().rstrip("%")
    if key == "theme":
        if text not in {"light", "dark"}:
            return {"success": False, "reply": "The theme is light or dark."}
        parsed: Any = text
    else:
        try:
            parsed = int(float(text))
        except ValueError:
            return {"success": False, "reply": f"Give the {key} as a number from 0 to 100."}
        parsed = max(0, min(100, parsed))
    result = await _request("POST", "control", {"device": device, "tool": tool, "arguments": {argument: parsed}})
    if not result.get("success"):
        return result
    return {"success": True, "speaker": result.get("device"), setting: parsed}


ADJUST_STEP = 15


async def adjust_speaker(setting: str, direction: str, device: str = "") -> Dict[str, Any]:
    """Turn a speaker's volume or brightness up or down one step."""
    listed = await list_speakers()
    if not listed.get("success"):
        return listed
    wanted = str(device or "").strip().casefold()
    online = [item for item in listed.get("speakers") or [] if item.get("online")]
    if wanted:
        chosen = [item for item in online
                  if wanted in (str(item.get("id") or "").casefold(), str(item.get("name") or "").casefold())
                  or wanted in str(item.get("name") or "").casefold()]
    else:
        chosen = [item for item in online if item.get("spoke_last")] or online
    if not chosen:
        return {"success": False, "reply": "That speaker is not connected right now."}
    current = chosen[0].get(setting)
    if not isinstance(current, (int, float)):
        return {"success": False, "reply": f"I can't read that speaker's {setting}. Say a number instead."}
    target = int(current) + (ADJUST_STEP if direction == "up" else -ADJUST_STEP)
    target = max(5 if setting == "brightness" else 0, min(100, target))
    return await control_speaker(setting, str(target), str(chosen[0].get("id") or ""))


async def announce(text: str, device: str = "") -> Dict[str, Any]:
    message = str(text or "").strip()
    if not message:
        return {"success": False, "reply": "Say what to announce."}
    result = await _request("POST", "control", {"device": device, "announce": message})
    if not result.get("success"):
        return result
    return {"success": True, "speaker": result.get("device"), "announced": message}
