"""Authenticated chat envelopes for a device enrolled over its paired data channel."""
from __future__ import annotations

import base64
import json
import os
import re

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAX_PACKET_BYTES = 1024 * 1024
_ID = re.compile(r"[a-zA-Z0-9_-]{1,128}\Z")


def registration(payload: dict, *, owner_key: str, transport_id: str) -> dict:
    """The caller supplies authority from the established transport, never the payload."""
    if not owner_key.startswith("cloud:"):
        raise ValueError("Offline chat requires an owned Cloud Pair connection.")
    key_id, device_id = str(payload.get("key_id") or ""), str(payload.get("device_id") or "")
    if not _ID.fullmatch(key_id) or not _ID.fullmatch(device_id):
        raise ValueError("Invalid offline chat device.")
    key = base64.b64decode(str(payload.get("key") or ""), validate=True)
    if len(key) != 32:
        raise ValueError("Invalid offline chat key.")
    return {"key_id": key_id, "device_id": device_id, "key": base64.b64encode(key).decode(),
            "owner_key": owner_key, "transport_id": transport_id}


def seal(message, recipient: dict) -> dict:
    wire = json.loads(message.to_json())
    header, payload = wire["header"], wire["payload"]
    metadata = payload.get("metadata") or {}
    if (header.get("message_type") != "chat" or metadata.get("is_streaming") or metadata.get("is_progress")
            or metadata.get("is_transcription") or metadata.get("conversation_control")):
        raise ValueError("Only final chat messages can be delivered offline.")
    if metadata.get("canonical_owner_key") != recipient["owner_key"] or not metadata.get("conversation_session_id"):
        raise ValueError("Offline chat identity does not match the paired recipient.")
    message_id = str(metadata.get("original_message_id") or metadata.get("message_id") or header["message_id"])
    if not _ID.fullmatch(message_id):
        raise ValueError("Invalid chat message ID.")
    raw = json.dumps(wire, separators=(",", ":"), ensure_ascii=False, sort_keys=True).encode()
    if len(raw) > MAX_PACKET_BYTES:
        raise ValueError("Chat message exceeds the offline envelope limit.")
    key_id = recipient["key_id"]
    aad = f"AutoYou-offline-chat-v1|{key_id}|{message_id}".encode()
    nonce = os.urandom(12)
    encrypted = AESGCM(base64.b64decode(recipient["key"], validate=True)).encrypt(nonce, raw, aad)
    return {"key_id": key_id, "message_id": message_id,
            "ciphertext": base64.b64encode(nonce + encrypted).decode(), "device_id": recipient["device_id"]}
