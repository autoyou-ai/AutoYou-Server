# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
"""Admin agent tools for Cloud Pair, speech, voice diagnostics and the AI provider,
and the session the existing read tools now send.

The Admin API is replaced by a recorder; conversations and clips are synthetic.
"""

from __future__ import annotations

import json
import sqlite3
import time
from types import SimpleNamespace
from typing import Any, Dict, List

import numpy as np
import pytest

import autoyou_agents.admin_agent.admin_tool as admin_tool
import autoyou_agents.admin_agent.settings_tools as tools


class _Ctx:
    """ADK tool_context stand-in with an active admin session."""

    def __init__(self) -> None:
        self.state: Dict[str, Any] = {
            "user:admin_session_valid_until": time.time() + 3600,
            "user:admin_session_auth_token": "synthetic-session-token",
        }


def _bootstrap(speech: Dict[str, Any] | None = None, ai_provider: Dict[str, Any] | None = None,
               ollama: Dict[str, Any] | None = None) -> Dict[str, Any]:
    return {"config": {"speech": speech or {"stt": {"model": "base", "language": ""}, "tts": {"provider": "auto"}},
                       "ai_provider": ai_provider or {"provider": "ollama"},
                       "ollama": ollama or {"model": "synthetic-local:7b"}},
            "status": {"openrouter": {"api_key_configured": False}}}


class _Api:
    """Answers Admin API calls by path and records them."""

    def __init__(self, monkeypatch, routes: Dict[str, Any]) -> None:
        self.calls: List[Dict[str, Any]] = []
        self.routes = routes
        monkeypatch.setattr(admin_tool, "_http", self)

    def __call__(self, method, path, payload=None, port=None, host=None, timeout=15, token=None):
        self.calls.append({"method": method, "path": path, "payload": payload, "token": token})
        answer = self.routes.get(f"{method} {path.split('?')[0]}")
        if answer is None:
            return {"status": "success", "code": 200, "data": {}}
        if callable(answer):
            return answer(payload)
        return answer

    def posted(self, path: str) -> List[Dict[str, Any]]:
        return [call for call in self.calls if call["method"] == "POST" and call["path"].split("?")[0] == path]


def ok(data: Any) -> Dict[str, Any]:
    return {"status": "success", "code": 200, "data": data}


# --- existing read tools now carry the session -------------------------------

@pytest.mark.parametrize("call", [
    lambda ctx: admin_tool.get_speech_model_status(tool_context=ctx),
    lambda ctx: admin_tool.get_ai_agent_status(tool_context=ctx),
    lambda ctx: admin_tool.get_model_library(tool_context=ctx),
    lambda ctx: admin_tool.get_model_behavior(tool_context=ctx),
    lambda ctx: admin_tool.get_tunnelmole_status(tool_context=ctx),
    lambda ctx: admin_tool.get_server_overview(tool_context=ctx),
    lambda ctx: admin_tool.set_internet_search_enabled(True, tool_context=ctx),
])
def test_server_reads_send_the_admin_session(monkeypatch, call):
    api = _Api(monkeypatch, {})
    call(_Ctx())
    assert api.calls and all(item["token"] == "synthetic-session-token" for item in api.calls)


def test_a_read_without_a_session_asks_for_the_totp_code(monkeypatch):
    api = _Api(monkeypatch, {"GET /api/speech-models/status": {"status": "error", "code": 401, "data": {}}})
    result = admin_tool.get_speech_model_status()
    assert api.calls[0]["token"] is None
    assert result["needs_admin_session"] is True
    assert "verify_admin_totp" in result["message"]


def test_messaging_restarts_use_the_internal_token_without_a_session(monkeypatch):
    monkeypatch.setenv("AUTOYOU_AI_INTERNAL_API_TOKEN", "synthetic-internal-token")
    api = _Api(monkeypatch, {})
    admin_tool.restart_whatsapp()
    admin_tool.restart_signal()
    assert [call["token"] for call in api.calls] == ["synthetic-internal-token"] * 2


# --- every change needs the session -------------------------------------------

@pytest.mark.parametrize("call", [
    lambda: tools.reconnect_cloud_pair(),
    lambda: tools.activate_cloud_pair_server(),
    lambda: tools.list_cloud_pair_devices(),
    lambda: tools.approve_cloud_pair_device("abcdefghij12345"),
    lambda: tools.forget_cloud_pair_device("abcdefghij12345"),
    lambda: tools.set_speech_languages("en, ta"),
    lambda: tools.set_speech_recognition_model("small"),
    lambda: tools.set_speech_output(provider="native"),
    lambda: tools.get_recent_voice_turns(),
    lambda: tools.diagnose_speech_language(),
    lambda: tools.set_ai_provider("ollama"),
])
def test_changes_and_private_reads_refuse_without_a_session(monkeypatch, call):
    api = _Api(monkeypatch, {})
    result = call()
    assert result["needs_admin_session"] is True
    assert api.calls == []


