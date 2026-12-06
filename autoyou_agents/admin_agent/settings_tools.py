"""Admin agent tools for Cloud Pair, speech, voice diagnostics and the AI provider.

Every tool goes through the Admin API with the owner's admin session (see
``admin_tool``): reads return ``needs_admin_session`` until the owner gives a
TOTP code, and changes refuse to run without one. Tools never accept or return
API keys, tokens or passwords; the owner enters those in Settings.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import json
import os
import re
import sqlite3
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from shared.speech_config import (
    OPENAI_TTS_VOICES,
    STT_COMPUTE_TYPE_SUGGESTIONS,
    WHISPER_LANGUAGES,
    effective_stt_model,
    speech_language,
    speech_languages,
)
from shared.speech_language import detect_language, owner_language_choice

from .admin_tool import (
    ADMIN_SESSION_REQUIRED_MESSAGE,
    _admin_api,
    _check_admin_session,
    _resolve_port,
    logger,
)

# Seconds the AI process waits before restarting after an AI provider change,
# so the admin agent (which runs inside it) can finish its reply first.
AI_PROVIDER_RESTART_DELAY_SECONDS = 45

AI_PROVIDERS = (
    "ollama", "ollama_gateway", "odysseus", "openclaw", "hermes", "pi",
    "custom", "openrouter", "litellm", "google", "apple_intelligence",
)
# Where each provider keeps its model name in the config.
_AI_PROVIDER_MODEL_FIELD: Dict[str, Tuple[str, str]] = {
    "ollama": ("ollama", "model"),
    "ollama_gateway": ("ollama", "model"),
    "google": ("ollama", "google_model"),
    "openrouter": ("ai_provider", "openrouter_model"),
    "litellm": ("ai_provider", "litellm_model"),
    "custom": ("ai_provider", "custom_model"),
    "odysseus": ("ai_provider", "odysseus_model"),
    "openclaw": ("ai_provider", "openclaw_model"),
    "hermes": ("ai_provider", "hermes_model"),
    "pi": ("ai_provider", "pi_model"),
}
TTS_PROVIDERS = ("auto", "native", "system", "openai", "azure", "emotivoice", "custom", "off")
STT_DEVICES = ("cpu", "cuda", "auto")
_FALLBACK_STT_MODELS = (
    "tiny", "tiny.en", "base", "base.en", "small", "small.en", "medium", "medium.en",
    "large-v1", "large-v2", "large-v3", "large", "large-v3-turbo", "turbo",
    "distil-small.en", "distil-medium.en", "distil-large-v2", "distil-large-v3", "distil-large-v3.5",
)
# Models that recognise short phrases outside English far better than tiny/base.
_STRONG_MULTILINGUAL_MODELS = ("small", "medium", "large-v3-turbo", "large-v3")
_DEVICE_ID = re.compile(r"[a-z0-9]{15}")
_VOICE_PREFIX = "[voice transcript]"


def _session_required(tool_context: Any) -> Optional[Dict[str, Any]]:
    if _check_admin_session(tool_context):
        return None
    return {"status": "error", "needs_admin_session": True, "message": ADMIN_SESSION_REQUIRED_MESSAGE}


def _failed(result: Dict[str, Any]) -> bool:
    return result.get("status") != "success"


def _error(result: Dict[str, Any], fallback: str) -> Dict[str, Any]:
    if result.get("needs_admin_session"):
        return result
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    detail = str(data.get("error") or data.get("detail") or data.get("message") or "").strip()
    return {"status": "error", "code": result.get("code"), "message": detail or fallback}


def _admin_config(tool_context: Any, port: Optional[int], host: Optional[str]) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    """The server's settings as the admin page sees them (secrets blanked)."""
    result = _admin_api("GET", "/api/admin/bootstrap", tool_context=tool_context, port=port, host=host, timeout=30)
    if _failed(result):
        return None, _error(result, "Could not read the server settings.")
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    return data, result


def _save_config(patch: Dict[str, Any], tool_context: Any, port: Optional[int], host: Optional[str],
                 *, defer_ai_restart: Optional[int] = None) -> Dict[str, Any]:
    path = "/api/admin/config"
    if defer_ai_restart is not None:
        path += f"?defer_ai_restart={int(defer_ai_restart)}"
    result = _admin_api("POST", path, patch, tool_context=tool_context, port=port, host=host, timeout=60)
    if _failed(result):
        return _error(result, "The server did not accept the change.")
    return {"status": "success"}


# ─────────────────────────────────────────────────────────────────────────────
# Cloud Pair
# ─────────────────────────────────────────────────────────────────────────────

