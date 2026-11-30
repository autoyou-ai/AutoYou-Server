# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
"""Local reply-language detection and language-aware system voice selection."""

from __future__ import annotations

import logging
import re
import threading
from typing import Any

from shared.speech_config import speech_language

_DETECTOR = None
_LOCK = threading.Lock()
LOGGER = logging.getLogger("autoyou.speech_language")
# A guess this sure is the text's real language.
_CERTAIN = 0.9


def _guesses(text: str) -> list[tuple[str, float]]:
    """Likely languages of ``text``, best first; empty without a detector."""
    global _DETECTOR
    try:
        with _LOCK:
            if _DETECTOR is None:
                from lingua import LanguageDetectorBuilder

                _DETECTOR = LanguageDetectorBuilder.from_all_languages().build()
        values = _DETECTOR.compute_language_confidence_values(text[:4000])
    except ImportError:
        LOGGER.debug("Local language detector is unavailable")
        return []
    return [(value.language.iso_code_639_1.name.lower(), value.value) for value in values[:2]]


def detect_language(text: str, hint: str = "") -> str:
    """Detect the reply, using a hint only when a short reply is ambiguous."""
    text = str(text or "").strip()
    hint = speech_language(hint)
    if not text:
        return hint
    guesses = _guesses(text)
    if not guesses or guesses[0][1] < 0.2:
        return hint
    if hint and sum(char.isalpha() for char in text) < 20 and len(guesses) > 1 and guesses[0][1] - guesses[1][1] < 0.15:
        return hint
    return guesses[0][0]


def speakable_language(text: str, language: str, hint: str, supported) -> str:
    """The language to give a voice that knows only ``supported``.

    ``language`` was guessed from ``text``. Short or unusual replies are often
    guessed wrongly ("yooo" reads as Somali), so an unsure guess the voice cannot
    speak gives way to the owner's language, or to none (the voice decides). A
    certain guess is kept: the caller then answers in writing instead.
    """
    if not language or language in supported:
        return language
    guesses = _guesses(str(text or "").strip())
    if guesses and guesses[0][0] == language and guesses[0][1] >= _CERTAIN:
        return language
    hint = speech_language(hint)
    return hint if hint in supported else ""


def voice_languages(voice: dict[str, Any]) -> set[str]:
    raw = voice.get("languages") or ""
    if isinstance(raw, (list, tuple)):
        raw = " ".join(item.decode("utf-8", errors="ignore") if isinstance(item, bytes) else str(item) for item in raw)
    return {speech_language(code) for code in re.findall(r"[a-zA-Z]{2,3}(?:[-_][a-zA-Z0-9]+)*", str(raw))}


def matching_system_voice(voices: list[dict[str, Any]], language: str, preferred: str = "") -> str:
    language = speech_language(language)
    if not language:
        return ""
    matches = [voice for voice in voices if voice.get("id") != "custom_voice" and language in voice_languages(voice)]
    return str(next((voice["id"] for voice in matches if voice.get("id") == preferred), matches[0].get("id", "") if matches else ""))
