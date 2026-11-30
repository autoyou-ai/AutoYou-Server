# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.

"""AutoYou Assistant agent: hands-free turns after the wake word.

The root agent hands Assistant mode turns here deterministically (see
``_route_assistant_mode_turn`` in ``autoyou_agents/agent.py``). When the owner
picks this agent directly, the same plans run from ``before_agent_callback`` and
the model answers everything else with the tools below.
"""

from __future__ import annotations

from typing import Any, Dict

from google.adk.agents import Agent
from google.genai import types

from autoyou_agents.shared_tools.datetime_tool import (
    get_current_datetime,
    inject_realtime_datetime_into_request,
)

from shared.assistant_world import WORLD_INSTRUCTIONS

from . import assistant_tool
from .device_link import worker as device_worker
from .prompt import AGENT_DESCRIPTION, AGENT_INSTRUCTION, AGENT_NAME


async def assistant_open_web_page(url: str, read_text: bool = False) -> Dict[str, Any]:
    """Open a web page in the browser desktop and read its title (and text).

    Args:
        url: The page, e.g. "example.com" or "https://example.com/news".
        read_text: Also read the start of the visible text.

    Returns:
        ``status``, a spoken ``reply``, and the page ``title`` and ``url``.
    """
    if not assistant_tool.browser_agent_installed():
        return {"status": "not_installed", "reply": assistant_tool.BROWSER_AGENT_MISSING_REPLY}
    return await assistant_tool.read_web_page(url, read_text=bool(read_text))


def assistant_list_windows() -> Dict[str, Any]:
    """List the windows open on this computer."""
    return assistant_tool.list_windows()


def assistant_focus_window(title: str) -> Dict[str, Any]:
    """Bring the window whose title (or app name) matches ``title`` to the front."""
    return assistant_tool.focus_window(title)


async def assistant_list_speakers() -> Dict[str, Any]:
    """List paired voice devices, whether they are online, and their settings."""
    return await device_worker.list_speakers()


async def assistant_set_speaker(setting: str, value: str, speaker: str = "") -> Dict[str, Any]:
    """Change one setting on a paired speaker device.

    Args:
        setting: "volume", "brightness" or "theme".
        value: 0-100 for volume and brightness; "light" or "dark" for theme.
        speaker: The speaker's name. Empty means the one that spoke last.
    """
    return await device_worker.control_speaker(setting, value, speaker)


async def assistant_announce_on_speaker(message: str, speaker: str = "") -> Dict[str, Any]:
    """Say a short message aloud on a paired speaker device.

    Args:
        message: What to say.
        speaker: The speaker's name. Empty means the one that spoke last.
    """
    return await device_worker.announce(message, speaker)


def _user_text(callback_context: Any) -> str:
    content = getattr(callback_context, "user_content", None)
    return " ".join(
        str(part.text) for part in getattr(content, "parts", None) or [] if getattr(part, "text", None)
    ).strip()


async def _assistant_before_agent_callback(callback_context: Any) -> Any:
    """Web reads and window steps need no model; everything else does."""
    plan = assistant_tool.plan_request(_user_text(callback_context))
    if plan.route not in {assistant_tool.ROUTE_BROWSER, assistant_tool.ROUTE_DESKTOP, assistant_tool.ROUTE_SPEAKER}:
        return None
    if plan.route == assistant_tool.ROUTE_BROWSER and not assistant_tool.browser_agent_installed():
        return types.Content(role="model", parts=[types.Part(text=assistant_tool.BROWSER_AGENT_MISSING_REPLY)])
    if plan.needs_browser_agent:
        # Clicking, typing and signing in are the Browser agent's job.
        return None
    try:
        result = await assistant_tool.run_plan(plan)
    except Exception as exc:  # noqa: BLE001 - reported, never hidden
        return types.Content(role="model", parts=[types.Part(text=f"That didn't work: {exc}")])
    if not result:
        return None
    return types.Content(role="model", parts=[types.Part(text=str(result.get("reply") or ""))])


async def _assistant_before_model_callback(callback_context: Any, llm_request: Any) -> Any:
    inject_realtime_datetime_into_request(llm_request)
    return None


def _world_for_model(world: dict) -> dict:
    # Keep private image bytes out of model prompts and tool results.
    view = dict(world)
    if "background_photo" in view:
        view["background_photo"] = "keep"
    view["objects"] = [{**obj, "photo": "keep"} if "photo" in obj else obj for obj in world["objects"]]
    return view


def assistant_get_world() -> dict:
    """Read the current Assistant world. Uploaded pictures are represented by 'keep'."""
    from shared.assistant_skin import get_active_skin
    from shared.assistant_world import validate_world
    return _world_for_model(validate_world(get_active_skin().get("world")))


def assistant_update_world(world_json: str) -> dict:
    """Replace the Assistant world with validated JSON. No scripts, network assets or credentials."""
    import json
    from shared.assistant_skin import get_active_skin, save_active_skin
    from shared.assistant_world import validate_world
    try:
        if len(world_json.encode("utf-8")) > 131072:
            raise ValueError("World must be at most 128 KiB")
        skin = get_active_skin()
        draft = json.loads(world_json)
        if not isinstance(draft, dict):
            raise ValueError("World must be a JSON object")
        old = skin.get("world") or {}
        if draft.get("background_photo", "keep") == "keep":
            draft["background_photo"] = old.get("background_photo")
        elif draft["background_photo"] is not None:
            raise ValueError("Choose a background picture in Edit world.")
        photos = {obj["id"]: obj["photo"] for obj in old.get("objects", []) if "photo" in obj}
        for obj in draft.get("objects", []):
            if isinstance(obj, dict) and (obj.get("shape") == "photo" or "photo" in obj):
                if obj.get("photo", "keep") != "keep" or not isinstance(obj.get("id"), str) or obj["id"] not in photos:
                    raise ValueError("Choose an object picture in Edit world.")
                obj["photo"] = photos[obj["id"]]
        world = validate_world(draft)
        skin["world"] = world
        save_active_skin(skin)
        return {"success": True, "world": _world_for_model(world)}
    except (ValueError, TypeError) as exc:
        return {"success": False, "error": str(exc)}


def create_assistant_agent(model_config: Any) -> Agent:
    """Factory used by the root agent's static agent map."""
    return Agent(
        name=AGENT_NAME,
        model=model_config,
        description=AGENT_DESCRIPTION,
        instruction=AGENT_INSTRUCTION + "\n" + WORLD_INSTRUCTIONS,
        tools=[assistant_get_world, assistant_update_world, assistant_open_web_page, assistant_list_windows, assistant_focus_window,
               assistant_list_speakers, assistant_set_speaker, assistant_announce_on_speaker, get_current_datetime],
        before_agent_callback=_assistant_before_agent_callback,
        before_model_callback=_assistant_before_model_callback,
    )