def _cloud_next_step(snapshot: Dict[str, Any]) -> Tuple[str, str]:
    if not (snapshot.get("enrolled") or snapshot.get("registered")):
        return "not_linked", "This server is not linked to an AutoYou account. Call reconnect_cloud_pair() to link it."
    if snapshot.get("token_rejected") or snapshot.get("needs_reregister"):
        return "relink_needed", (
            "The saved cloud session expired or was replaced, so phones cannot reach this server through "
            "the cloud. Call reconnect_cloud_pair()."
        )
    if snapshot.get("needs_activation") or snapshot.get("is_active") is False:
        return "not_active", (
            "Another server on this account is the active one, so Cloud Pair messages go there. "
            "Call activate_cloud_pair_server() to move them to this server."
        )
    if snapshot.get("cloud_pair_enabled") is False:
        return "not_entitled", "This account's plan does not include Cloud Pair."
    if snapshot.get("info_unreachable"):
        return "cloud_unreachable", "The AutoYou account service is not reachable from this server right now."
    if snapshot.get("connected") and snapshot.get("sse_connected"):
        return "connected", "Connected: phones reach this server through the cloud."
    return "disconnected", "Linked but not connected. Call reconnect_cloud_pair() to reconnect."


def get_cloud_pair_status(tool_context: Optional[Any] = None, port: Optional[int] = None,
                          host: Optional[str] = None) -> Dict[str, Any]:
    """Whether phones can reach this server through AutoYou Cloud Pair, and what to do if not.

    Reports whether the server is linked to the owner's account, connected,
    the account's active server, and entitled to Cloud Pair, with the next step.

    Args:
        tool_context: Injected by ADK.
        port: Override Admin Web port.
        host: Override Admin Web host.

    Returns:
        dict with ``state`` (connected, relink_needed, not_active, not_linked,
        not_entitled, cloud_unreachable or disconnected) and ``next_step``.
    """
    result = _admin_api("GET", "/api/cloud/status", tool_context=tool_context, port=port, host=host)
    if _failed(result):
        return _error(result, "Could not read the Cloud Pair status.")
    snapshot = result.get("data") if isinstance(result.get("data"), dict) else {}
    state, next_step = _cloud_next_step(snapshot)
    return {
        "status": "success",
        "state": state,
        "next_step": next_step,
        "linked": bool(snapshot.get("enrolled") or snapshot.get("registered")),
        "connected": bool(snapshot.get("connected") and snapshot.get("sse_connected")),
        "active_server": snapshot.get("is_active"),
        "cloud_pair_enabled": snapshot.get("cloud_pair_enabled"),
        "account_signed_in": snapshot.get("account_signed_in"),
        "server_id": snapshot.get("server_id") or "",
        "message": str(snapshot.get("status_message") or "").strip() or next_step,
    }


def reconnect_cloud_pair(tool_context: Optional[Any] = None, port: Optional[int] = None,
                         host: Optional[str] = None) -> Dict[str, Any]:
    """Reconnect this server to AutoYou Cloud Pair, or hand the owner the sign-in link.

    Renews the cloud session when it can and restarts the cloud connection. When
    the account must sign in again, returns ``link_url``: the owner opens it in
    a browser on this computer that is signed in to the admin page, then signs
    in to their AutoYou account. Never sign in for the owner.

    **Requires an active admin session.**

    Args:
        tool_context: Injected by ADK.
        port: Override Admin Web port.
        host: Override Admin Web host.

    Returns:
        dict with ``status`` "success" (reconnecting) or "needs_owner_sign_in"
        with ``link_url``.
    """
    blocked = _session_required(tool_context)
    if blocked:
        return blocked
    result = _admin_api("POST", "/api/cloud/reregister", {}, tool_context=tool_context, port=port, host=host, timeout=30)
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    if result.get("status") == "success":
        return {
            "status": "success",
            "message": str(data.get("message") or "Cloud Pair is reconnecting.").strip()
            + " Check again with get_cloud_pair_status() in a few seconds.",
        }
    if result.get("needs_admin_session"):
        return result
    if data.get("reregister_url"):
        link_url = f"http://127.0.0.1:{_resolve_port(port)}{data['reregister_url']}"
        return {
            "status": "needs_owner_sign_in",
            "link_url": link_url,
            "message": (
                f"{str(data.get('detail') or 'This server must be linked again.').strip()} "
                f"Open {link_url} in a browser on this computer that is signed in to the AutoYou admin page, "
                "then sign in to your AutoYou account. Only you can complete that sign-in."
            ),
        }
    return _error(result, "Cloud Pair could not reconnect.")


def activate_cloud_pair_server(tool_context: Optional[Any] = None, port: Optional[int] = None,
                               host: Optional[str] = None) -> Dict[str, Any]:
    """Make this server the account's active Cloud Pair server.

    An account has one active server; Cloud Pair messages from the owner's
    phones go to it. Activating this one deactivates the others.

    **Requires an active admin session.**

    Args:
        tool_context: Injected by ADK.
        port: Override Admin Web port.
        host: Override Admin Web host.

    Returns:
        dict with status and the server's response.
    """
    blocked = _session_required(tool_context)
    if blocked:
        return blocked
    result = _admin_api("POST", "/api/cloud/activate", {}, tool_context=tool_context, port=port, host=host, timeout=30)
    if _failed(result):
        return _error(result, "Could not make this server the active Cloud Pair server.")
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    if data.get("success") is False:
        return {"status": "error", "message": str(data.get("detail") or data.get("error") or "Activation failed.")}
    return {"status": "success", "message": "This server is now the active Cloud Pair server for the account."}