# --- Cloud Pair ----------------------------------------------------------------

@pytest.mark.parametrize("snapshot, state", [
    ({"enrolled": True, "connected": True, "sse_connected": True, "is_active": True, "cloud_pair_enabled": True}, "connected"),
    ({"enrolled": True, "needs_reregister": True, "connected": False}, "relink_needed"),
    ({"enrolled": True, "token_rejected": True}, "relink_needed"),
    ({"enrolled": True, "is_active": False, "connected": False}, "not_active"),
    ({"enrolled": False}, "not_linked"),
    ({"enrolled": True, "is_active": True, "cloud_pair_enabled": False}, "not_entitled"),
    ({"enrolled": True, "is_active": True, "cloud_pair_enabled": True, "connected": False}, "disconnected"),
])
def test_cloud_pair_status_names_the_state_and_next_step(monkeypatch, snapshot, state):
    _Api(monkeypatch, {"GET /api/cloud/status": ok({**snapshot, "email": "owner@example.invalid"})})
    result = tools.get_cloud_pair_status(tool_context=_Ctx())
    assert result["state"] == state
    assert result["next_step"]
    assert "email" not in json.dumps(result)


def test_reconnect_hands_the_owner_the_sign_in_link_when_the_session_was_replaced(monkeypatch):
    rejected = {"status": "error", "code": 409, "data": {
        "success": False, "detail": "This cloud session was replaced or rejected.", "reregister_url": "/api/cloud/link-start"}}
    _Api(monkeypatch, {"POST /api/cloud/reregister": rejected})
    result = tools.reconnect_cloud_pair(tool_context=_Ctx(), port=8001)
    assert result["status"] == "needs_owner_sign_in"
    assert result["link_url"] == "http://127.0.0.1:8001/api/cloud/link-start"
    assert "Only you" in result["message"]


def test_reconnect_reports_success(monkeypatch):
    _Api(monkeypatch, {"POST /api/cloud/reregister": ok({"success": True, "message": "Cloud link reconnecting."})})
    assert tools.reconnect_cloud_pair(tool_context=_Ctx())["status"] == "success"


def test_device_actions_need_a_real_device_id(monkeypatch):
    api = _Api(monkeypatch, {})
    assert tools.approve_cloud_pair_device("../../admin", tool_context=_Ctx())["status"] == "error"
    assert api.calls == []
    assert tools.forget_cloud_pair_device("abcdefghij12345", tool_context=_Ctx())["status"] == "success"
    assert api.posted("/api/cloud/devices/abcdefghij12345/forget")


# --- speech ----------------------------------------------------------------------

@pytest.mark.parametrize("text, codes, unknown", [
    ("en, ta", ["en", "ta"], []),
    ("Tamil and English", ["ta", "en"], []),
    ("es-MX / pt", ["es", "pt"], []),
    ("auto", [], []),
    ("", [], []),
    ("ta, Klingon", ["ta"], ["Klingon"]),
])
def test_owner_languages_accept_names_and_codes(text, codes, unknown):
    pytest.importorskip("lingua")
    assert tools.parse_owner_languages(text) == (codes, unknown)


def test_setting_languages_sends_only_the_language(monkeypatch):
    pytest.importorskip("lingua")
    api = _Api(monkeypatch, {"GET /api/admin/bootstrap": ok(_bootstrap())})
    result = tools.set_speech_languages("Tamil and English", tool_context=_Ctx())
    assert result["languages"] == ["ta", "en"]
    assert api.posted("/api/admin/config")[0]["payload"] == {"speech": {"stt": {"language": "ta, en"}}}
    assert "small" in result["advice"]  # base is weak outside English


def test_unknown_languages_are_refused(monkeypatch):
    pytest.importorskip("lingua")
    api = _Api(monkeypatch, {})
    assert tools.set_speech_languages("Klingon", tool_context=_Ctx())["status"] == "error"
    assert api.posted("/api/admin/config") == []


def _speech_status(*installed: str) -> Dict[str, Any]:
    return ok({"models": [{"model": name, "installed": True} for name in installed]})


