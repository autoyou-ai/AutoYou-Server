# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
"""Language handling around speech: the owner's languages, transcript cleanup,
reply-language detection and language-aware system voice selection."""

from __future__ import annotations

import logging
import re
import threading
import unicodedata
from typing import Any, Iterable, Optional

from shared.speech_config import speech_language, speech_languages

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


def primary_language(value: Any) -> str:
    """The first language the owner listed ("en, ta" -> "en"), or ""."""
    return next(iter(speech_languages(value)), "")


# Languages Whisper confuses with one another because they share sounds and
# vocabulary. Its guess is only ever exchanged within one of these groups.
_RELATED_LANGUAGES = (
    {"ta", "ml", "te", "kn"},
    {"hi", "ur", "mr", "ne", "sa", "pa", "gu", "bn", "as", "sd"},
    {"es", "pt", "gl", "ca", "it", "fr", "ro", "oc", "la"},
    {"en", "de", "nl", "af", "lb"},
    {"da", "no", "nn", "sv", "is", "fo"},
    {"sr", "hr", "bs", "sl", "mk", "bg"},
    {"ru", "uk", "be"},
    {"pl", "cs", "sk"},
    {"ms", "id", "jw", "su", "tl", "mg"},
    {"tr", "az", "kk", "uz", "tk", "tt", "ba"},
    {"fa", "ps", "tg"},
    {"zh", "yue"},
    {"lt", "lv"},
    {"fi", "et"},
    {"th", "lo"},
    {"cy", "br"},
)


def owner_language_choice(detected: str, probabilities: Iterable[tuple[str, float]], languages: Any) -> Optional[str]:
    """The owner's language to transcribe in when the recognizer guessed a close relative of it.

    ``probabilities`` is the recognizer's language-ID distribution. With two or
    more owner languages listed, a guess outside them that belongs to the same
    close family as a listed language (Malayalam for Tamil, Urdu for Hindi,
    Portuguese for Spanish) is replaced by the most likely such language. An
    unrelated guess is left alone: on a short clip it means the recognizer did
    not understand, and forcing a language then invents fluent wrong text.
    Returns None when nothing should change.
    """
    owner = speech_languages(languages)
    detected = str(detected or "")
    if len(owner) < 2 or not detected or detected in owner:
        return None
    family = next((group for group in _RELATED_LANGUAGES if detected in group), set())
    candidates = [code for code in owner if code in family]
    if not candidates:
        return None
    scores = {str(code): float(score) for code, score in probabilities or ()}
    return max(candidates, key=lambda code: scores.get(code, -1.0))


def _token_key(word: str) -> str:
    return "".join(char for char in word.casefold() if not unicodedata.category(char).startswith("P"))


# A short letter run repeated four or more times inside one unspaced word.
_UNSPACED_LOOP = re.compile(r"(\S{2,16}?)\1{3,}")


def collapse_repeats(text: str, *, min_repeats: int = 4, max_words: int = 8) -> str:
    """Remove a recognizer's repetition loop ("x x x x x" -> "x") in any script.

    Whisper sometimes repeats a phrase until the segment ends. A word or a run
    of up to ``max_words`` words repeated ``min_repeats`` or more times in a row
    keeps one copy, compared without case or punctuation. Unspaced scripts
    are handled per letter run; numbers are left alone.
    """
    text = str(text or "")
    words = text.split()
    if len(words) >= min_repeats:
        keys = [_token_key(word) for word in words]
        kept: list[str] = []
        index = 0
        changed = False
        while index < len(words):
            loop = 0
            for size in range(1, max_words + 1):
                if index + size * min_repeats > len(words):
                    break
                unit = keys[index:index + size]
                if not any(unit):
                    continue
                count = 1
                while keys[index + count * size:index + (count + 1) * size] == unit:
                    count += 1
                if count >= min_repeats:
                    loop = size
                    break
            if loop:
                kept.extend(words[index:index + loop])
                index += count * loop
                changed = True
            else:
                kept.append(words[index])
                index += 1
        if changed:
            text = " ".join(kept)
    return _UNSPACED_LOOP.sub(
        lambda match: match.group(1) if any(char.isalpha() for char in match.group(1)) else match.group(0),
        text,
    )


def detect_language(text: str, hint: str = "") -> str:
    """Detect the reply, using a hint only when a short reply is ambiguous."""
    text = str(text or "").strip()
    hint = primary_language(hint)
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
    hint = primary_language(hint)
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