def list_cloud_pair_devices(tool_context: Optional[Any] = None, port: Optional[int] = None,
                            host: Optional[str] = None) -> Dict[str, Any]:
    """List the devices allowed to reach this server through Cloud Pair, and those waiting for approval.

    **Requires an active admin session.**

    Args:
        tool_context: Injected by ADK.
        port: Override Admin Web port.
        host: Override Admin Web host.

    Returns:
        dict with ``devices``, ``pending`` and ``require_device_approval``.
    """
    blocked = _session_required(tool_context)
    if blocked:
        return blocked
    result = _admin_api("GET", "/api/cloud/devices", tool_context=tool_context, port=port, host=host)
    if _failed(result):
        return _error(result, "Could not list Cloud Pair devices.")
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    return {
        "status": "success",
        "require_device_approval": bool(data.get("require_device_approval")),
        "devices": list(data.get("devices") or []),
        "pending": list(data.get("pending") or []),
    }


def _cloud_device_action(device_id: str, action: str, tool_context: Any, port: Optional[int],
                         host: Optional[str]) -> Dict[str, Any]:
    blocked = _session_required(tool_context)
    if blocked:
        return blocked
    device_id = str(device_id or "").strip()
    if not _DEVICE_ID.fullmatch(device_id):
        return {"status": "error", "message": "Use a device_id exactly as list_cloud_pair_devices() shows it."}
    result = _admin_api("POST", f"/api/cloud/devices/{quote(device_id, safe='')}/{action}", {},
                        tool_context=tool_context, port=port, host=host)
    if _failed(result):
        return _error(result, f"Could not {action} that device.")
    return {"status": "success", "device_id": device_id}


def approve_cloud_pair_device(device_id: str, tool_context: Optional[Any] = None, port: Optional[int] = None,
                              host: Optional[str] = None) -> Dict[str, Any]:
    """Let a waiting device reach this server through Cloud Pair.

    Only approve a device the owner just confirmed is theirs.

    **Requires an active admin session.**

    Args:
        device_id: The device id from list_cloud_pair_devices().
        tool_context: Injected by ADK.
        port: Override Admin Web port.
        host: Override Admin Web host.

    Returns:
        dict with status.
    """
    result = _cloud_device_action(device_id, "approve", tool_context, port, host)
    if result.get("status") == "success":
        result["message"] = "Device approved for Cloud Pair."
    return result


def forget_cloud_pair_device(device_id: str, tool_context: Optional[Any] = None, port: Optional[int] = None,
                             host: Optional[str] = None) -> Dict[str, Any]:
    """Stop a device from reaching this server through Cloud Pair.

    **Requires an active admin session.**

    Args:
        device_id: The device id from list_cloud_pair_devices().
        tool_context: Injected by ADK.
        port: Override Admin Web port.
        host: Override Admin Web host.

    Returns:
        dict with status.
    """
    result = _cloud_device_action(device_id, "forget", tool_context, port, host)
    if result.get("status") == "success":
        result["message"] = "Device removed from Cloud Pair."
    return result


# ─────────────────────────────────────────────────────────────────────────────
# Speech
# ─────────────────────────────────────────────────────────────────────────────

def _language_from_name(name: str) -> str:
    try:
        from lingua import Language

        code = Language.from_str(name).iso_code_639_1.name.lower()
    except Exception:
        return ""
    return code if code in WHISPER_LANGUAGES else ""


def parse_owner_languages(value: str) -> Tuple[List[str], List[str]]:
    """Language codes from "en, ta", "Tamil and English" or "es-MX"; plus what was not understood."""
    text = str(value or "").strip()
    if text.lower() in {"", "auto", "detect", "any", "automatic"}:
        return [], []
    codes: List[str] = []
    unknown: List[str] = []
    for token in re.split(r"\s*(?:[,;/|]|\band\b|&)\s*", text, flags=re.IGNORECASE):
        token = token.strip()
        if not token:
            continue
        found = speech_languages(token) if re.fullmatch(r"[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]+)*", token) else []
        code = found[0] if found and found[0] in WHISPER_LANGUAGES else _language_from_name(token)
        if code and code not in codes:
            codes.append(code)
        elif not code:
            unknown.append(token)
    return codes, unknown


def _model_advice(model: str, languages: List[str]) -> str:
    if any(code != "en" for code in languages) and model in {"tiny", "base"}:
        return (f"The '{model}' model often mistakes the language of short phrases outside English and major "
                "European languages. 'small' or 'large-v3-turbo' recognise them far better "
                "(download with download_speech_model, then set_speech_recognition_model).")
    return ""


