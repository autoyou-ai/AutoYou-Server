# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
"""When a request stops for the owner's authenticator code, the admin agent
carries that request out in the same reply once the code verifies, instead of
only saying the session is active.

The flow drives the real ADK callbacks with synthetic state, codes and ids.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from tests.support.paths import ensure_repo_on_path

ensure_repo_on_path()

from autoyou_agents.admin_agent import admin_tool  # noqa: E402
from autoyou_agents.admin_agent import agent  # noqa: E402

REQUEST = "Admin: is Cloud Pair connected, and what are my speech settings?"
CODE = "000000"
GRANTED = {
    "valid": True,
    "status": "success",
    "message": "Admin session granted for 1 hour (client: admin). You can now perform high-risk operations.",
}
NEEDS_SESSION = {"status": "error", "code": 401, "needs_admin_session": True, "message": "Admin session required."}


def _request(text):
    return SimpleNamespace(
        config=SimpleNamespace(system_instruction="Base instruction."),
        contents=[SimpleNamespace(role="user", parts=[SimpleNamespace(text=text)])],
    )


def _before(state, invocation, text):
    request = _request(text)
    response = asyncio.run(agent._admin_before_model_callback(
        SimpleNamespace(state=state, invocation_id=invocation), request))
    return response, request.config.system_instruction


def _after(state, invocation, tool_name, result):
    agent._admin_after_tool_callback(
        SimpleNamespace(name=tool_name), {}, SimpleNamespace(state=state, invocation_id=invocation), result)


def _ask_and_get_stopped_for_code(state):
    response, _ = _before(state, "turn-1", REQUEST)
    assert response is None  # the model handles the request
    _after(state, "turn-1", "get_cloud_pair_status", NEEDS_SESSION)


def _send_code(state, invocation, result=GRANTED):
    response, _ = _before(state, invocation, CODE)
    assert response.content.parts[0].function_call.name == "verify_admin_totp"
    _after(state, invocation, "verify_admin_totp", result)


def test_a_verified_code_carries_out_the_request_that_needed_it():
    state = {}
    _ask_and_get_stopped_for_code(state)
    assert state[admin_tool._ADMIN_TOTP_PENDING_STATE_KEY] is True

    _send_code(state, "turn-2")
    response, instruction = _before(state, "turn-2", CODE)

    assert response is None  # the model answers instead of a canned "session granted"
    assert "Base instruction." in instruction
    assert "admin session is active" in instruction
    assert REQUEST in instruction


def test_the_request_stays_in_view_for_every_model_call_of_that_reply():
    state = {}
    _ask_and_get_stopped_for_code(state)
    _send_code(state, "turn-2")
    _before(state, "turn-2", CODE)
    # The model checks the session itself while answering; that must not end the reply.
    _after(state, "turn-2", "check_admin_session", {"active": True, "minutes_remaining": 59, "seconds_remaining": 3590})
    response, instruction = _before(state, "turn-2", CODE)
    assert response is None
    assert REQUEST in instruction


def test_the_next_turn_does_not_repeat_the_request():
    state = {}
    _ask_and_get_stopped_for_code(state)
    _send_code(state, "turn-2")
    response, instruction = _before(state, "turn-3", "thanks")
    assert response is None
    assert REQUEST not in instruction


def test_a_code_with_nothing_waiting_still_just_confirms_the_session():
    state = {}
    _send_code(state, "turn-1")
    response, _ = _before(state, "turn-1", CODE)
    assert response.content.parts[0].text == GRANTED["message"]


def test_moving_on_drops_the_waiting_request():
    state = {}
    _ask_and_get_stopped_for_code(state)
    _before(state, "turn-2", "never mind, what time is it?")
    _send_code(state, "turn-3")
    response, instruction = _before(state, "turn-3", CODE)
    assert response.content.parts[0].text == GRANTED["message"]
    assert REQUEST not in instruction


def test_a_wrong_code_keeps_the_request_for_the_next_code():
    state = {}
    _ask_and_get_stopped_for_code(state)
    _send_code(state, "turn-2", {"valid": False, "status": "error", "message": "Invalid code."})
    response, _ = _before(state, "turn-2", CODE)
    assert response.content.parts[0].text == "Invalid code."

    _send_code(state, "turn-3")
    response, instruction = _before(state, "turn-3", CODE)
    assert response is None
    assert REQUEST in instruction


def test_an_old_request_is_not_carried_out():
    state = {}
    _ask_and_get_stopped_for_code(state)
    held = state[agent._ADMIN_HELD_REQUEST_STATE_KEY]
    held["at"] = time.time() - agent._HELD_REQUEST_MAX_AGE_SECONDS - 5
    _send_code(state, "turn-2")
    response, instruction = _before(state, "turn-2", CODE)
    assert response.content.parts[0].text == GRANTED["message"]
    assert REQUEST not in instruction


def test_an_inactive_session_check_also_holds_the_request():
    state = {}
    _before(state, "turn-1", REQUEST)
    _after(state, "turn-1", "check_admin_session", {"active": False, "totp_configured": True, "message": "No active admin session."})
    _send_code(state, "turn-2")
    response, instruction = _before(state, "turn-2", CODE)
    assert response is None
    assert REQUEST in instruction


def test_no_totp_configured_holds_nothing():
    state = {}
    _before(state, "turn-1", REQUEST)
    _after(state, "turn-1", "check_admin_session", {"active": False, "totp_configured": False, "message": "No 2FA."})
    assert not state.get(agent._ADMIN_HELD_REQUEST_STATE_KEY)