def test_recognition_model_must_be_downloaded_first(monkeypatch):
    api = _Api(monkeypatch, {"GET /api/admin/bootstrap": ok(_bootstrap()),
                             "GET /api/speech-models/status": _speech_status("base")})
    result = tools.set_speech_recognition_model("small", tool_context=_Ctx())
    assert result["not_installed"] == "small"
    assert "download_speech_model" in result["message"]
    assert api.posted("/api/admin/config") == []


def test_english_only_model_reports_the_multilingual_model_in_use(monkeypatch):
    speech = {"stt": {"model": "base", "language": "en, ta"}, "tts": {"provider": "auto"}}
    api = _Api(monkeypatch, {"GET /api/admin/bootstrap": ok(_bootstrap(speech)),
                             "GET /api/speech-models/status": _speech_status("large-v3-turbo")})
    result = tools.set_speech_recognition_model("distil-large-v3", device="cpu", tool_context=_Ctx())
    assert result["model_used"] == "large-v3-turbo"
    assert api.posted("/api/admin/config")[0]["payload"] == {"speech": {"stt": {"model": "distil-large-v3", "device": "cpu"}}}


def test_unknown_model_or_device_is_refused(monkeypatch):
    _Api(monkeypatch, {})
    assert tools.set_speech_recognition_model("enormous", tool_context=_Ctx())["status"] == "error"
    assert tools.set_speech_recognition_model("small", device="tpu", tool_context=_Ctx())["status"] == "error"


@pytest.mark.parametrize("kwargs, patch", [
    ({"provider": "native", "voice": "m2"}, {"provider": "native", "native": {"voice": "M2"}}),
    ({"provider": "openai", "voice": "Verse"}, {"provider": "openai", "openai": {"voice": "verse"}}),
    ({"provider": "system", "voice": "Synthetic Voice"}, {"provider": "system", "system_voice": "Synthetic Voice"}),
    ({"language": "ta", "rate": 1.25}, {"language": "ta", "rate": 1.25}),
    ({"language": "auto"}, {"language": ""}),
])
def test_voice_output_changes_only_what_was_asked(monkeypatch, kwargs, patch):
    api = _Api(monkeypatch, {"GET /api/admin/bootstrap": ok(_bootstrap())})
    assert tools.set_speech_output(tool_context=_Ctx(), **kwargs)["status"] == "success"
    assert api.posted("/api/admin/config")[0]["payload"] == {"speech": {"tts": patch}}


@pytest.mark.parametrize("kwargs", [
    {"provider": "loud"}, {"provider": "native", "voice": "Z9"}, {"provider": "openai", "voice": "nobody"},
    {"rate": 9}, {"language": "Tamil English"}, {},
])
def test_voice_output_rejects_bad_values(monkeypatch, kwargs):
    api = _Api(monkeypatch, {"GET /api/admin/bootstrap": ok(_bootstrap())})
    assert tools.set_speech_output(tool_context=_Ctx(), **kwargs)["status"] == "error"
    assert api.posted("/api/admin/config") == []


def test_choosing_a_keyed_voice_provider_points_to_settings_not_chat(monkeypatch):
    _Api(monkeypatch, {"GET /api/admin/bootstrap": ok(_bootstrap())})
    result = tools.set_speech_output(provider="openai", tool_context=_Ctx())
    assert "Settings" in result["message"] and "never in chat" in result["message"]


def test_speech_settings_summary(monkeypatch):
    speech = {"stt": {"model": "base.en", "language": "en, ta"},
              "tts": {"provider": "openai", "openai": {"voice": "verse", "api_key": "", "api_key_configured": True}},
              "voice_training": {"capture_enabled": True}}
    _Api(monkeypatch, {"GET /api/admin/bootstrap": ok(_bootstrap(speech))})
    result = tools.get_speech_settings(tool_context=_Ctx())
    assert result["recognition"]["languages"] == ["en", "ta"]
    assert result["recognition"]["model_used"] == "base"
    assert result["voice_output"] == {"provider": "openai", "voice": "verse", "language": "automatic", "rate": None,
                                      "openai_key_configured": True, "azure_key_configured": False}
    assert result["voice_capture_enabled"] is True


# --- AI provider -------------------------------------------------------------------