def _speech_summary(speech: Dict[str, Any]) -> Dict[str, Any]:
    stt = speech.get("stt") if isinstance(speech.get("stt"), dict) else {}
    tts = speech.get("tts") if isinstance(speech.get("tts"), dict) else {}
    languages = speech_languages(stt.get("language"))
    model = str(stt.get("model") or "base")
    provider = str(tts.get("provider") or "auto")
    voice = {
        "native": (tts.get("native") or {}).get("voice"),
        "auto": (tts.get("native") or {}).get("voice"),
        "system": tts.get("system_voice"),
        "openai": (tts.get("openai") or {}).get("voice"),
        "azure": (tts.get("azure") or {}).get("voice"),
        "emotivoice": (tts.get("emotivoice") or {}).get("speaker"),
    }.get(provider, "")
    return {
        "recognition": {
            "model": model,
            "model_used": effective_stt_model(model, stt.get("language")),
            "languages": languages,
            "languages_note": (
                "Detects any language." if not languages
                else f"Fixed to {languages[0]}." if len(languages) == 1
                else "Detects among these; a close relative of one of them is transcribed as it."
            ),
            "device": stt.get("device"),
            "compute_type": stt.get("compute_type"),
            "advice": _model_advice(model, languages),
        },
        "voice_output": {
            "provider": provider,
            "voice": voice or "",
            "language": str(tts.get("language") or "") or "automatic",
            "rate": tts.get("rate"),
            "openai_key_configured": bool((tts.get("openai") or {}).get("api_key_configured")),
            "azure_key_configured": bool((tts.get("azure") or {}).get("speech_key_configured")),
        },
        "voice_capture_enabled": bool((speech.get("voice_training") or {}).get("capture_enabled")),
    }


def get_speech_settings(tool_context: Optional[Any] = None, port: Optional[int] = None,
                        host: Optional[str] = None) -> Dict[str, Any]:
    """Speech recognition and voice output settings: model, the owner's languages, voice, provider.

    Args:
        tool_context: Injected by ADK.
        port: Override Admin Web port.
        host: Override Admin Web host.

    Returns:
        dict with ``recognition``, ``voice_output`` and ``voice_capture_enabled``.
    """
    data, result = _admin_config(tool_context, port, host)
    if data is None:
        return result
    speech = (data.get("config") or {}).get("speech") or {}
    return {"status": "success", **_speech_summary(speech)}


def set_speech_languages(languages: str, tool_context: Optional[Any] = None, port: Optional[int] = None,
                         host: Optional[str] = None) -> Dict[str, Any]:
    """Set the languages the owner speaks, for voice calls, voice notes and assistant mode.

    Accepts codes or names: "en, ta", "Tamil and English", "es-MX". One
    language fixes recognition to it; several let it detect among them and
    correct a close relative (Malayalam heard for Tamil) to the owner's
    language; "auto" detects any language. Takes effect without a restart.

    **Requires an active admin session.**

    Args:
        languages: The owner's languages, or "auto".
        tool_context: Injected by ADK.
        port: Override Admin Web port.
        host: Override Admin Web host.

    Returns:
        dict with the saved ``languages`` and model advice.
    """
    blocked = _session_required(tool_context)
    if blocked:
        return blocked
    codes, unknown = parse_owner_languages(languages)
    if unknown:
        return {
            "status": "error",
            "message": (f"Not recognised as a language: {', '.join(unknown)}. Use names like Tamil "
                        "or codes like ta, en, es."),
        }
    saved = _save_config({"speech": {"stt": {"language": ", ".join(codes)}}}, tool_context, port, host)
    if _failed(saved):
        return saved
    data, _ = _admin_config(tool_context, port, host)
    model = str((((data or {}).get("config") or {}).get("speech") or {}).get("stt", {}).get("model") or "base")
    return {
        "status": "success",
        "languages": codes,
        "message": ("Speech recognition now detects any language." if not codes
                    else f"Speech recognition languages set to {', '.join(codes)}."),
        "advice": _model_advice(model, codes),
    }


def _known_stt_models() -> Tuple[str, ...]:
    try:
        from faster_whisper.utils import _MODELS

        return tuple(_MODELS)
    except Exception:
        return _FALLBACK_STT_MODELS


