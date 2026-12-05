# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
"""Speech settings changes keep what they do not mention (saved API keys
included), the admin page never receives speech keys, and an AI provider change
can delay the AI restart so the admin agent inside it can finish replying.

All keys and models are synthetic; config writes are replaced.
"""

from __future__ import annotations

import asyncio
import copy
from unittest.mock import AsyncMock, MagicMock

import pytest

import server

SAVED = {"speech": {
    "tts": {"provider": "openai", "openai": {"api_key": "sk-synthetic-saved", "voice": "verse"},
            "azure": {"speech_key": "synthetic-azure-saved", "speech_region": "westus"}},
    "stt": {"model": "small", "language": "ta"},
    "voice_training": {"capture_enabled": True},
}}


def _patched(update):
    cfg, touched, _ = server._apply_admin_ui_config_patch(copy.deepcopy(SAVED), update)
    assert "speech" in touched
    return cfg["speech"]


def test_admin_page_save_without_keys_keeps_the_saved_keys():
    # The admin page never shows keys and leaves them out unless the owner types a new one.
    speech = _patched({"speech": {
        "tts": {"provider": "openai", "openai": {"voice": "verse"}, "azure": {"speech_region": "westus"}},
        "stt": {"model": "small", "language": "en, ta"}}})
    assert speech["tts"]["openai"]["api_key"] == "sk-synthetic-saved"
    assert speech["tts"]["azure"]["speech_key"] == "synthetic-azure-saved"
    assert speech["stt"]["language"] == "en, ta"


@pytest.mark.parametrize("sent", ["", "********", None])
def test_blank_or_masked_keys_keep_the_saved_key(sent):
    update = {"tts": {"openai": {} if sent is None else {"api_key": sent}}}
    assert _patched({"speech": update})["tts"]["openai"]["api_key"] == "sk-synthetic-saved"


def test_a_new_key_replaces_the_saved_one():
    assert _patched({"speech": {"tts": {"openai": {"api_key": "sk-synthetic-new"}}}})["tts"]["openai"]["api_key"] == "sk-synthetic-new"


def test_a_partial_change_keeps_everything_else():
    speech = _patched({"speech": {"stt": {"language": "en, ta"}}})
    assert speech["tts"]["provider"] == "openai"
    assert speech["tts"]["openai"]["voice"] == "verse"
    assert speech["stt"]["model"] == "small"
    assert speech["voice_training"]["capture_enabled"] is True
    assert speech["stt"]["language"] == "en, ta"


def test_capture_changes_only_when_sent():
    assert _patched({"speech": {"voice_training": {"capture_enabled": False}}})["voice_training"]["capture_enabled"] is False


def test_admin_page_copy_never_carries_speech_keys():
    cfg = copy.deepcopy(SAVED)
    server._redact_speech_secrets(cfg)
    assert cfg["speech"]["tts"]["openai"]["api_key"] == ""
    assert cfg["speech"]["tts"]["azure"]["speech_key"] == ""
    assert cfg["speech"]["tts"]["openai"]["api_key_configured"] is True
    assert cfg["speech"]["tts"]["azure"]["speech_key_configured"] is True
    empty = {"speech": {"tts": {"openai": {"api_key": ""}}}}
    server._redact_speech_secrets(empty)
    assert empty["speech"]["tts"]["openai"]["api_key_configured"] is False


@pytest.fixture
def config_writes(monkeypatch):
    monkeypatch.setattr(server.STATE, "config", server._default_config())
    monkeypatch.setattr(server, "_loaded_config_for_update", lambda: copy.deepcopy(server.STATE.config))
    monkeypatch.setattr(server, "_save_and_reload_state_config", lambda config: config)
    monkeypatch.setattr(server, "_apply_google_api_config_to_env", lambda: None)
    monkeypatch.setattr(server, "_is_native_gateway_provider", lambda: False)
    monkeypatch.setattr(server, "ollama_service", MagicMock())
    monkeypatch.setattr(server, "_build_admin_ui_bootstrap_payload", AsyncMock(return_value={}))
    restart = AsyncMock(return_value=True)
    monkeypatch.setattr(server, "restart_ai_agent_server", restart)
    monkeypatch.setattr(server, "stop_ai_agent_server", AsyncMock())
    return restart


@pytest.mark.asyncio
async def test_provider_change_restarts_the_ai_at_once_by_default(config_writes):
    await server._apply_admin_ui_config_update({"ai_provider": {"provider": "custom", "custom_model": "synthetic"}})
    config_writes.assert_awaited_once()


@pytest.mark.asyncio
async def test_provider_change_can_delay_the_ai_restart(config_writes):
    await server._apply_admin_ui_config_update(
        {"ai_provider": {"provider": "custom", "custom_model": "synthetic"}}, defer_ai_restart_seconds=1)
    assert server.STATE.config["ai_provider"]["custom_model"] == "synthetic"  # saved straight away
    config_writes.assert_not_awaited()
    await asyncio.sleep(1.3)
    config_writes.assert_awaited_once()


@pytest.mark.asyncio
async def test_restart_delay_is_capped(config_writes, monkeypatch):
    delays = []

    async def record(seconds):
        delays.append(seconds)

    monkeypatch.setattr(server.asyncio, "sleep", record)
    await server._apply_admin_ui_config_update(
        {"ai_provider": {"provider": "custom"}}, defer_ai_restart_seconds=10_000)
    for task in list(server._DEFERRED_AI_RESTART_TASKS):
        await task
    assert delays == [server._MAX_DEFERRED_AI_RESTART_SECONDS]
