# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Local checks for incoming speech. Only a final transcript may start a turn."""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

from shared.speech_language import collapse_repeats

_SOUND = re.compile(
    r"[\[(<]\s*(?:blank[ _]audio|silence|no (?:audio|speech)|inaudible|music(?: playing)?|"
    r"background (?:noise|music)|noise|cough(?:ing)?|breath(?:ing)?|applause|laughter|"
    r"unintelligible|static|sound|sighs?|foreign language)\s*[\])>]", re.I,
)
_FILLERS = {"ah", "ahem", "hmm", "hm", "mm", "mmm", "uh", "um", "erm", "huh", "uh huh", "mm hmm"}
_ACKS = {"you", "ok", "okay", "right", "good", "fine", "thanks", "thank you", "uh huh",
         "yes", "yep", "yeah", "oh", "oh okay", "all right", "i see", "sounds good",
         "okay okay", "thank you very much", "thanks for watching", "thank you for watching",
         "yeah i know", "i don t know", "you re welcome", "bye bye"}
_STOP = {"stop", "wait", "pause", "cancel", "quiet", "hold on", "stop talking", "stop speaking",
         "one moment", "be quiet", "please stop", "please wait", "please pause", "hang on",
         "basta", "para", "espera", "arrete", "arr\u00eate", "stopp", "warte", "ferma", "pare",
         "\u505c", "\u505c\u4e00\u4e0b", "\u7b49\u7b49", "\u3084\u3081\u3066", "\uc815\uc9c0",
         "\u0930\u0941\u0915\u094b", "\u0ba8\u0bbf\u0bb1\u0bc1\u0ba4\u0bcd\u0ba4\u0bc1"}
_DIRECT = {"no", "actually", "instead", "repeat", "continue", "explain", "show", "tell", "open",
           "start", "play", "read", "list", "find", "search", "why", "how", "what", "when", "where",
           "which", "who", "can", "could", "would", "please", "autoyou", "check", "create",
           "change", "go", "send", "run", "build", "write", "make", "help", "summarize",
           "skip", "restart", "speak", "slower", "faster", "rewind", "sorry", "switch", "use"}


def speech_key(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).casefold()
    return " ".join("".join(c if c.isalnum() or unicodedata.category(c).startswith("M")
                            else " " for c in folded).split())


def clean_transcript(text: str) -> str:
    text = _SOUND.sub(" ", str(text or ""))
    text = collapse_repeats(" ".join(text.split())).strip()
    key = speech_key(text)
    if not key or key in _FILLERS or key in {"blank audio", "music playing"}:
        return ""
    return text


def has_speech_signal(samples) -> bool:
    """Reject silence, DC and isolated clicks in the 16 kHz final recording.

    Backends without raw samples have already run their own voice detector.
    Work on bounded blocks so a long WUIFT recording needs no second full copy.
    """
    if samples is None:
        return True
    import numpy as np

    if isinstance(samples, (bytes, bytearray, memoryview)):
        samples = np.frombuffer(samples, dtype="<i2", count=len(samples) // 2)
    samples = np.asarray(samples).reshape(-1)
    threshold = 0.0025 * (32768 if samples.dtype.kind in "iu" else 1)
    active = 0
    for offset in range(0, len(samples), 16000):
        block = samples[offset:offset + 16000]
        if len(block) < 320:
            break
        frames = block[:len(block) // 320 * 320].reshape(-1, 320)
        levels = frames.std(axis=1)
        # Constant fan or line noise can be far above the absolute floor.
        # Count sustained changes above the background in each second.
        floor = max(threshold, 1.8 * float(np.percentile(levels, 10)))
        active += int(np.count_nonzero(levels >= floor))
        if active >= 7:
            return True
    return False


def interruption(key: str, reply: str) -> str:
    """Classify normalized incoming speech while a reply is audible."""
    if not key or key in _ACKS or key in _FILLERS:
        return "ignore"
    if key in _STOP:
        return "stop"
    if reply and f" {key} " in f" {reply} ":
        return "ignore"
    words = key.split()
    if len(words) >= 4 and reply:
        # Allow one misheard word in a short excerpt of the speaker's own audio.
        spoken = reply.split()
        if len(words) <= 80 and len(spoken) >= len(words) - 1:
            matches = SequenceMatcher(None, words, spoken, autojunk=False).get_matching_blocks()
            if sum(m.size for m in matches) >= 0.8 * len(words) and max(m.size for m in matches) >= 3:
                return "ignore"
    if words[0] in _DIRECT or words[0] in _STOP or len(words) >= 5:
        return "turn"
    if key.startswith(("i meant ", "i said ", "i need ", "i want ", "let me ", "auto you ")):
        return "turn"
    if len(words) >= 3 and not key.isascii():
        return "turn"
    # An utterance in a language without spaces may consist of just one token.
    if len(key) >= 3 and any("\u3040" <= char <= "\u9fff" or "\u0e00" <= char <= "\u0e7f" for char in key):
        return "turn"
    return "ignore"