def set_speech_recognition_model(model: str, device: Optional[str] = None, compute_type: Optional[str] = None,
                                 tool_context: Optional[Any] = None, port: Optional[int] = None,
                                 host: Optional[str] = None) -> Dict[str, Any]:
    """Choose the Whisper model used to understand speech, and optionally its device.

    The model must already be downloaded (download_speech_model). Larger
    models recognise more languages and short phrases better but use more
    memory and time. Takes effect without a restart.

    **Requires an active admin session.**

    Args:
        model: A Whisper model, e.g. base, small, medium, large-v3-turbo.
        device: Optional: cpu, cuda or auto.
        compute_type: Optional: int8, float16, float32 and similar.
        tool_context: Injected by ADK.
        port: Override Admin Web port.
        host: Override Admin Web host.

    Returns:
        dict with the model in use and any advice.
    """
    blocked = _session_required(tool_context)
    if blocked:
        return blocked
    model = str(model or "").strip()
    if model not in _known_stt_models():
        return {"status": "error", "message": f"Unknown speech model '{model}'. Try base, small, medium or large-v3-turbo."}
    stt: Dict[str, Any] = {"model": model}
    if device is not None:
        device = str(device).strip().lower()
        if device not in STT_DEVICES:
            return {"status": "error", "message": "Device must be cpu, cuda or auto."}
        stt["device"] = device
    if compute_type is not None:
        compute_type = str(compute_type).strip()
        if compute_type not in STT_COMPUTE_TYPE_SUGGESTIONS:
            return {"status": "error", "message": f"Compute type must be one of {', '.join(STT_COMPUTE_TYPE_SUGGESTIONS)}."}
        stt["compute_type"] = compute_type

    data, result = _admin_config(tool_context, port, host)
    if data is None:
        return result
    language = ((((data.get("config") or {}).get("speech") or {}).get("stt")) or {}).get("language")
    model_used = effective_stt_model(model, language)
    status = _admin_api("GET", "/api/speech-models/status", tool_context=tool_context, port=port, host=host)
    installed = {
        str(item.get("model"))
        for item in ((status.get("data") or {}).get("models") or [])
        if isinstance(item, dict) and item.get("installed")
    }
    if not _failed(status) and model_used not in installed:
        return {
            "status": "error",
            "not_installed": model_used,
            "message": (f"'{model_used}' is not downloaded yet. Call download_speech_model('{model_used}'), wait "
                        "for get_speech_model_download_status() to finish, then set it again."),
        }
    saved = _save_config({"speech": {"stt": stt}}, tool_context, port, host)
    if _failed(saved):
        return saved
    note = "" if model_used == model else (
        f" '{model}' is English-only, so with these languages AutoYou uses '{model_used}'.")
    return {
        "status": "success",
        "model": model,
        "model_used": model_used,
        "message": f"Speech recognition now uses '{model_used}'.{note}",
        "advice": _model_advice(model_used, speech_languages(language)),
    }


def set_speech_output(provider: Optional[str] = None, voice: Optional[str] = None, language: Optional[str] = None,
                      rate: Optional[float] = None, tool_context: Optional[Any] = None, port: Optional[int] = None,
                      host: Optional[str] = None) -> Dict[str, Any]:
    """Change how AutoYou speaks: voice provider, voice, language and speed.

    Providers: auto, native (built-in voices F1-F5, M1-M5), system (this
    computer's voices), openai, azure, emotivoice, custom (a trained voice)
    or off. Never ask for or pass API keys: the owner adds them in Settings.
    Takes effect without a restart.

    **Requires an active admin session.**

    Args:
        provider: Optional voice provider.
        voice: Optional voice name for the provider in use.
        language: Optional language code for speech, or "auto".
        rate: Optional speed, 0.25 to 4.0 (1.0 is normal).
        tool_context: Injected by ADK.
        port: Override Admin Web port.
        host: Override Admin Web host.

    Returns:
        dict with the saved voice output settings.
    """
    blocked = _session_required(tool_context)
    if blocked:
        return blocked
    data, result = _admin_config(tool_context, port, host)
    if data is None:
        return result
    speech = ((data.get("config") or {}).get("speech")) or {}
    tts_now = speech.get("tts") if isinstance(speech.get("tts"), dict) else {}
    tts: Dict[str, Any] = {}
    chosen = str(provider or tts_now.get("provider") or "auto").strip().lower()
    if provider is not None:
        if chosen not in TTS_PROVIDERS:
            return {"status": "error", "message": f"Provider must be one of {', '.join(TTS_PROVIDERS)}."}
        tts["provider"] = chosen
    if voice is not None:
        voice = str(voice).strip()
        if chosen in {"auto", "native"}:
            if voice.upper() not in {f"{g}{n}" for g in "FM" for n in range(1, 6)}:
                return {"status": "error", "message": "Built-in voices are F1-F5 and M1-M5."}
            tts["native"] = {"voice": voice.upper()}
        elif chosen == "system":
            tts["system_voice"] = voice
        elif chosen == "openai":
            if voice.lower() not in OPENAI_TTS_VOICES:
                return {"status": "error", "message": f"OpenAI voices are {', '.join(OPENAI_TTS_VOICES)}."}
            tts["openai"] = {"voice": voice.lower()}
        elif chosen == "azure":
            tts["azure"] = {"voice": voice}
        elif chosen == "emotivoice":
            tts["emotivoice"] = {"speaker": voice}
        else:
            return {"status": "error", "message": f"The '{chosen}' provider has no voice to choose."}
    if language is not None:
        code = "" if str(language).strip().lower() in {"", "auto"} else speech_language(language)
        if str(language).strip() and str(language).strip().lower() != "auto" and not code:
            return {"status": "error", "message": "Use one language code, like en or ta, or auto."}
        tts["language"] = code
    if rate is not None:
        try:
            rate = float(rate)
        except (TypeError, ValueError):
            return {"status": "error", "message": "Rate must be a number from 0.25 to 4.0."}
        if not 0.25 <= rate <= 4.0:
            return {"status": "error", "message": "Rate must be from 0.25 to 4.0."}
        tts["rate"] = rate
    if not tts:
        return {"status": "error", "message": "Say what to change: provider, voice, language or rate."}
    saved = _save_config({"speech": {"tts": tts}}, tool_context, port, host)
    if _failed(saved):
        return saved
    key_note = ""
    if chosen == "openai" and not (tts_now.get("openai") or {}).get("api_key_configured"):
        key_note = " OpenAI voices need an API key; add it in Settings > Speech (never in chat)."
    if chosen == "azure" and not (tts_now.get("azure") or {}).get("speech_key_configured"):
        key_note = " Azure voices need a speech key; add it in Settings > Speech (never in chat)."
    return {"status": "success", "changed": sorted(tts), "message": "Voice output updated." + key_note}