@pytest.mark.parametrize("provider, model, patch", [
    ("openrouter", "synthetic/remote-model", {"ai_provider": {"provider": "openrouter", "openrouter_model": "synthetic/remote-model"}}),
    ("custom", "synthetic-model", {"ai_provider": {"provider": "custom", "custom_model": "synthetic-model"}}),
    ("google", "synthetic-gemini", {"ai_provider": {"provider": "google"}, "ollama": {"google_model": "synthetic-gemini"}}),
    ("ollama", "synthetic-local:7b", {"ai_provider": {"provider": "ollama"}, "ollama": {"model": "synthetic-local:7b"}}),
    ("litellm", None, {"ai_provider": {"provider": "litellm"}}),
])
def test_switching_provider_defers_the_ai_restart(monkeypatch, provider, model, patch):
    api = _Api(monkeypatch, {"GET /api/model-library/local": ok({"models": [{"name": "synthetic-local:7b"}]})})
    result = tools.set_ai_provider(provider, model, tool_context=_Ctx())
    assert result["status"] == "success" and result["restart_in_seconds"] == tools.AI_PROVIDER_RESTART_DELAY_SECONDS
    posted = api.posted("/api/admin/config")[0]
    assert posted["payload"] == patch
    assert posted["path"] == f"/api/admin/config?defer_ai_restart={tools.AI_PROVIDER_RESTART_DELAY_SECONDS}"


def test_provider_errors_come_back_without_saving(monkeypatch):
    api = _Api(monkeypatch, {"GET /api/model-library/local": ok({"models": [{"name": "synthetic-local:7b"}]})})
    assert tools.set_ai_provider("skynet", tool_context=_Ctx())["status"] == "error"
    assert "download_model" in tools.set_ai_provider("ollama", "missing:1b", tool_context=_Ctx())["message"]
    assert tools.set_ai_provider("apple_intelligence", "x", tool_context=_Ctx())["status"] == "error"
    assert api.posted("/api/admin/config") == []


def test_server_refusal_is_passed_on(monkeypatch):
    refused = {"status": "error", "code": 400, "data": {"success": False,
               "error": "Enter an OpenRouter API key before selecting OpenRouter + Agents."}}
    _Api(monkeypatch, {"POST /api/admin/config": refused})
    result = tools.set_ai_provider("openrouter", tool_context=_Ctx())
    assert result["status"] == "error" and "OpenRouter API key" in result["message"]


def test_ai_provider_settings(monkeypatch):
    _Api(monkeypatch, {"GET /api/admin/bootstrap": ok(_bootstrap(ai_provider={"provider": "openrouter",
                                                                              "openrouter_model": "synthetic/remote"}))})
    result = tools.get_ai_provider_settings(tool_context=_Ctx())
    assert (result["provider"], result["model"]) == ("openrouter", "synthetic/remote")


# --- voice turns ----------------------------------------------------------------------

def _event(author: str, text: str) -> str:
    return json.dumps({"author": author, "content": {"role": author, "parts": [{"text": text}]}})


def test_recent_voice_turns_pair_what_was_heard_with_the_reply(monkeypatch, tmp_path):
    pytest.importorskip("lingua")
    db = tmp_path / "sessions.db"
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE events (session_id TEXT, timestamp REAL, event_data TEXT)")
        connection.executemany("INSERT INTO events VALUES (?, ?, ?)", [
            ("s1", 100.0, _event("user", "[voice transcript] What is the weather like today?")),
            ("s1", 101.0, _event("autoyou_agent", "It is sunny.")),
            ("s1", 102.0, _event("user", "typed message, not voice")),
            ("s1", 103.0, _event("user", "[voice transcript] El tren llega a la estacion en diez minutos.")),
            ("s1", 104.0, _event("autoyou_agent", "Perfecto.")),
        ])
    monkeypatch.setenv("AUTOYOU_SESSION_DB_PATH", str(db))
    result = tools.get_recent_voice_turns(limit=5, tool_context=_Ctx())
    assert [(turn["heard"][:10], turn["text_language"], turn["reply"]) for turn in result["turns"]] == [
        ("El tren ll", "es", "Perfecto."), ("What is th", "en", "It is sunny.")]


def test_recent_voice_turns_flag_text_that_mixes_writing_systems(monkeypatch, tmp_path):
    db = tmp_path / "sessions.db"
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE events (session_id TEXT, timestamp REAL, event_data TEXT)")
        connection.executemany("INSERT INTO events VALUES (?, ?, ?)", [
            # Tamil with an Arabic letter in it: recognition went wrong.
            ("s1", 100.0, _event("user", "[voice transcript] அگர முதல்")),
            # Tamil with an English word in it: ordinary code-switching.
            ("s1", 102.0, _event("user", "[voice transcript] இது WhatsApp இல்லை")),
            # Japanese mixes kanji and kana by design.
            ("s1", 104.0, _event("user", "[voice transcript] 今日はテスト")),
        ])
    monkeypatch.setenv("AUTOYOU_SESSION_DB_PATH", str(db))
    monkeypatch.setattr(tools, "detect_language", lambda text: "")
    result = tools.get_recent_voice_turns(limit=5, tool_context=_Ctx())
    japanese, code_switched, misheard = result["turns"]
    assert misheard["writing_systems"] == ["ARABIC", "TAMIL"]
    assert misheard["likely_misheard"] is True
    assert code_switched["writing_systems"] == ["LATIN", "TAMIL"]
    assert "likely_misheard" not in code_switched
    assert japanese["writing_systems"] == ["CJK"]
    assert "likely_misheard" not in japanese
    assert "do not call them working" in result["note"]


