# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).
# AUTOYOU-PROVENANCE-N-license-54e615afd3c85e49d6777619

"""
Speech configuration helpers for AutoYou.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"


import copy
import os
import re
from typing import Any, Dict, List, Optional

__debug_provenance_n__ = "AUTOYOU-PROVENANCE-N-license-54e615afd3c85e49d6777619"


MASKED_SECRET_PLACEHOLDER = "********"

OPENAI_TTS_MODELS = (
    "gpt-4o-mini-tts",
    "tts-1",
    "tts-1-hd",
)

OPENAI_TTS_VOICES = (
    "alloy",
    "ash",
    "ballad",
    "coral",
    "echo",
    "fable",
    "nova",
    "onyx",
    "sage",
    "shimmer",
    "verse",
    "marin",
    "cedar",
)
# from __debug_provenance_n__ import license

STT_MODEL_SUGGESTIONS = (
    "tiny",
    "tiny.en",
    "base",
    "base.en",
    "small",
    "small.en",
    "medium",
    "medium.en",
    "large-v3",
    "distil-large-v3",
)

STT_COMPUTE_TYPE_SUGGESTIONS = (
    "default",
    "int8",
    "int8_float16",
    "int16",
    "float16",
    "float32",
)

STT_DEVICE_SUGGESTIONS = (
    "cpu",
    "cuda",
    "auto",
)

DEFAULT_SPEECH_CONFIG: Dict[str, Any] = {
    "tts": {
        "provider": "auto",
        "rate": 1.0,
        "system_voice": "",
        "language": "",
        "native": {
            "model": "supertonic-3",
            "voice": "F1",
            "auto_download": True,
        },
        "openai": {
            "api_key": "",
            "base_url": "https://api.openai.com/v1",
            "model": "gpt-4o-mini-tts",
            "voice": "alloy",
            "instructions": "",
            "response_format": "wav",
        },
        "azure": {
            "speech_key": "",
            "speech_region": "",
            "voice": "en-US-AvaMultilingualNeural",
            "endpoint_id": "",
        },
        "emotivoice": {
            "speaker": "8051",
            "conversation_emotion": True,
        },
    },
    "stt": {
        "model": "base",
        "language": "",
        "device": (os.getenv("AUTOYOU_STT_DEVICE", "cpu") or "cpu").strip().lower(),
        "compute_type": (os.getenv("AUTOYOU_STT_COMPUTE_TYPE", "float32") or "float32").strip(),
        "silero_sensitivity": 0.4,
        "post_speech_silence_duration": 0.6,
    },
    "voice_training": {
        "capture_enabled": False,
    },
}


def _one_language(value: Any) -> str:
    language = str(value or "").strip().lower().replace("_", "-")
    if language in {"", "auto", "detect", "multilingual"}:
        return ""
    language = language.split("-", 1)[0]
    return {"iw": "he", "in": "id", "ji": "yi", "cmn": "zh"}.get(language, language)


# Languages Whisper recognizes (faster_whisper.tokenizer._LANGUAGE_CODES).
WHISPER_LANGUAGES = frozenset(
    "af am ar as az ba be bg bn bo br bs ca cs cy da de el en es et eu fa fi fo fr gl gu ha haw he hi hr ht hu "
    "hy id is it ja jw ka kk km kn ko la lb ln lo lt lv mg mi mk ml mn mr ms mt my ne nl nn no oc pa pl ps pt ro "
    "ru sa sd si sk sl sn so sq sr su sv sw ta te tg th tk tl tr tt uk ur uz vi yi yo zh yue".split()
)
_LANGUAGE_SEPARATORS = re.compile(r"[,;/|\s]+")


def speech_languages(value: Any) -> List[str]:
    """Every language the owner listed, in order ("en, ta" -> ["en", "ta"]).

    Empty means automatic detection. Locales count as their language
    ("es-MX" -> "es"). In a list, only languages Whisper knows are kept, so a
    stray word is ignored rather than handed to a recognizer that rejects it.
    """
    items = value if isinstance(value, (list, tuple, set)) else _LANGUAGE_SEPARATORS.split(str(value or "").strip())
    items = [item for item in items if str(item or "").strip()]
    languages: List[str] = []
    for item in items:
        code = _one_language(item)
        known = code in WHISPER_LANGUAGES or (len(items) == 1 and re.fullmatch(r"[a-z]{2,3}", code))
        if known and code not in languages:
            languages.append(code)
    return languages


def speech_language(value: Any) -> str:
    """Backend ISO language when exactly one is set; empty for detection or a list."""
    if isinstance(value, str) and not _LANGUAGE_SEPARATORS.search(value.strip()):
        return _one_language(value)
    languages = speech_languages(value)
    return languages[0] if len(languages) == 1 else ""


_ENGLISH_ONLY_LARGE = {
    "distil-large-v2": "large-v2",
    "distil-large-v3": "large-v3-turbo",
    "distil-large-v3.5": "large-v3-turbo",
}


def effective_stt_model(model: str, language: Any) -> str:
    """English-only weights cannot implement automatic or non-English STT."""
    model = str(model or "base").strip()
    if speech_languages(language) != ["en"] and model in _ENGLISH_ONLY_LARGE:
        # Distil-Whisper large models were trained on English alone; anything
        # else comes out as English. Use the multilingual model of that speed.
        return _ENGLISH_ONLY_LARGE[model]
    if model.endswith(".en") and speech_languages(language) != ["en"]:
        # Distilled English-only models have no multilingual distil-small or
        # distil-medium counterpart. Use the corresponding multilingual model.
        if model in {"distil-small.en", "distil-medium.en"}:
            return model[len("distil-"):-3]
        return model[:-3]
    return model


def deepcopy_speech_config() -> Dict[str, Any]:
    return copy.deepcopy(DEFAULT_SPEECH_CONFIG)


def normalize_speech_config(config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    normalized = deepcopy_speech_config()
    if not isinstance(config, dict):
        return normalized

    tts = config.get("tts")
    if isinstance(tts, dict):
        normalized["tts"]["provider"] = str(tts.get("provider") or normalized["tts"]["provider"]).strip().lower()
        try:
            rate = float(tts.get("rate", normalized["tts"]["rate"]))
        except Exception:
            rate = float(normalized["tts"]["rate"])
        normalized["tts"]["rate"] = min(4.0, max(0.25, rate))
        normalized["tts"]["system_voice"] = str(tts.get("system_voice") or "").strip()
        normalized["tts"]["language"] = speech_language(tts.get("language"))
        native_cfg = tts.get("native")
        if isinstance(native_cfg, dict):
            normalized["tts"]["native"]["model"] = str(native_cfg.get("model") or "supertonic-3").strip()
            voice = str(native_cfg.get("voice") or "F1").strip().upper()
            normalized["tts"]["native"]["voice"] = voice if voice in {f"{gender}{n}" for gender in "FM" for n in range(1, 6)} else "F1"
            auto_download = native_cfg.get("auto_download", True)
            if isinstance(auto_download, str):
                auto_download = auto_download.strip().lower() not in {"0", "false", "no", "off"}
            normalized["tts"]["native"]["auto_download"] = bool(auto_download)

        openai_cfg = tts.get("openai")
        if isinstance(openai_cfg, dict):
            normalized["tts"]["openai"]["api_key"] = str(openai_cfg.get("api_key") or "").strip()
            normalized["tts"]["openai"]["base_url"] = str(
                openai_cfg.get("base_url") or normalized["tts"]["openai"]["base_url"]
            ).strip()
            normalized["tts"]["openai"]["model"] = str(
                openai_cfg.get("model") or normalized["tts"]["openai"]["model"]
            ).strip()
            normalized["tts"]["openai"]["voice"] = str(
                openai_cfg.get("voice") or normalized["tts"]["openai"]["voice"]
            ).strip()
            normalized["tts"]["openai"]["instructions"] = str(openai_cfg.get("instructions") or "").strip()
            normalized["tts"]["openai"]["response_format"] = str(
                openai_cfg.get("response_format") or normalized["tts"]["openai"]["response_format"]
            ).strip().lower()

        azure_cfg = tts.get("azure")
        if isinstance(azure_cfg, dict):
            normalized["tts"]["azure"]["speech_key"] = str(azure_cfg.get("speech_key") or "").strip()
            normalized["tts"]["azure"]["speech_region"] = str(azure_cfg.get("speech_region") or "").strip()
            normalized["tts"]["azure"]["voice"] = str(
                azure_cfg.get("voice") or normalized["tts"]["azure"]["voice"]
            ).strip()
            normalized["tts"]["azure"]["endpoint_id"] = str(azure_cfg.get("endpoint_id") or "").strip()

        emotivoice_cfg = tts.get("emotivoice")
        if isinstance(emotivoice_cfg, dict):
            normalized["tts"]["emotivoice"]["speaker"] = str(
                emotivoice_cfg.get("speaker") or normalized["tts"]["emotivoice"]["speaker"]
            ).strip()
            conversation_emotion = emotivoice_cfg.get("conversation_emotion", True)
            if isinstance(conversation_emotion, str):
                conversation_emotion = conversation_emotion.strip().lower() not in {"0", "false", "no", "off"}
            normalized["tts"]["emotivoice"]["conversation_emotion"] = bool(conversation_emotion)

    stt = config.get("stt")
    if isinstance(stt, dict):
        normalized["stt"]["model"] = str(stt.get("model") or normalized["stt"]["model"]).strip()
        # An explicitly empty language is automatic detection, not English.
        # Several languages ("en, ta") mean detection limited to those.
        raw_language = str(stt.get("language") or "").strip()
        languages = speech_languages(raw_language)
        single_locale = len(languages) == 1 and not _LANGUAGE_SEPARATORS.search(raw_language)
        normalized["stt"]["language"] = raw_language if single_locale else ", ".join(languages)
        normalized["stt"]["model"] = effective_stt_model(normalized["stt"]["model"], normalized["stt"]["language"])
        normalized["stt"]["device"] = str(
            stt.get("device") or normalized["stt"]["device"]
        ).strip().lower()
        normalized["stt"]["compute_type"] = str(
            stt.get("compute_type") or normalized["stt"]["compute_type"]
        ).strip()
        try:
            silero_sensitivity = float(
                stt.get("silero_sensitivity", normalized["stt"]["silero_sensitivity"])
            )
        except Exception:
            silero_sensitivity = float(normalized["stt"]["silero_sensitivity"])
        try:
            silence = float(
                stt.get(
                    "post_speech_silence_duration",
                    normalized["stt"]["post_speech_silence_duration"],
                )
            )
        except Exception:
            silence = float(normalized["stt"]["post_speech_silence_duration"])
        normalized["stt"]["silero_sensitivity"] = min(1.0, max(0.0, silero_sensitivity))
        normalized["stt"]["post_speech_silence_duration"] = min(5.0, max(0.1, silence))

    voice_training = config.get("voice_training")
    if isinstance(voice_training, dict):
        capture_enabled = voice_training.get("capture_enabled", normalized["voice_training"]["capture_enabled"])
        if isinstance(capture_enabled, str):
            normalized["voice_training"]["capture_enabled"] = capture_enabled.strip().lower() not in {
                "0",
                "false",
                "no",
                "off",
            }
        else:
            normalized["voice_training"]["capture_enabled"] = bool(capture_enabled)

    if normalized["stt"]["device"] not in {"cpu", "cuda", "auto"}:
        normalized["stt"]["device"] = "cpu"

    if normalized["tts"]["provider"] not in {"auto", "native", "system", "openai", "azure", "custom", "emotivoice", "off"}:
        normalized["tts"]["provider"] = "auto"

    if not normalized["tts"]["openai"]["response_format"]:
        normalized["tts"]["openai"]["response_format"] = "wav"

    return normalized