# ─────────────────────────────────────────────────────────────────────────────
# Voice diagnostics
# ─────────────────────────────────────────────────────────────────────────────

def _sessions_db_path() -> Path:
    explicit = str(os.getenv("AUTOYOU_SESSION_DB_PATH", "") or "").strip()
    if explicit:
        return Path(explicit).expanduser()
    from session_utils import _default_sessions_db_path

    return Path(_default_sessions_db_path())


def _event_text(event_data: Any) -> Tuple[str, str]:
    try:
        event = json.loads(event_data) if isinstance(event_data, (str, bytes)) else dict(event_data or {})
    except (TypeError, ValueError):
        return "", ""
    content = event.get("content") if isinstance(event.get("content"), dict) else {}
    text = " ".join(str(part.get("text") or "") for part in content.get("parts") or [] if isinstance(part, dict))
    return str(event.get("author") or content.get("role") or ""), text.strip()


def _iso(timestamp: Any) -> str:
    try:
        if isinstance(timestamp, (int, float)):
            return datetime.fromtimestamp(float(timestamp), tz=timezone.utc).isoformat(timespec="seconds")
        return str(timestamp or "")[:19]
    except (OverflowError, OSError, ValueError):
        return str(timestamp or "")


# Writing systems that one language legitimately mixes are folded together.
_SCRIPT_FAMILY = {"HIRAGANA": "CJK", "KATAKANA": "CJK"}


def _writing_systems(text: str) -> List[str]:
    scripts = set()
    for char in str(text or ""):
        if char.isalpha():
            name = unicodedata.name(char, "")
            if name:
                word = name.split(" ", 1)[0]
                scripts.add(_SCRIPT_FAMILY.get(word, word))
    return sorted(scripts)


def _looks_misheard(scripts: List[str]) -> bool:
    """Two non-Latin writing systems in one short utterance (Tamil with Arabic
    letters) is a recognition error; Latin words inside another script are
    ordinary code-switching."""
    return len([script for script in scripts if script != "LATIN"]) > 1


def get_recent_voice_turns(limit: int = 10, tool_context: Optional[Any] = None) -> Dict[str, Any]:
    """The latest things said to AutoYou by voice (calls, voice notes), and the replies.

    Shows what speech recognition heard and which language the text looks
    like, to confirm a message arrived or to see why one was misunderstood.

    **Requires an active admin session** (these are private conversations).

    Args:
        limit: How many voice turns to return, newest first (1-30).
        tool_context: Injected by ADK.

    Returns:
        dict with ``turns``: time, heard text, text language, reply.
    """
    blocked = _session_required(tool_context)
    if blocked:
        return blocked
    limit = max(1, min(int(limit or 10), 30))
    path = _sessions_db_path()
    if not path.is_file():
        return {"status": "success", "turns": [], "message": "No conversations are stored on this server yet."}
    try:
        connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            rows = connection.execute(
                "SELECT session_id, timestamp, event_data FROM events WHERE event_data LIKE ? "
                "ORDER BY timestamp DESC LIMIT ?",
                (f"%{_VOICE_PREFIX}%", limit * 3),
            ).fetchall()
            turns: List[Dict[str, Any]] = []
            for session_id, timestamp, event_data in rows:
                author, text = _event_text(event_data)
                if author != "user" or not text.lower().startswith(_VOICE_PREFIX):
                    continue
                heard = text[len(_VOICE_PREFIX):].strip()
                reply = ""
                for (later,) in connection.execute(
                    "SELECT event_data FROM events WHERE session_id = ? AND timestamp > ? "
                    "ORDER BY timestamp LIMIT 8",
                    (session_id, timestamp),
                ):
                    later_author, later_text = _event_text(later)
                    if later_author == "user":
                        break
                    if later_text:
                        reply = later_text
                        break
                scripts = _writing_systems(heard)
                turn = {
                    "time_utc": _iso(timestamp),
                    "heard": heard[:400],
                    "text_language": detect_language(heard) or "unknown",
                    "writing_systems": scripts,
                    "reply": reply[:300],
                }
                if _looks_misheard(scripts):
                    turn["likely_misheard"] = True
                turns.append(turn)
                if len(turns) >= limit:
                    break
        finally:
            connection.close()
    except sqlite3.Error as exc:
        logger.warning("Could not read voice turns: %s", exc)
        return {"status": "error", "message": "The conversation store could not be read on this server."}
    result: Dict[str, Any] = {"status": "success", "turns": turns}
    if any(turn.get("likely_misheard") for turn in turns):
        result["note"] = (
            "Turns marked likely_misheard mix writing systems, so recognition guessed wrong there; "
            "do not call them working. Check the owner's speech languages and suggest a larger "
            "recognition model, or diagnose_speech_language on a saved clip."
        )
    return result


