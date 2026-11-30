# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""XiaoZhi WebSocket messages, and turning a chat reply into something to say."""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import json
import re
import struct
import unicodedata
from typing import Any, Dict, List, Optional

from .audio import DOWNLINK_RATE, FRAME_MS, MAX_OPUS_PACKET_BYTES

MAX_SPOKEN_CHARS = 900
MAX_SENTENCE_CHARS = 180
MAX_TEXT_MESSAGE_BYTES = 64 * 1024

_STOP_PHRASES = frozenset({
    "stop", "stop it", "goodbye", "good bye", "bye", "bye bye", "that s all", "thats all", "that is all",
    "never mind", "nevermind", "cancel", "be quiet", "go to sleep", "see you", "see you later",
})


def server_hello(session_id: str) -> Dict[str, Any]:
    return {
        "type": "hello",
        "transport": "websocket",
        "session_id": session_id,
        "audio_params": {
            "format": "opus",
            "sample_rate": DOWNLINK_RATE,
            "channels": 1,
            "frame_duration": FRAME_MS,
        },
    }


def message(kind: str, session_id: str, **fields: Any) -> Dict[str, Any]:
    return {"session_id": session_id, "type": kind, **fields}


def parse_text(raw: str) -> Optional[Dict[str, Any]]:
    if len(raw) > MAX_TEXT_MESSAGE_BYTES:
        return None
    try:
        payload = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("type"), str):
        return None
    return payload


def opus_payload(data: bytes, version: int) -> bytes:
    """The Opus packet inside one binary frame (framing versions 1, 2 and 3)."""
    if version == 2:
        if len(data) < 16:
            return b""
        _version, kind, _reserved, _timestamp, size = struct.unpack(">HHIII", data[:16])
        body = data[16:16 + size]
        return body if kind == 0 and len(body) == size and size <= MAX_OPUS_PACKET_BYTES else b""
    if version == 3:
        if len(data) < 4:
            return b""
        kind, _reserved, size = struct.unpack(">BBH", data[:4])
        body = data[4:4 + size]
        return body if kind == 0 and len(body) == size and size <= MAX_OPUS_PACKET_BYTES else b""
    return data if len(data) <= MAX_OPUS_PACKET_BYTES else b""


def wrap_opus(packet: bytes, version: int, timestamp_ms: int = 0) -> bytes:
    if version == 2:
        return struct.pack(">HHIII", 2, 0, 0, timestamp_ms & 0xFFFFFFFF, len(packet)) + packet
    if version == 3:
        return struct.pack(">BBH", 0, 0, len(packet)) + packet
    return packet


def is_stop_phrase(text: str) -> bool:
    words = " ".join(re.sub(r"[^a-z ]+", " ", str(text or "").lower()).split())
    return words in _STOP_PHRASES


# -- speaking a reply -----------------------------------------------------------

_CODE_BLOCK_RE = re.compile(r"```.*?(```|$)", re.DOTALL)
_LINK_RE = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_URL_RE = re.compile(r"https?://\S+")
_MARKUP_RE = re.compile(r"(\*\*|__|\*|`|~~)")
_LINE_PREFIX_RE = re.compile(r"^\s*(#{1,6}\s+|>\s*|[-*+]\s+|\d+[.)]\s+)", re.MULTILINE)
_SENTENCE_RE = re.compile(r"[^.!?;。！？；\n]+(?:[.!?;。！？；]+[\"')\]]*|\n|$)")


def speakable(text: str) -> str:
    """The reply without markup, code, links or pictures a speaker cannot say."""
    value = _CODE_BLOCK_RE.sub(" I put the code in the chat. ", str(text or ""))
    value = _LINK_RE.sub(r"\1", value)
    value = _URL_RE.sub("a link", value)
    value = _LINE_PREFIX_RE.sub("", value)
    value = _MARKUP_RE.sub("", value)
    value = "".join(
        ch for ch in value
        if ch == "\n" or (unicodedata.category(ch) not in {"So", "Sk", "Cs", "Co", "Cn"} and ch not in "‍️")
    )
    value = re.sub(r"[ \t|]+", " ", value)
    return re.sub(r"\s*\n\s*", "\n", value).strip()


def _split_long(sentence: str) -> List[str]:
    parts: List[str] = []
    while len(sentence) > MAX_SENTENCE_CHARS:
        cut = max(sentence.rfind(mark, 0, MAX_SENTENCE_CHARS) for mark in (", ", "，", ": ", " - "))
        if cut < MAX_SENTENCE_CHARS // 3:
            cut = sentence.rfind(" ", 0, MAX_SENTENCE_CHARS)
        if cut <= 0:
            cut = MAX_SENTENCE_CHARS - 1
        parts.append(sentence[: cut + 1].strip())
        sentence = sentence[cut + 1:].strip()
    if sentence:
        parts.append(sentence)
    return parts


def sentences(text: str) -> List[str]:
    """Short stretches to synthesize and show one at a time."""
    spoken = speakable(text)
    if len(spoken) > MAX_SPOKEN_CHARS:
        cut = max(spoken.rfind(mark, 0, MAX_SPOKEN_CHARS) for mark in (". ", "! ", "? ", "\n"))
        spoken = spoken[: cut + 1 if cut > 0 else MAX_SPOKEN_CHARS].rstrip() + " The rest is in the chat."
    result: List[str] = []
    for match in _SENTENCE_RE.finditer(spoken):
        piece = match.group(0).strip()
        if not piece or not any(ch.isalnum() for ch in piece):
            continue
        # "3.5" or "e.g." must not become their own sentence.
        if result and (len(result[-1]) < 12 or (piece[0].isdigit() and result[-1][-2:-1].isdigit())):
            glue = "" if piece[0].isdigit() and result[-1].endswith(".") else " "
            result[-1] = result[-1] + glue + piece
            continue
        result.append(piece)
    return [part for sentence in result for part in _split_long(sentence)]


def emotion_for(text: str) -> str:
    lowered = str(text or "").lower()
    if re.search(r"\b(sorry|unfortunately|couldn't|could not|can't|cannot|failed|isn't|not available)\b", lowered):
        return "sad"
    if re.search(r"\b(haha|funny|joke)\b", lowered):
        return "laughing"
    if re.search(r"\b(congratulations|great|awesome|excellent|wonderful|happy)\b", lowered) or "!" in lowered:
        return "happy"
    if lowered.rstrip().endswith("?"):
        return "thinking"
    return "neutral"