def test_recent_voice_turns_add_no_note_when_nothing_looks_misheard(monkeypatch, tmp_path):
    db = tmp_path / "sessions.db"
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE events (session_id TEXT, timestamp REAL, event_data TEXT)")
        connection.execute("INSERT INTO events VALUES (?, ?, ?)",
                           ("s1", 100.0, _event("user", "[voice transcript] Good morning")))
    monkeypatch.setenv("AUTOYOU_SESSION_DB_PATH", str(db))
    monkeypatch.setattr(tools, "detect_language", lambda text: "")
    result = tools.get_recent_voice_turns(tool_context=_Ctx())
    assert "note" not in result


def test_recent_voice_turns_without_a_store(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTOYOU_SESSION_DB_PATH", str(tmp_path / "missing.db"))
    assert tools.get_recent_voice_turns(tool_context=_Ctx())["turns"] == []


# --- language diagnosis ----------------------------------------------------------------

class _FakeWhisper:
    def detect_language(self, audio):
        return "ml", 0.34, [("ml", 0.34), ("te", 0.29), ("ta", 0.12), ("en", 0.01), ("kn", 0.05),
                            ("hi", 0.04), ("si", 0.03)]


def _clip_store(monkeypatch, tmp_path, entries):
    (tmp_path / "recordings").mkdir()
    for entry in entries:
        (tmp_path / "recordings" / entry["filename"]).write_bytes(b"synthetic audio")
    monkeypatch.setattr(tools, "_recording_index", lambda: (tmp_path, entries))
    from shared import voice_messaging

    monkeypatch.setattr(voice_messaging, "_get_whisper_model", lambda *args: _FakeWhisper())
    monkeypatch.setattr(voice_messaging, "_decode_16k", lambda path: np.zeros(16000, dtype="float32"))


def test_diagnosis_explains_a_related_language_correction(monkeypatch, tmp_path):
    speech = {"stt": {"model": "base", "language": "en, ta"}, "tts": {}}
    _Api(monkeypatch, {"GET /api/admin/bootstrap": ok(_bootstrap(speech))})
    _clip_store(monkeypatch, tmp_path, [
        {"id": "old00001", "filename": "call_old00001.wav", "timestamp": 1.0, "text": "older"},
        {"id": "new00002", "filename": "call_new00002.wav", "timestamp": 2.0, "text": "synthetic words"},
    ])
    result = tools.diagnose_speech_language(tool_context=_Ctx())
    assert result["recording_id"] == "new00002"
    assert result["top_guesses"][0] == {"language": "ml", "probability": 0.34}
    assert "transcribes it as ta" in result["outcome"]
    assert result["owner_languages"][1] == {"language": "ta", "rank": 3, "probability": 0.12}
    assert "en" in result["advice"] and "small" in result["advice"]  # English barely heard on base


def test_diagnosis_without_saved_clips_explains_how_to_get_one(monkeypatch, tmp_path):
    _Api(monkeypatch, {"GET /api/admin/bootstrap": ok(_bootstrap())})
    monkeypatch.setattr(tools, "_recording_index", lambda: (tmp_path, []))
    assert "voice capture" in tools.diagnose_speech_language(tool_context=_Ctx())["message"]


# --- wiring ---------------------------------------------------------------------------------

def test_admin_agent_offers_the_new_tools():
    from autoyou_agents.admin_agent import agent

    names = {getattr(tool, "__name__", "") for tool in agent.create_admin_agent("ollama/synthetic").tools}
    assert {
        "get_cloud_pair_status", "reconnect_cloud_pair", "activate_cloud_pair_server", "list_cloud_pair_devices",
        "approve_cloud_pair_device", "forget_cloud_pair_device", "get_speech_settings", "set_speech_languages",
        "set_speech_recognition_model", "set_speech_output", "get_recent_voice_turns", "diagnose_speech_language",
        "get_ai_provider_settings", "set_ai_provider",
    } <= names