def _recording_index() -> Tuple[Optional[Path], List[Dict[str, Any]]]:
    from shared.secure_storage import load_secure_json
    from shared.voice_training_storage import get_voice_training_dir

    root = get_voice_training_dir()
    index = load_secure_json(root / "transcripts.json", default=[])
    return root, [entry for entry in (index if isinstance(index, list) else []) if isinstance(entry, dict)]


def diagnose_speech_language(recording_id: Optional[str] = None, tool_context: Optional[Any] = None,
                             port: Optional[int] = None, host: Optional[str] = None) -> Dict[str, Any]:
    """Explain how speech recognition judged the language of a recorded voice clip.

    Runs Whisper's language detection on a saved call clip (the latest one, or
    ``recording_id``) and shows its top guesses, the owner's languages and what
    AutoYou did. Needs voice capture enabled, which saves call clips locally.
    Loads the speech model in this process, so the first run takes a moment.

    **Requires an active admin session.**

    Args:
        recording_id: Optional clip id; omit for the most recent clip.
        tool_context: Injected by ADK.
        port: Override Admin Web port.
        host: Override Admin Web host.

    Returns:
        dict with ``top_guesses``, ``owner_languages``, ``outcome`` and ``advice``.
    """
    blocked = _session_required(tool_context)
    if blocked:
        return blocked
    data, result = _admin_config(tool_context, port, host)
    if data is None:
        return result
    speech = ((data.get("config") or {}).get("speech")) or {}
    stt = speech.get("stt") if isinstance(speech.get("stt"), dict) else {}
    try:
        root, entries = _recording_index()
    except Exception as exc:
        logger.warning("Could not read the voice capture index: %s", exc)
        return {"status": "error", "message": "The saved call clips could not be read."}
    if not entries:
        return {"status": "error", "message": (
            "No call clips are saved. Turn on voice capture (Settings > Speech > Voice training capture), "
            "make a short call, then try again.")}
    wanted = str(recording_id or "").strip()
    entry = (next((item for item in entries if str(item.get("id")) == wanted), None) if wanted
             else max(entries, key=lambda item: float(item.get("timestamp") or 0)))
    if entry is None:
        return {"status": "error", "message": f"No saved clip has id '{wanted}'."}
    filename = Path(str(entry.get("filename") or "")).name
    clip = root / "recordings" / filename
    if not filename or not clip.is_file():
        return {"status": "error", "message": "That clip's audio is no longer on disk."}

    from shared import voice_messaging
    from shared.secure_storage import materialize_secure_file

    model_name = str(stt.get("model") or "base")
    model = voice_messaging._get_whisper_model(
        effective_stt_model(model_name, stt.get("language")),
        str(stt.get("device") or "cpu"),
        str(stt.get("compute_type") or "int8"),
    )
    if model is None:
        return {"status": "error", "message": "The speech model is not available in this process."}
    try:
        with materialize_secure_file(clip) as readable:
            audio = voice_messaging._decode_16k(str(readable))
        detected, _confidence, probabilities = model.detect_language(audio)
    except Exception as exc:
        logger.warning("Language detection failed for %s: %s", filename, exc)
        return {"status": "error", "message": "Speech recognition could not analyse that clip."}

    ranked = sorted(((str(code), float(score)) for code, score in probabilities), key=lambda item: -item[1])
    rank = {code: index + 1 for index, (code, _score) in enumerate(ranked)}
    score = dict(ranked)
    owner = speech_languages(stt.get("language"))
    choice = owner_language_choice(detected, probabilities, owner)
    if not owner:
        outcome = f"Heard as {detected}. No owner languages are set, so any language is accepted."
    elif detected in owner:
        outcome = f"Heard as {detected}, one of the owner's languages."
    elif choice:
        outcome = f"Heard as {detected}, a close relative of {choice}; AutoYou transcribes it as {choice}."
    else:
        outcome = (f"Heard as {detected}, unrelated to the owner's languages; kept as heard, because forcing "
                   "a language the model barely heard invents fluent wrong text.")
    weak = [code for code in owner if code not in {detected, choice} and rank.get(code, 999) > 5]
    advice = ""
    if weak:
        advice = (f"The model barely heard {', '.join(weak)} in this clip (ranked "
                  f"{', '.join(str(rank.get(code, '-')) for code in weak)}). ")
        if model_name not in _STRONG_MULTILINGUAL_MODELS:
            advice += "A stronger model ('small' or 'large-v3-turbo') is the fix."
        else:
            advice += "Speaking a little longer gives detection more to work with."
    elif not owner:
        advice = "Set the owner's languages with set_speech_languages() to correct mix-ups between related languages."
    return {
        "status": "success",
        "recording_id": str(entry.get("id") or ""),
        "time_utc": _iso(entry.get("timestamp")),
        "seconds": (entry.get("quality") or {}).get("duration_seconds") if isinstance(entry.get("quality"), dict) else None,
        "heard": str(entry.get("text") or entry.get("transcript") or "")[:400],
        "model": model_name,
        "top_guesses": [{"language": code, "probability": round(value, 3)} for code, value in ranked[:5]],
        "owner_languages": [
            {"language": code, "rank": rank.get(code), "probability": round(score.get(code, 0.0), 3)} for code in owner
        ],
        "outcome": outcome,
        "advice": advice,
    }


