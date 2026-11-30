# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.

"""A pretend autoyou-esp32 device for tests: pairing maths, audio and MCP.

It derives the pairing code its own way (from the certificate it was handed),
so the tests check the protocol rather than the server against itself.
"""

from __future__ import annotations

import hashlib
import secrets
from typing import Any, Dict, List

import numpy as np
from cryptography import x509
from cryptography.hazmat.primitives import serialization

MAC = "02:00:00:aa:bb:01"
CLIENT_ID = "11111111-2222-4333-8444-555555555555"
PAIR = "/autoyou/device/v1"


def ca_fingerprint(pem: str) -> bytes:
    certificate = x509.load_pem_x509_certificate(pem.encode("ascii"))
    return hashlib.sha256(certificate.public_bytes(serialization.Encoding.DER)).digest()


def device_code(ca_fp: bytes, mac: str, client_id: str, secret_hash: bytes, device_nonce: bytes,
                server_nonce: bytes) -> str:
    data = b"autoyou-device-pair-v1\0"
    for part in (ca_fp, mac.encode(), client_id.encode(), secret_hash, device_nonce, server_nonce):
        data += len(part).to_bytes(2, "big") + part
    return "%06d" % (int.from_bytes(hashlib.sha256(data).digest()[:8], "big") % 1000000)


class Pairing:
    """The device's half of pairing against the two listeners."""

    def __init__(self, mac: str = MAC, client_id: str = CLIENT_ID) -> None:
        self.mac = mac
        self.client_id = client_id
        self.secret = secrets.token_bytes(32)
        self.nonce = secrets.token_bytes(16)
        self.code = ""
        self.pair_id = ""
        self.ca_pem = ""

    @property
    def secret_hash(self) -> bytes:
        return hashlib.sha256(self.secret).digest()

    def begin(self, http: Any, *, swapped_ca: str = "") -> str:
        started = http.post(PAIR + "/pair/start", json={
            "device_id": self.mac, "client_id": self.client_id, "name": "Kitchen",
            "board": "sp-esp32-s3-1.54-muma", "firmware": "2.6.0", "secret_hash": self.secret_hash.hex(),
        })
        assert started.status_code == 200, started.text
        data = started.json()
        self.pair_id = data["pair_id"]
        self.ca_pem = swapped_ca or data["ca_pem"]
        revealed = http.post(PAIR + "/pair/reveal", json={"pair_id": self.pair_id, "device_nonce": self.nonce.hex()})
        assert revealed.status_code == 200, revealed.text
        server_nonce = bytes.fromhex(revealed.json()["server_nonce"])
        assert hashlib.sha256(server_nonce).hexdigest() == data["commit"]
        self.code = device_code(ca_fingerprint(self.ca_pem), self.mac, self.client_id, self.secret_hash,
                                self.nonce, server_nonce)
        return self.code

    def complete(self, https: Any):
        return https.post(PAIR + "/pair/complete", json={"pair_id": self.pair_id, "device_secret": self.secret.hex()})


def auth_headers(token: str, mac: str = MAC, client_id: str = CLIENT_ID) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Device-Id": mac, "Client-Id": client_id, "Protocol-Version": "1"}


def speech_pcm(seconds: float, rate: int = 16000) -> bytes:
    """A syllable-shaped tone, loud enough to count as speech."""
    t = np.arange(int(rate * seconds)) / rate
    envelope = 0.55 + 0.45 * np.sin(2 * np.pi * 3.5 * t)
    return (7000 * envelope * np.sin(2 * np.pi * 210 * t)).astype(np.int16).tobytes()


def quiet_pcm(seconds: float, rate: int = 16000) -> bytes:
    rng = np.random.default_rng(7)
    return rng.normal(0, 40, int(rate * seconds)).astype(np.int16).tobytes()


def opus_frames(pcm: bytes, rate: int = 16000) -> List[bytes]:
    from autoyou_agents.assistant_agent.device_link import audio

    encoder = audio.OpusEncoder(rate, bit_rate=24000)
    return encoder.encode(pcm) + encoder.flush()


class DeviceTools:
    """The device's MCP server, answering like upstream firmware."""

    TOOLS = [
        {"name": "self.get_device_status", "description": "Status", "inputSchema": {"type": "object"}},
        {"name": "self.audio_speaker.set_volume", "description": "Volume", "inputSchema": {"type": "object"}},
        {"name": "self.screen.set_brightness", "description": "Brightness", "inputSchema": {"type": "object"}},
        {"name": "self.screen.set_robot_view", "description": "Assistant view", "inputSchema": {"type": "object"}},
    ]

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    def answer(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        method = payload["method"]
        if method == "initialize":
            result: Any = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                           "serverInfo": {"name": "sp-esp32-s3-1.54-muma", "version": "2.6.0"}}
        elif method == "tools/list":
            cursor = payload.get("params", {}).get("cursor")
            result = ({"tools": self.TOOLS[:2], "nextCursor": "self.screen.set_brightness"}
                      if not cursor else {"tools": self.TOOLS[2:]})
        elif method == "tools/call":
            self.calls.append(payload["params"])
            result = {"content": [{"type": "text", "text": "true"}], "isError": False}
        else:
            return {"jsonrpc": "2.0", "id": payload["id"], "error": {"code": -32601, "message": "no"}}
        return {"jsonrpc": "2.0", "id": payload["id"], "result": result}