# ─────────────────────────────────────────────────────────────────────────────
# AI provider and model
# ─────────────────────────────────────────────────────────────────────────────

def _provider_model(config: Dict[str, Any], provider: str) -> str:
    section, field = _AI_PROVIDER_MODEL_FIELD.get(provider, ("", ""))
    return str(((config.get(section) or {}).get(field)) or "").strip() if section else ""


def get_ai_provider_settings(tool_context: Optional[Any] = None, port: Optional[int] = None,
                             host: Optional[str] = None) -> Dict[str, Any]:
    """Which AI provider and model AutoYou uses to think, and which providers are available.

    Args:
        tool_context: Injected by ADK.
        port: Override Admin Web port.
        host: Override Admin Web host.

    Returns:
        dict with ``provider``, ``model``, ``coding_backend`` and ``providers``.
    """
    data, result = _admin_config(tool_context, port, host)
    if data is None:
        return result
    config = data.get("config") or {}
    provider = str((config.get("ai_provider") or {}).get("provider") or "ollama").strip().lower()
    status = data.get("status") if isinstance(data.get("status"), dict) else {}
    return {
        "status": "success",
        "provider": provider,
        "model": _provider_model(config, provider),
        "coding_backend": (config.get("ai_provider") or {}).get("coding_backend") or "auto",
        "openrouter_key_configured": bool((status.get("openrouter") or {}).get("api_key_configured")),
        "providers": list(AI_PROVIDERS),
        "note": "For local Ollama models use get_model_library() and select_model().",
    }


def set_ai_provider(provider: str, model: Optional[str] = None, tool_context: Optional[Any] = None,
                    port: Optional[int] = None, host: Optional[str] = None) -> Dict[str, Any]:
    """Switch the AI provider AutoYou thinks with, and optionally its model.

    Providers: ollama, ollama_gateway, openrouter, litellm, custom, google,
    odysseus, openclaw, hermes, pi, apple_intelligence. Keys and tokens are
    entered by the owner in Settings > AI, never through chat. AutoYou AI
    restarts about 45 seconds after the change, so say so in the reply; for a
    local Ollama model prefer select_model().

    **Requires an active admin session.**

    Args:
        provider: The provider to use.
        model: Optional model name for that provider.
        tool_context: Injected by ADK.
        port: Override Admin Web port.
        host: Override Admin Web host.

    Returns:
        dict with status and when AutoYou AI restarts.
    """
    blocked = _session_required(tool_context)
    if blocked:
        return blocked
    provider = str(provider or "").strip().lower()
    if provider not in AI_PROVIDERS:
        return {"status": "error", "message": f"Provider must be one of {', '.join(AI_PROVIDERS)}."}
    patch: Dict[str, Any] = {"ai_provider": {"provider": provider}}
    model = str(model or "").strip()
    if model:
        if provider == "apple_intelligence":
            return {"status": "error", "message": "Apple Intelligence has no model to choose."}
        if provider in {"ollama", "ollama_gateway"}:
            local = _admin_api("GET", "/api/model-library/local", tool_context=tool_context, port=port, host=host)
            if not _failed(local):
                payload = local.get("data")
                items = payload.get("models") if isinstance(payload, dict) else payload
                names = {str(item.get("name") or item.get("model") or "") for item in (items or []) if isinstance(item, dict)}
                if names and model not in names and f"{model}:latest" not in names:
                    return {"status": "error", "message": (
                        f"'{model}' is not downloaded. Use download_model('{model}') first, or pick one of: "
                        f"{', '.join(sorted(names)[:12])}.")}
        section, field = _AI_PROVIDER_MODEL_FIELD[provider]
        patch.setdefault(section, {})[field] = model
    saved = _save_config(patch, tool_context, port, host, defer_ai_restart=AI_PROVIDER_RESTART_DELAY_SECONDS)
    if _failed(saved):
        return saved
    return {
        "status": "success",
        "provider": provider,
        "model": model,
        "restart_in_seconds": AI_PROVIDER_RESTART_DELAY_SECONDS,
        "message": (f"Saved. AutoYou AI restarts in about {AI_PROVIDER_RESTART_DELAY_SECONDS} seconds to use "
                    f"{provider}{f' with {model}' if model else ''}, and is unavailable for about a minute."),
    }
