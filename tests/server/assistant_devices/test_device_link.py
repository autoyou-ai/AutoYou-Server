# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.

"""The Assistant agent's device service: pairing, access, voice and control."""

from __future__ import annotations

import asyncio
import base64
import datetime
import json
import socket
import ssl
import struct
import threading
import time
from types import SimpleNamespace
from typing import Any, Dict, List
from urllib.parse import urlsplit

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from autoyou_agents.assistant_agent import assistant_tool
from autoyou_agents.assistant_agent.device_link import audio, firmware, protocol, settings as device_settings
from autoyou_agents.assistant_agent.device_link.pairing import PairingManager, derive_code
from autoyou_agents.assistant_agent.device_link.service import DeviceService
from autoyou_agents.assistant_agent.device_link.session import VoiceSession
from autoyou_agents.assistant_agent.device_link.turns import AssistantBackend
from autoyou_agents.assistant_agent.device_link.web import client_allowed, create_pairing_app, create_secure_app
from tests.support import speaker_device as sim

HTTP = sim.PAIR


class FakeBackend:
    """Speech and the model replaced; arbitration and settings observable."""

    def __init__(self) -> None:
        self.enabled = True
        self.follow_up = True
        self.transcripts: List[str] = []
        self.asked: List[Dict[str, Any]] = []
        self.reply = "It is nine o'clock. Anything else?"
        self.accept_wake = True
        self.heard: List[int] = []
        self.hint_attempts = 0
        self.hinted_transcript = ""
        self.wake_prefix_result = None
        self.wake_prefix_inputs = []
        self.spoken: List[str] = []
        self.confirm = "both"
        self.revision = "rev-1"

    def server_name(self) -> str:
        return "Test AutoYou"

    def settings(self) -> Dict[str, Any]:
        return {"enabled": self.enabled, "follow_up": self.follow_up, "listen_seconds": 3,
                "wake_phrase": "hey autoyou"}

    def warm_up(self) -> None:
        return None

    async def transcribe(self, pcm: bytes, *, wake_hint: bool = False) -> str:
        self.heard.append(len(pcm))
        if wake_hint:
            self.hint_attempts += 1
            return self.hinted_transcript
        return self.transcripts.pop(0) if self.transcripts else "what time is it"

    async def transcribe_wake_prefix(self, pcm: bytes):
        self.wake_prefix_inputs.append(len(pcm))
        return self.wake_prefix_result

    def strip_wake_phrase(self, text: str) -> str:
        return text.replace("hey autoyou", "").strip()

    def wake_check(self, heard: str) -> str:
        return self.confirm if heard.casefold() == "hey autoyou" else ""

    def confirms_wake(self, transcript: str) -> bool:
        return transcript.casefold().startswith("hey autoyou")

    def wake_revision(self) -> str:
        return self.revision

    def wake_word(self) -> Dict[str, Any]:
        return {"revision": self.revision, "model": None}

    def wake_summary(self) -> Dict[str, Any]:
        return {"phrase": "hey autoyou", "revision": self.revision, "on_device": True}

    async def ask(self, text: str, device: Any, *, wake: str) -> str:
        self.asked.append({"text": text, "device": device.device_id, "wake": wake})
        return self.reply

    async def synthesize(self, text: str) -> bytes:
        self.spoken.append(text)
        return sim.speech_pcm(0.3, rate=24000)

    async def claim_wake(self, device: Any) -> bool:
        return self.accept_wake

    def speaking(self, device: Any, seconds: float) -> None:
        return None


def make_server(tmp_path):
    return SimpleNamespace(
        _CONFIG_DIR=str(tmp_path / "config"),
        get_configured_server_name=lambda: "Test AutoYou",
        _get_stable_server_id=lambda: "installation-test",
        _load_or_create_ai_agent_internal_api_token=lambda: "internal-test-token",
        _vpn_addresses_enabled=lambda: False,
    )


@pytest.fixture()
def service(tmp_path, monkeypatch):
    monkeypatch.setenv(device_settings.DIR_ENV, str(tmp_path / "devices"))
    monkeypatch.setenv(device_settings.BIND_ENV, "127.0.0.1")
    device_settings.save_settings({"enabled": True, "advertise": False})
    return DeviceService(make_server(tmp_path), backend=FakeBackend())


@pytest.fixture()
def clients(service):
    with TestClient(create_pairing_app(service), base_url="http://192.168.1.20:8471") as http, TestClient(
        create_secure_app(service), base_url="https://192.168.1.20:8470"
    ) as https:
        yield http, https


def pair(service, clients, **kwargs):
    http, https = clients
    device = sim.Pairing(**kwargs)
    code = device.begin(http)
    service.pairing.approve(code, service.ca_fingerprint(), "Kitchen speaker")
    done = device.complete(https)
    assert done.status_code == 200, done.text
    return device, done.json()


# -- pairing ------------------------------------------------------------------


def test_pairing_code_vector_is_stable():
    code = derive_code(bytes(range(32)), "02:00:00:aa:bb:01", "11111111-2222-4333-8444-555555555555",
                       bytes(range(32, 64)), bytes(range(16)), bytes(range(16, 32)))
    assert code == sim.device_code(bytes(range(32)), "02:00:00:aa:bb:01", "11111111-2222-4333-8444-555555555555",
                                   bytes(range(32, 64)), bytes(range(16)), bytes(range(16, 32)))
    # PROTOCOL.md's vector; the firmware's host tests check it too.
    assert code == "953880"


def test_pair_then_configure(service, clients):
    http, https = clients
    device = sim.Pairing()
    code = device.begin(http)
    assert device.complete(https).status_code == 202, "no token before the owner approves"
    pending = service.pairing.pending()[0].public()
    assert "code" not in pending, "the owner must read the code from the device"
    service.pairing.approve(f"{code[:3]} {code[3:]}", service.ca_fingerprint(), "Kitchen speaker")
    done = device.complete(https).json()
    assert done["status"] == "paired"
    assert done["ota_url"] == "https://192.168.1.20:8470/xiaozhi/ota/"
    assert done["link_url"] == "wss://192.168.1.20:8470/autoyou/device/v1/link"
    stored = (device_settings.device_dir() / "devices.json").read_bytes()
    assert done["token"].encode() not in stored, "only a digest of the token is kept"
    assert device.complete(https).status_code == 410, "the token is issued once"

    ota = https.post("/xiaozhi/ota/", headers=sim.auth_headers(done["token"]),
                     json={"application": {"version": "2.6.0"}, "board": {"name": "sp-esp32-s3-1.54-muma"}})
    assert ota.status_code == 200, ota.text
    body = ota.json()
    assert body["websocket"]["url"] == "wss://192.168.1.20:8470/xiaozhi/v1/"
    assert body["websocket"]["token"] == done["token"]
    assert body["firmware"] == {"version": "2.6.0", "url": ""}
    assert "mqtt" not in body and "activation" not in body
    assert service.registry.list()[0].name == "Kitchen speaker"


def test_swapped_certificate_never_matches_and_codes_are_limited(service, clients, tmp_path):
    from shared import local_tls

    http, _https = clients
    attacker = local_tls.ensure_enabled(tmp_path / "attacker")
    device = sim.Pairing()
    code = device.begin(http, swapped_ca=attacker.ca_cert_path.read_text())
    from autoyou_agents.assistant_agent.device_link.pairing import PairingError

    with pytest.raises(PairingError) as refused:
        service.pairing.approve(code, service.ca_fingerprint())
    assert refused.value.status == 404
    for _ in range(7):
        with pytest.raises(PairingError):
            service.pairing.approve("000000" if code != "000000" else "111111", service.ca_fingerprint())
    with pytest.raises(PairingError) as locked:
        service.pairing.approve(code, service.ca_fingerprint())
    assert locked.value.status == 429 and service.pairing.locked_for() > 0


def test_reveal_cannot_be_retried_and_secret_must_match(service, clients):
    http, https = clients
    device = sim.Pairing()
    device.begin(http)
    again = http.post(HTTP + "/pair/reveal", json={"pair_id": device.pair_id, "device_nonce": "00" * 16})
    assert again.status_code == 409
    assert device.complete(https).status_code == 410

    other = sim.Pairing()
    code = other.begin(http)
    service.pairing.approve(code, service.ca_fingerprint())
    stranger = https.post(HTTP + "/pair/complete", json={"pair_id": other.pair_id, "device_secret": "ab" * 32})
    assert stranger.status_code == 403
    assert other.complete(https).status_code == 200


def test_pairing_requests_are_bounded():
    manager = PairingManager()
    from autoyou_agents.assistant_agent.device_link.pairing import PairingError

    for index in range(3):
        manager.start(mac=f"02:00:00:00:00:{index:02x}", client_id=sim.CLIENT_ID, secret_hash=b"x" * 32,
                      address="192.168.1.9")
    with pytest.raises(PairingError) as refused:
        manager.start(mac="02:00:00:00:00:09", client_id=sim.CLIENT_ID, secret_hash=b"x" * 32,
                      address="192.168.1.9")
    assert refused.value.status == 429


# -- access --------------------------------------------------------------------


@pytest.mark.parametrize("host,allowed", [
    ("192.168.1.4", True), ("10.2.3.4", True), ("127.0.0.1", True), ("fe80::1", True),
    ("::ffff:192.168.0.9", True), ("8.8.8.8", False), ("100.64.1.1", False), ("0.0.0.0", False), ("", False),
])
def test_only_home_network_clients(host, allowed):
    assert client_allowed(host) is allowed


def test_revoked_and_unknown_devices_are_refused(service, clients):
    _http, https = clients
    _device, paired = pair(service, clients)
    headers = sim.auth_headers(paired["token"])
    assert https.post("/xiaozhi/ota/", headers=headers, json={}).status_code == 200
    wrong_mac = {**headers, "Device-Id": "02:00:00:aa:bb:99"}
    assert https.post("/xiaozhi/ota/", headers=wrong_mac, json={}).status_code == 401
    service.registry.update(paired["device_id"], enabled=False)
    assert https.post("/xiaozhi/ota/", headers=headers, json={}).status_code == 401
    with pytest.raises(WebSocketDisconnect):
        with https.websocket_connect("/xiaozhi/v1/", headers=headers) as socket_:
            socket_.receive_text()
    service.registry.update(paired["device_id"], enabled=True)
    asyncio.run(service.remove_device(paired["device_id"]))
    assert https.post("/xiaozhi/ota/", headers=headers, json={}).status_code == 401


def test_internal_control_needs_the_worker_token(service):
    with TestClient(create_pairing_app(service), client=("127.0.0.1", 4000)) as local:
        assert local.get("/autoyou/device/internal/devices").status_code == 403
        ok = local.get("/autoyou/device/internal/devices", headers={"Authorization": "Bearer internal-test-token"})
        assert ok.status_code == 200 and ok.json()["devices"] == []
        relayed = local.get("/autoyou/device/internal/devices", headers={
            "Authorization": "Bearer internal-test-token", "X-Forwarded-For": "192.168.1.5"})
        assert relayed.status_code == 403
    with TestClient(create_pairing_app(service), client=("192.168.1.30", 4000)) as remote:
        response = remote.get("/autoyou/device/internal/devices",
                              headers={"Authorization": "Bearer internal-test-token"})
        assert response.status_code == 403


# -- stock XiaoZhi firmware -----------------------------------------------------


def test_stock_firmware_is_off_until_allowed_then_activates_by_code(service, clients):
    http, https = clients
    headers = {"Device-Id": sim.MAC, "Client-Id": sim.CLIENT_ID, "Activation-Version": "1"}
    assert http.post("/xiaozhi/ota/", headers=headers, json={}).status_code == 403
    device_settings.save_settings({"allow_stock_xiaozhi": True})
    service.settings = device_settings.load_settings()

    first = http.post("/xiaozhi/ota/", headers=headers,
                      json={"board": {"name": "sp-esp32-s3-1.54-muma"}, "application": {"version": "2.4.2"}}).json()
    code = first["activation"]["code"]
    assert first["activation"]["message"] == f"AutoYou\n{code}" and "websocket" not in first
    assert http.post("/xiaozhi/ota/", headers=headers, json={}).json()["activation"]["code"] == code
    assert http.post("/xiaozhi/ota/activate", headers=headers, json={}).status_code == 202
    service.pairing.approve(code, service.ca_fingerprint(), "Old speaker")
    assert http.post("/xiaozhi/ota/activate", headers=headers, json={}).status_code == 200
    configured = http.post("/xiaozhi/ota/", headers=headers, json={}).json()
    token = configured["websocket"]["token"]
    assert configured["websocket"]["url"] == "ws://192.168.1.20:8471/xiaozhi/v1/"
    again = http.post("/xiaozhi/ota/", headers=headers, json={}).json()
    assert "token" not in again["websocket"] and "activation" not in again

    with http.websocket_connect("/xiaozhi/v1/", headers=sim.auth_headers(token)) as socket_:
        socket_.send_json({"type": "hello", "version": 1, "transport": "websocket", "features": {"mcp": True}})
        assert socket_.receive_json()["transport"] == "websocket"
        request = socket_.receive_json()
        assert request["type"] == "mcp" and request["payload"]["method"] == "initialize"

    # A token the server does not know offers activation again at next start.
    with pytest.raises(WebSocketDisconnect):
        with http.websocket_connect("/xiaozhi/v1/", headers=sim.auth_headers("stale-token")) as socket_:
            socket_.receive_text()
    assert "activation" in http.post("/xiaozhi/ota/", headers=headers, json={}).json()


def test_autoyou_token_never_works_without_encryption(service, clients):
    http, _https = clients
    _device, paired = pair(service, clients)
    device_settings.save_settings({"allow_stock_xiaozhi": True})
    service.settings = device_settings.load_settings()
    with pytest.raises(WebSocketDisconnect):
        with http.websocket_connect("/xiaozhi/v1/", headers=sim.auth_headers(paired["token"])) as socket_:
            socket_.receive_text()


# -- voice ------------------------------------------------------------------------


def connect_voice(https, token):
    socket_ = https.websocket_connect("/xiaozhi/v1/", headers=sim.auth_headers(token))
    return socket_


def hello(socket_):
    socket_.send_json({"type": "hello", "version": 1, "transport": "websocket", "features": {"mcp": True},
                       "audio_params": {"format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": 60}})
    reply = socket_.receive_json()
    assert reply["audio_params"] == {"format": "opus", "sample_rate": 24000, "channels": 1, "frame_duration": 60}
    return reply["session_id"]


def send_speech(socket_, speech: float = 1.2, silence: float = 1.4):
    for packet in sim.opus_frames(sim.quiet_pcm(0.3) + sim.speech_pcm(speech) + sim.quiet_pcm(silence)):
        socket_.send_bytes(packet)


def collect_until(socket_, predicate, limit: int = 400):
    texts, packets = [], []
    for _ in range(limit):
        event = socket_.receive()
        if event["type"] == "websocket.close":
            texts.append({"type": "closed"})
            break
        if event.get("bytes") is not None:
            packets.append(event["bytes"])
            continue
        message = json.loads(event["text"])
        texts.append(message)
        if predicate(message):
            break
    return texts, packets


def tts_stop(message):
    return message.get("type") == "tts" and message.get("state") == "stop"


@pytest.mark.asyncio
async def test_thinking_continues_until_the_first_voice_is_ready():
    messages = []
    asking, allow_reply = asyncio.Event(), asyncio.Event()
    synthesizing, allow_voice = asyncio.Event(), asyncio.Event()

    class Backend(FakeBackend):
        async def ask(self, text, device, *, wake):
            asking.set()
            await allow_reply.wait()
            return "Done."

        async def synthesize(self, text):
            synthesizing.set()
            await allow_voice.wait()
            return None

    class Socket:
        async def send_text(self, text):
            messages.append(json.loads(text))

    session = VoiceSession(Socket(), SimpleNamespace(device_id="synthetic-device"),
                           SimpleNamespace(touch=lambda device_id: None), Backend())
    turn = asyncio.create_task(session._turn(b"synthetic audio"))
    await asyncio.wait_for(asking.wait(), 1)
    assert any(m.get("type") == "llm" and m.get("emotion") == "thinking" for m in messages)
    assert not any(m.get("type") == "tts" for m in messages)
    allow_reply.set()
    await asyncio.wait_for(synthesizing.wait(), 1)
    assert not any(m.get("type") == "tts" for m in messages)
    allow_voice.set()
    await asyncio.wait_for(turn, 3)
    states = [m.get("state") for m in messages if m.get("type") == "tts"]
    assert states == ["start", "sentence_start", "stop"]


@pytest.mark.asyncio
async def test_missing_speech_part_is_diagnosed_without_logging_the_reply(caplog):
    messages, packets = [], []

    class Backend(FakeBackend):
        async def synthesize(self, text):
            return None if text.startswith("Private example") else sim.speech_pcm(0.3, rate=24000)

    class Socket:
        async def send_text(self, text):
            messages.append(json.loads(text))

        async def send_bytes(self, packet):
            packets.append(packet)

    session = VoiceSession(Socket(), SimpleNamespace(device_id="synthetic-device"),
                           SimpleNamespace(), Backend())
    reply = "Private example segment. Another segment follows."
    await session._speak(reply)
    assert [item.get("state") for item in messages if item.get("type") == "tts"] == [
        "start", "sentence_start", "sentence_start", "stop"
    ]
    assert packets
    assert "speech part 1/2 has no audio" in caplog.text
    assert "Private example" not in caplog.text


def test_a_spoken_question_is_answered_and_followed_up(service, clients):
    _http, https = clients
    _device, paired = pair(service, clients)
    backend = service.backend
    with connect_voice(https, paired["token"]) as socket_:
        session = hello(socket_)
        socket_.send_json({"session_id": session, "type": "listen", "state": "detect", "text": "Hi ESP"})
        socket_.send_json({"session_id": session, "type": "listen", "state": "start", "mode": "auto"})
        send_speech(socket_)
        texts, packets = collect_until(socket_, tts_stop)
        kinds = [(m["type"], m.get("state")) for m in texts]
        assert ("stt", None) in kinds and ("tts", "start") in kinds
        sentences = [m["text"] for m in texts if m.get("state") == "sentence_start"]
        assert sentences == ["It is nine o'clock.", "Anything else?"]
        decoder = audio.OpusDecoder(rate=24000)
        decoded = b"".join(decoder.decode(packet) for packet in packets)
        assert 0.5 <= audio.pcm_seconds(decoded, 24000) <= 1.0
        assert backend.asked == [{"text": "what time is it", "device": paired["device_id"], "wake": "voice"}]
        assert 16000 * 2 <= backend.heard[0] <= 16000 * 2 * 4, "the question, not the whole stream"
        # The follow-up window: silence ends the conversation.
        socket_.send_json({"session_id": session, "type": "listen", "state": "start", "mode": "auto"})
        for packet in sim.opus_frames(sim.quiet_pcm(4.5)):
            socket_.send_bytes(packet)
        texts, _ = collect_until(socket_, lambda m: False)
        assert texts[-1] == {"type": "closed"}
    assert service.hub.voices == {}


def test_multiple_spoken_segments_keep_audio_after_punctuation(service, clients):
    _http, https = clients
    _device, paired = pair(service, clients)
    service.backend.reply = (
        "First, an example (with details). Next is another sentence. "
        "A third sentence follows. Finally, the reply ends."
    )
    with connect_voice(https, paired["token"]) as socket_:
        session = hello(socket_)
        socket_.send_json({"session_id": session, "type": "listen", "state": "start", "mode": "auto"})
        send_speech(socket_)
        texts, packets = collect_until(socket_, tts_stop)

    segments = [item["text"] for item in texts if item.get("state") == "sentence_start"]
    assert segments == [
        "First, an example (with details).", "Next is another sentence.",
        "A third sentence follows.", "Finally, the reply ends.",
    ]
    decoder = audio.OpusDecoder(rate=24000)
    decoded = b"".join(decoder.decode(packet) for packet in packets)
    assert audio.pcm_seconds(decoded, 24000) >= 1.2
    assert service.backend.spoken == segments


def test_manual_mode_waits_for_stop_and_goodbye_ends(service, clients):
    _http, https = clients
    _device, paired = pair(service, clients)
    service.backend.transcripts = ["hey autoyou goodbye"]
    with connect_voice(https, paired["token"]) as socket_:
        session = hello(socket_)
        socket_.send_json({"session_id": session, "type": "listen", "state": "start", "mode": "manual"})
        for packet in sim.opus_frames(sim.speech_pcm(0.8)):
            socket_.send_bytes(packet)
        socket_.send_json({"session_id": session, "type": "listen", "state": "stop"})
        texts, _ = collect_until(socket_, lambda m: False)
    assert [m["text"] for m in texts if m.get("state") == "sentence_start"] == ["Okay, goodbye."]
    assert texts[-1] == {"type": "closed"}
    assert service.backend.asked == [], "a goodbye never reaches the model"


def test_abort_stops_speaking(service, clients):
    _http, https = clients
    _device, paired = pair(service, clients)
    service.backend.reply = " ".join(f"This is sentence number {i}." for i in range(1, 12))
    with connect_voice(https, paired["token"]) as socket_:
        session = hello(socket_)
        socket_.send_json({"session_id": session, "type": "listen", "state": "start", "mode": "auto"})
        send_speech(socket_)
        collect_until(socket_, lambda m: m.get("state") == "sentence_start")
        started = time.monotonic()
        socket_.send_json({"session_id": session, "type": "abort", "reason": "wake_word_detected"})
        texts, _ = collect_until(socket_, tts_stop)
        assert tts_stop(texts[-1]) and time.monotonic() - started < 1.5


def test_assistant_off_says_so(service, clients):
    _http, https = clients
    _device, paired = pair(service, clients)
    service.backend.enabled = False
    with connect_voice(https, paired["token"]) as socket_:
        hello(socket_)
        texts, _ = collect_until(socket_, lambda m: False)
    assert texts[0]["type"] == "alert" and "Assistant mode" in texts[0]["message"]
    assert texts[-1] == {"type": "closed"}


def test_wake_word_again_within_a_conversation_keeps_it_open(service, clients):
    _http, https = clients
    _device, paired = pair(service, clients)
    with connect_voice(https, paired["token"]) as socket_:
        session = hello(socket_)
        socket_.send_json({"session_id": session, "type": "listen", "state": "start", "mode": "auto"})
        send_speech(socket_)
        collect_until(socket_, tts_stop)
        # The arbiter would refuse a wake right after speaking; this one is the
        # owner talking to the same device again.
        service.backend.accept_wake = False
        socket_.send_json({"session_id": session, "type": "listen", "state": "detect", "text": "Hi ESP"})
        socket_.send_json({"session_id": session, "type": "listen", "state": "start", "mode": "auto"})
        send_speech(socket_)
        texts, _ = collect_until(socket_, tts_stop)
    assert tts_stop(texts[-1])
    assert len(service.backend.asked) == 2


def test_realtime_mode_listens_again_without_a_new_start(service, clients):
    _http, https = clients
    _device, paired = pair(service, clients)
    with connect_voice(https, paired["token"]) as socket_:
        session = hello(socket_)
        socket_.send_json({"session_id": session, "type": "listen", "state": "start", "mode": "realtime"})
        send_speech(socket_)
        collect_until(socket_, tts_stop)
        send_speech(socket_)
        texts, _ = collect_until(socket_, tts_stop)
    assert tts_stop(texts[-1]) and len(service.backend.asked) == 2


def test_wake_word_answered_elsewhere_closes_quietly(service, clients):
    _http, https = clients
    _device, paired = pair(service, clients)
    service.backend.accept_wake = False
    with connect_voice(https, paired["token"]) as socket_:
        session = hello(socket_)
        socket_.send_json({"session_id": session, "type": "listen", "state": "detect", "text": "Hi ESP"})
        texts, packets = collect_until(socket_, lambda m: False)
    assert texts == [{"type": "closed"}] and packets == []


# -- the server's wake word ---------------------------------------------------------


def ask_after_wake(service, https, token, *, word: str, transcript: str, wake_seconds: float = 0.8):
    """What an autoyou-esp32 speaker does after hearing a wake word itself."""
    service.backend.transcripts = list(transcript) if isinstance(transcript, list) else [transcript]
    with connect_voice(https, token) as socket_:
        session = hello(socket_)
        for packet in sim.opus_frames(sim.speech_pcm(wake_seconds)):
            socket_.send_bytes(packet)
        socket_.send_json({"session_id": session, "type": "listen", "state": "detect", "text": word})
        socket_.send_json({"session_id": session, "type": "listen", "state": "start", "mode": "auto"})
        send_speech(socket_)
        texts, _ = collect_until(socket_, tts_stop)
    return texts


@pytest.mark.parametrize("confirm, transcript, question", [
    ("both", "hey autoyou what time is it", "what time is it"),
    ("voice", "what time is it", "what time is it"),  # the sound alone is enough
])
def test_server_wake_word_audio_begins_the_question(service, clients, confirm, transcript, question):
    _http, https = clients
    _device, paired = pair(service, clients)
    service.backend.confirm = confirm
    ask_after_wake(service, https, paired["token"], word="Hey AutoYou", transcript=transcript, wake_seconds=2.0)
    assert [item["text"] for item in service.backend.asked] == [question]
    assert service.backend.heard[0] >= 16000 * 2 * 3, "the wake word audio and the question"
    assert service.backend.hint_attempts == 0


def test_wake_confirmation_retries_with_phrase_hint(service, clients):
    _http, https = clients
    _device, paired = pair(service, clients)
    service.backend.hinted_transcript = "hey autoyou what is six times seven"
    ask_after_wake(service, https, paired["token"], word="Hey AutoYou",
                   transcript="a misheard wake what is six times seven")
    assert service.backend.hint_attempts == 1
    assert [item["text"] for item in service.backend.asked] == ["what is six times seven"]


def test_wake_prefix_retry_keeps_the_question_after_its_timestamp(service, clients):
    _http, https = clients
    _device, paired = pair(service, clients)
    service.backend.wake_prefix_result = ("hey autoyou", 3200)
    ask_after_wake(service, https, paired["token"], word="Hey AutoYou",
                   transcript=["misheard wake", "explain the stars"])
    assert [item["text"] for item in service.backend.asked] == ["explain the stars"]
    assert len(service.backend.wake_prefix_inputs) == 1
    assert service.backend.heard[-1] == service.backend.heard[0] - 3200


@pytest.mark.parametrize("result", [
    ("other words", 3200), ("hey autoyou", -2), ("hey autoyou", 3),
    ("hey autoyou", 1000000),
])
def test_wake_prefix_retry_rejects_unconfirmed_or_unsafe_boundaries(service, clients, result):
    _http, https = clients
    _device, paired = pair(service, clients)
    service.backend.wake_prefix_result = result
    texts = ask_after_wake(service, https, paired["token"], word="Hey AutoYou", transcript="other speech")
    assert texts == [{"type": "closed"}]
    assert service.backend.asked == []


def test_unconfirmed_wake_word_gets_no_answer(service, clients):
    _http, https = clients
    _device, paired = pair(service, clients)
    service.backend.hinted_transcript = "the television is still talking"
    texts = ask_after_wake(service, https, paired["token"], word="Hey AutoYou", transcript="the television talking")
    assert texts == [{"type": "closed"}]
    assert service.backend.hint_attempts == 1
    assert service.backend.asked == [] and service.backend.spoken == []


def test_missing_wake_audio_does_not_bypass_confirmation(service, clients):
    _http, https = clients
    _device, paired = pair(service, clients)
    service.backend.transcripts = ["the television talking"]
    with connect_voice(https, paired["token"]) as socket_:
        session = hello(socket_)
        socket_.send_json({"session_id": session, "type": "listen", "state": "detect", "text": "Hey AutoYou"})
        socket_.send_json({"session_id": session, "type": "listen", "state": "start", "mode": "auto"})
        send_speech(socket_)
        texts, _ = collect_until(socket_, lambda message: False)
    assert texts == [{"type": "closed"}]
    assert service.backend.wake_prefix_inputs == []
    assert service.backend.asked == []


@pytest.mark.asyncio
async def test_backend_uses_configured_wake_hint_only_for_retry(monkeypatch):
    calls = []

    def make_transcriber(**kwargs):
        calls.append(kwargs)
        return lambda _pcm: "hey orbit turn on the light"

    async def ready():
        return None

    website = SimpleNamespace(MIN_VOICED_SECONDS=0.2, wait_for_speech_warm_up=ready,
                              is_silence_phrase=lambda _text, _voiced: False)
    backend = AssistantBackend(SimpleNamespace())
    monkeypatch.setattr(backend, "_website", lambda: website)
    monkeypatch.setattr(backend, "_assistant_mode", lambda: SimpleNamespace(local_transcriber=make_transcriber))
    monkeypatch.setattr(backend, "settings", lambda: {"wake_phrase": "hey orbit"})
    monkeypatch.setattr(backend, "voiced_seconds", lambda _pcm: 1.0)
    assert await backend.transcribe(b"synthetic")
    assert await backend.transcribe(b"synthetic", wake_hint=True)
    assert calls == [{}, {"hotwords": "hey orbit", "vad_filter": False}]


def test_built_in_wake_word_audio_is_not_part_of_the_question(service, clients):
    _http, https = clients
    _device, paired = pair(service, clients)
    ask_after_wake(service, https, paired["token"], word="Hi,ESP", transcript="what time is it", wake_seconds=2.5)
    assert [item["text"] for item in service.backend.asked] == ["what time is it"]
    assert service.backend.heard[0] <= 16000 * 2 * 4


def test_speaker_fetches_the_wake_word_and_is_told_when_it_changes(service, clients):
    _http, https = clients
    _device, paired = pair(service, clients)
    headers = {"Authorization": f"Bearer {paired['token']}"}
    assert https.get(HTTP + "/wake").status_code == 401
    assert https.get(HTTP + "/wake", headers=headers).json() == {"revision": "rev-1", "model": None}
    with https.websocket_connect(HTTP + "/link", headers=headers) as socket_:
        assert socket_.receive_json()["wake_revision"] == "rev-1"
        socket_.send_json({"type": "hello", "firmware": "2.6.0", "wake_revision": "", "status": {}})
        socket_.send_json({"type": "status", "wake_revision": "old", "status": {}})
        told = answer_mcp(socket_, sim.DeviceTools(), lambda m: m["type"] == "command")
        assert told == {"type": "command", "command": "wake", "wake_revision": "rev-1"}
        socket_.send_json({"type": "status", "wake_revision": "rev-1", "status": {}})
        deadline = time.time() + 5
        while service.device_list()[0]["wake_revision"] != "rev-1" and time.time() < deadline:
            time.sleep(0.05)
        assert service.device_list()[0]["wake_revision"] == "rev-1"
        assert service.device_list()[0]["wake_supported"] is True
    assert service.status()["wake"]["phrase"] == "hey autoyou"


def test_speaker_without_wake_revision_is_reported_as_unsupported(service, clients):
    _http, https = clients
    _device, paired = pair(service, clients)
    headers = {"Authorization": f"Bearer {paired['token']}"}
    with https.websocket_connect(HTTP + "/link", headers=headers) as socket_:
        socket_.receive_json()
        socket_.send_json({"type": "hello", "firmware": "2.6.0", "status": {}})
        deadline = time.time() + 5
        while service.device_list()[0]["wake_supported"] is not False and time.time() < deadline:
            time.sleep(0.05)
        assert service.device_list()[0]["wake_supported"] is False
        socket_.send_json({"type": "status", "wake_revision": "old", "status": {}})
        deadline = time.time() + 5
        while service.device_list()[0]["wake_supported"] is not True and time.time() < deadline:
            time.sleep(0.05)
        assert service.device_list()[0]["wake_supported"] is True


def test_generic_device_reports_only_implemented_capabilities(service, clients):
    from autoyou_agents.assistant_agent.device_link.mcp import McpError
    from autoyou_agents.assistant_agent.device_link.registry import DeviceRegistry

    _http, https = clients
    _device, paired = pair(service, clients)
    device_id = paired["device_id"]
    headers = {"Authorization": f"Bearer {paired['token']}"}
    with https.websocket_connect(HTTP + "/link", headers=headers) as socket_:
        socket_.receive_json()
        socket_.send_json({"type": "hello", "status": {"display": False, "volume": 40},
                           "capabilities": {"controls": False, "announce": False,
                                            "restart": False, "firmware_update": False,
                                            "unknown": True}})
        deadline = time.time() + 5
        while service.device_list()[0]["capabilities"] is None and time.time() < deadline:
            time.sleep(0.05)
        state = service.device_list()[0]
        assert state["status"] == {"display": False, "volume": 40}
        assert state["capabilities"] == {"controls": False, "announce": False,
                                         "restart": False, "firmware_update": False}
        assert state["controllable"] is False
        with pytest.raises(McpError, match="remote settings"):
            https.portal.call(service.hub.tools, device_id)
        with pytest.raises(ValueError, match="action"):
            https.portal.call(service.hub.command, device_id, "reboot")
        with pytest.raises(ValueError, match="announcements"):
            https.portal.call(service.hub.announce, device_id, "Test message")
    deadline = time.time() + 5
    while service.device_list()[0]["online"] and time.time() < deadline:
        time.sleep(0.05)
    assert service.device_list()[0]["capabilities"]["firmware_update"] is False
    assert DeviceRegistry().get(device_id).capabilities == state["capabilities"]
    with pytest.raises(ValueError, match="firmware updates"):
        service.set_update(device_id, b"not an image")


def test_appearance_bundle_requires_a_paired_device(service, clients):
    from autoyou_agents.assistant_agent.device_link import appearance

    _http, https = clients
    _device, paired = pair(service, clients)
    revision = "a" * 64
    clips = {name: b"GIF89a" + name.encode("ascii") for name in appearance.NAMES}
    bundle = appearance.pack_bundle(revision, clips)
    (service.appearance.directory() / f"{revision}.bin").write_bytes(bundle)
    service.appearance.revision = revision
    url = HTTP + "/appearance/" + revision
    assert https.get(url).status_code == 401
    assert https.get(url, headers=sim.auth_headers(paired["token"])).content == bundle
    assert https.get(HTTP + "/appearance/" + "b" * 64,
                     headers=sim.auth_headers(paired["token"])).status_code == 404


def test_speaker_is_told_when_appearance_changes(service, clients):
    _http, https = clients
    _device, paired = pair(service, clients)
    service.appearance.revision = "a" * 64
    headers = {"Authorization": f"Bearer {paired['token']}"}
    with https.websocket_connect(HTTP + "/link", headers=headers) as socket_:
        assert socket_.receive_json()["appearance_revision"] == "a" * 64
        socket_.send_json({"type": "hello", "appearance_revision": "", "status": {}})
        socket_.send_json({"type": "status", "appearance_revision": "b" * 64, "status": {}})
        told = answer_mcp(socket_, sim.DeviceTools(), lambda message: message["type"] == "command")
        assert told == {"type": "command", "command": "appearance", "appearance_revision": "a" * 64}


def test_assistant_backend_hands_out_the_trained_wake_word(tmp_path, monkeypatch):
    from shared import assistant_mode as am
    from shared import wake_word as ww

    am.set_storage_root(lambda: tmp_path / "assistant")
    try:
        backend = AssistantBackend(make_server(tmp_path))
        am.save_settings({"enabled": True, "wake_phrase": "Jarvis"})
        untrained = backend.wake_word()
        assert untrained["model"] is None and backend.wake_check("Jarvis") == ""
        word = sim.speech_pcm(0.6)
        model, _report = ww.build_model("Jarvis", [word, word, word])
        am.import_model({**model.to_dict(), "wake_phrase": "Jarvis"})
        handed = backend.wake_word()
        assert handed["revision"] and handed["revision"] != untrained["revision"]
        compact = handed["model"]
        assert compact["phrase"] == "Jarvis" and compact["threshold"] == pytest.approx(
            am.load_model().distance_threshold, abs=1e-4)
        stored = am.load_model().templates[0].features
        first = compact["templates"][0]
        values = np.frombuffer(base64.b64decode(first["mfcc"]), dtype="<f4").reshape(first["frames"], ww.N_MFCC)
        assert np.allclose(values, stored, atol=1e-4)
        assert backend.wake_check("jarvis") == "both"
        assert backend.wake_check("Hi,ESP") == ""
        assert backend.confirms_wake("Jarvis, what time is it?") and not backend.confirms_wake("what time is it")
        assert backend.wake_summary() == {"phrase": "Jarvis", "revision": handed["revision"], "on_device": True}
        am.save_settings({"confirm": "text"})
        assert backend.wake_word()["model"] is None and backend.wake_summary()["on_device"] is False
    finally:
        am.set_storage_root(None)


# -- control link, announcements and updates ----------------------------------------


def answer_mcp(socket_, tools, stop, limit=50):
    for _ in range(limit):
        message = socket_.receive_json()
        if message["type"] == "mcp":
            socket_.send_json({"type": "mcp", "payload": tools.answer(message["payload"])})
        if stop(message):
            return message
    raise AssertionError("expected message did not arrive")


def test_control_link_tools_and_announcement(service, clients):
    _http, https = clients
    _device, paired = pair(service, clients)
    tools = sim.DeviceTools()
    device_id = paired["device_id"]
    headers = {"Authorization": f"Bearer {paired['token']}"}
    with https.websocket_connect(HTTP + "/link", headers=headers) as socket_:
        assert socket_.receive_json()["type"] == "hello"
        socket_.send_json({"type": "hello", "firmware": "2.6.0", "status": {
            "volume": 70, "secret": "x", "robot_view": "portrait", "robot_full": True, "robot_world": True}})
        answer_mcp(socket_, tools, lambda m: m.get("payload", {}).get("params", {}).get("cursor") is not None)
        portal = https.portal
        results: List[Any] = []
        worker = threading.Thread(target=lambda: results.append(portal.call(
            service.hub.call_tool, device_id, "self.audio_speaker.set_volume", {"volume": 40})))
        worker.start()
        answer_mcp(socket_, tools, lambda m: m.get("payload", {}).get("method") == "tools/call")
        worker.join(5)
        assert results == ["true"]
        assert tools.calls == [{"name": "self.audio_speaker.set_volume", "arguments": {"volume": 40}}]
        state = service.device_list()[0]
        assert state["online"] and state["controllable"] and state["status"] == {
            "volume": 40, "robot_view": "portrait", "robot_full": True, "robot_world": True}

        results.clear()
        worker = threading.Thread(target=lambda: results.append(portal.call(
            service.hub.call_tool, device_id, "self.screen.set_robot_view", {"robot_view": "world"})))
        worker.start()
        answer_mcp(socket_, tools, lambda m: m.get("payload", {}).get("method") == "tools/call")
        worker.join(5)
        assert results == ["true"]
        assert service.device_list()[0]["status"]["robot_view"] == "world"

        portal.call(service.hub.announce, device_id, "Dinner is ready.")
        notify = answer_mcp(socket_, tools, lambda m: m["type"] == "notify")
        assert notify["subtitles"] == [{"start_ms": 0, "text": "Dinner is ready."}]
        address = urlsplit(notify["audio_url"])
        assert address.scheme == "https" and address.port == 8470
        path = address.path
        clip = https.get(path)
        assert clip.status_code == 200 and clip.content[:4] == b"OggS"
        assert https.get(path + "x").status_code == 404


def make_image(chip: int = 9, version: str = "2.6.1", elf: bytes = b"\x11" * 32,
               board: str = "sp-esp32-s3-1.54-muma") -> bytes:
    header = bytearray(24)
    header[0] = 0xE9
    struct.pack_into("<H", header, 12, chip)
    segment = bytes(8)
    desc = bytearray(256)
    struct.pack_into("<I", desc, 0, 0xABCD5432)
    desc[16:16 + len(version)] = version.encode()
    desc[48:55] = b"xiaozhi"
    desc[144:176] = elf
    return bytes(header) + segment + bytes(desc) + b"\0" + board.encode() + b"\0" * 512


def test_firmware_update_offered_until_installed(service, clients):
    _http, https = clients
    _device, paired = pair(service, clients)
    device_id = paired["device_id"]
    headers = sim.auth_headers(paired["token"])
    with pytest.raises(ValueError, match="merged"):
        firmware.inspect_image(b"\xe9" + b"\0" * 600)
    with pytest.raises(ValueError, match="esp32"):
        service.set_update(device_id, make_image(chip=5))
    for other in ("sp-esp32-s3-1.54-muma-a", "sp-esp32-s3-1.28-box"):
        # Boards of one family differ in screen and power wiring.
        with pytest.raises(ValueError, match="board"):
            service.set_update(device_id, make_image(board=other))
    info = service.set_update(device_id, make_image())
    assert info["version"] == "2.6.1" and info["project"] == "xiaozhi"
    report = {"application": {"version": "2.6.0", "elf_sha256": "22" * 32}}
    offered = https.post("/xiaozhi/ota/", headers=headers, json=report).json()["firmware"]
    assert offered == {"version": "2.6.1", "url": "https://192.168.1.20:8470/autoyou/device/v1/firmware", "force": 1}
    image = https.get("/autoyou/device/v1/firmware", headers={"Authorization": headers["Authorization"]})
    assert image.content == make_image()
    installed = {"application": {"version": "2.6.1", "elf_sha256": "11" * 32}}
    assert https.post("/xiaozhi/ota/", headers=headers, json=installed).json()["firmware"]["url"] == ""
    assert service.registry.pending_update(device_id) is None


# -- the admin page ---------------------------------------------------------------


def admin_client(service, monkeypatch, *, local: bool):
    from autoyou_agents.assistant_agent.device_link import service as service_module
    from routers.assistant_devices import register_routes

    server = service.server
    server._require_api_login = lambda request: None
    server._request_is_from_this_computer = lambda request: local
    monkeypatch.setattr(service_module, "_SERVICE", service)
    app = FastAPI()
    register_routes(app, server)
    return TestClient(app)


def test_admin_changes_need_this_computer(service, monkeypatch):
    with admin_client(service, monkeypatch, local=False) as remote:
        listed = remote.get("/api/assistant-devices")
        assert listed.status_code == 200 and listed.json()["editable"] is False
        for method, path in (("post", "/api/assistant-devices/settings"), ("post", "/api/assistant-devices/pair"),
                             ("delete", "/api/assistant-devices/dev_x"), ("post", "/api/assistant-devices/dev_x/control"),
                             ("post", "/api/assistant-devices/dev_x/firmware")):
            assert getattr(remote, method)(path).status_code == 403, path


def test_admin_pairs_by_code(service, clients, monkeypatch):
    http, https = clients
    device = sim.Pairing()
    code = device.begin(http)
    monkeypatch.setattr(type(service), "running", property(lambda self: True))
    with admin_client(service, monkeypatch, local=True) as local:
        wrong = "000000" if code != "000000" else "111111"
        assert local.post("/api/assistant-devices/pair", json={"code": wrong}).status_code == 404
        approved = local.post("/api/assistant-devices/pair", json={"code": code, "name": "Desk"})
        assert approved.status_code == 200, approved.text
        assert approved.json()["pending"][0]["approved"] is True
        assert device.complete(https).status_code == 200
        listed = local.get("/api/assistant-devices").json()
        assert [item["name"] for item in listed["devices"]] == ["Desk"]
        assert "token_sha256" not in listed["devices"][0]


# -- the real listeners ------------------------------------------------------------


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


async def test_listeners_serve_tls_pinned_to_the_paired_ca(service):
    import httpx

    device_settings.save_settings({"https_port": free_port(), "http_port": free_port()})
    try:
        assert await service.sync(), service.error
        ports = service.settings
        async with httpx.AsyncClient(trust_env=False) as plain:
            info = (await plain.get(f"http://127.0.0.1:{ports['http_port']}/autoyou/device/v1/info")).json()
        assert info["service"] == "autoyou-device"
        context = ssl.create_default_context(cadata=service.ca_pem())
        # What the firmware does: verify the chain, expecting the name "localhost".
        async with httpx.AsyncClient(verify=context, trust_env=False) as secure:
            response = await secure.get(f"https://127.0.0.1:{ports['https_port']}/autoyou/device/v1/info",
                                        extensions={"sni_hostname": "localhost"})
        assert response.json()["server_id"] == info["server_id"]
        device_settings.save_settings({"enabled": False})
        assert not await service.sync()
        with pytest.raises(httpx.TransportError):
            async with httpx.AsyncClient(trust_env=False) as plain:
                await plain.get(f"http://127.0.0.1:{ports['http_port']}/autoyou/device/v1/info", timeout=2)
    finally:
        await service.stop()


async def test_a_busy_port_is_reported_not_fatal(service):
    blocker = socket.create_server(("127.0.0.1", 0))
    try:
        device_settings.save_settings({"https_port": blocker.getsockname()[1], "http_port": free_port()})
        assert not await service.sync()
        assert "port is not available" in service.error
    finally:
        blocker.close()
        await service.stop()


# -- the Assistant agent contract -----------------------------------------------------


async def test_device_questions_are_assistant_mode_turns(monkeypatch, tmp_path):
    """The same marker a phone wake word sets, so changes to assistant_agent apply."""
    import rest_api

    captured: Dict[str, Any] = {}

    async def fake_process(request, ai_agent_url=None, **_kwargs):
        captured["request"], captured["url"] = request, ai_agent_url
        return SimpleNamespace(response="  Sure.  ")

    monkeypatch.setattr(rest_api, "process_chat_message", fake_process)
    server = make_server(tmp_path)
    server._resolve_conversation_identity = lambda identity: identity
    server._build_conversation_metadata = lambda identity: {"conversation_session_id": identity.canonical_session_id}
    server.STATE = SimpleNamespace(main_server_port=18999)
    server.AI_AGENT_SERVER_PORT = 8081
    device = SimpleNamespace(device_id="dev_abc", name="Kitchen", kind="autoyou")
    reply = await AssistantBackend(server).ask("open example.com", device, wake="voice")
    assert reply == "Sure." and captured["url"] == "http://127.0.0.1:18999"
    request = captured["request"]
    assert request.metadata["is_transcription"] is True
    assert request.metadata["assistant_turn"]["text"] == "open example.com"
    state = rest_api._build_autoyou_state_delta_from_metadata(request.metadata)
    turn = assistant_tool.claim_turn(state, f"[voice transcript] {request.message}", "inv-1")
    assert turn is not None and turn["text"] == "open example.com" and turn["device"] == "dev_abc"
    assert request.user_id == "user::autoyou-device:dev_abc"
    assert state["autoyou_reply_target"] == {"transport": "speaker", "device": "dev_abc"}


@pytest.mark.asyncio
async def test_device_question_timeout_stops_the_model_handler(monkeypatch, tmp_path):
    import rest_api
    import shared.session_execution as execution
    from autoyou_agents.assistant_agent.device_link import turns

    manager = execution.SessionExecutionManager(queue_limit=2, default_turn_timeout_seconds=2)
    started, stopped = asyncio.Event(), asyncio.Event()

    async def fake_process(request, ai_agent_url=None):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(rest_api, "process_chat_message", fake_process)
    monkeypatch.setattr(execution, "get_session_execution_manager", lambda: manager)
    monkeypatch.setattr(turns, "AI_TURN_TIMEOUT_SECONDS", 0.1)
    server = make_server(tmp_path)
    server._resolve_conversation_identity = lambda identity: identity
    server._build_conversation_metadata = lambda identity: {}
    server.STATE = SimpleNamespace(main_server_port=18999)
    server.AI_AGENT_SERVER_PORT = 8081
    device = SimpleNamespace(device_id="synthetic-device", name="Speaker", kind="autoyou")
    with pytest.raises(asyncio.TimeoutError):
        await AssistantBackend(server).ask("Hello", device, wake="voice")
    assert started.is_set()
    await asyncio.wait_for(stopped.wait(), 1)
    await manager.shutdown()


@pytest.mark.parametrize("spoken,device,setting,value,speaker", [
    ("Please set the speaker volume to 30%.", "", "volume", "30", ""),
    ("set your volume to thirty percent", "dev_a", "volume", "30", "dev_a"),
    ("turn the volume down", "dev_a", "volume", "down", "dev_a"),
    ("louder please", "dev_a", "volume", "up", "dev_a"),
    ("set the kitchen speaker volume to 80", "dev_a", "volume", "80", "kitchen"),
    ("dim the screen", "dev_a", "brightness", "down", "dev_a"),
    ("set brightness to 40 percent", "dev_a", "brightness", "40", "dev_a"),
    ("switch to dark mode", "dev_a", "theme", "dark", "dev_a"),
    ("mute yourself", "dev_a", "volume", "0", "dev_a"),
])
def test_speaker_requests_are_planned(spoken, device, setting, value, speaker):
    plan = assistant_tool.plan_request(spoken, speaker_device=device)
    assert (plan.route, plan.setting, plan.value, plan.speaker) == (assistant_tool.ROUTE_SPEAKER, setting, value, speaker)


@pytest.mark.parametrize("spoken,device", [
    ("set the volume to 30", ""),  # not from a speaker and none named
    ("turn up the volume on my computer", "dev_a"),
    ("who sang turn it down for what in 2013 and why was it popular", "dev_a"),
    ("what is the volume of a sphere with radius 3", "dev_a"),
    ("remind me to buy speakers at 5", "dev_a"),
    ("open example.com and read the title", "dev_a"),
])
def test_other_requests_are_not_speaker_steps(spoken, device):
    assert assistant_tool.plan_request(spoken, speaker_device=device).route != assistant_tool.ROUTE_SPEAKER


def test_announcements_are_planned():
    plan = assistant_tool.plan_request("Announce dinner is ready on the kitchen speaker.")
    assert (plan.setting, plan.message, plan.speaker) == ("announce", "dinner is ready", "kitchen")
    plan = assistant_tool.plan_request("announce on all speakers that the bus is here")
    assert (plan.setting, plan.message, plan.speaker) == ("announce", "the bus is here", "")


async def test_speaker_steps_report_what_happened():
    class Speakers:
        def __init__(self):
            self.calls = []

        async def control_speaker(self, setting, value, device):
            self.calls.append((setting, value, device))
            return {"success": True, "speaker": "Kitchen", setting: int(value)}

        async def adjust_speaker(self, setting, direction, device):
            return {"success": False, "reply": "That speaker is not connected right now."}

        async def announce(self, text, device):
            return {"success": True, "speaker": "Kitchen"}

    speakers = Speakers()
    plan = assistant_tool.plan_request("set your volume to 30", speaker_device="dev_a")
    result = await assistant_tool.run_plan(plan, speakers=speakers)
    assert result == {"status": "success", "reply": "Volume set to 30 percent."}
    assert speakers.calls == [("volume", "30", "dev_a")]
    quieter = await assistant_tool.run_plan(
        assistant_tool.plan_request("quieter", speaker_device="dev_a"), speakers=speakers)
    assert quieter["reply"] == "That speaker is not connected right now."


async def test_adjusting_steps_from_the_reported_level(monkeypatch):
    from autoyou_agents.assistant_agent.device_link import worker

    sent = []

    async def fake_request(method, path, payload=None):
        if path == "devices":
            return {"success": True, "default": "dev_b", "devices": [
                {"device_id": "dev_a", "name": "Desk", "online": True, "status": {"volume": 10}},
                {"device_id": "dev_b", "name": "Kitchen", "online": True, "status": {"volume": 95}},
            ]}
        sent.append(payload)
        return {"success": True, "device": "x"}

    monkeypatch.setattr(worker, "_request", fake_request)
    assert (await worker.adjust_speaker("volume", "up", ""))["volume"] == 100
    assert (await worker.adjust_speaker("volume", "down", "desk"))["volume"] == 0
    assert [item["arguments"] for item in sent] == [{"volume": 100}, {"volume": 0}]


def test_reminders_from_a_speaker_target_that_speaker():
    from shared.adk_state import derive_reply_target_from_owner_key, normalize_reply_target

    target = {"transport": "speaker", "device": "dev_abc"}
    assert normalize_reply_target(target) == target
    assert normalize_reply_target({"transport": "speaker"}) is None
    assert derive_reply_target_from_owner_key("autoyou-device:dev_abc") == target


async def test_scheduled_message_is_spoken_on_the_speaker(service, monkeypatch):
    from autoyou_agents.assistant_agent.device_link import service as service_module
    from shared import scheduler_service

    spoken: List[Any] = []

    async def announce(device_id, text):
        spoken.append((device_id, text))

    monkeypatch.setattr(scheduler_service, "_get_runtime_server_module", lambda: service.server)
    monkeypatch.setattr(service_module, "_SERVICE", None)
    off = await scheduler_service._deliver_reply_target_message(
        {"transport": "speaker", "device": "dev_abc"}, "Check the oven.")
    assert off == {"status": "error", "message": "Speaker devices are turned off."}
    monkeypatch.setattr(service_module, "_SERVICE", service)
    monkeypatch.setattr(type(service), "running", property(lambda self: True))
    monkeypatch.setattr(service.hub, "announce", announce)
    service._loop = asyncio.get_running_loop()
    sent = await scheduler_service._deliver_reply_target_message(
        {"transport": "speaker", "device": "dev_abc"}, "Check the oven.")
    assert sent["status"] == "success" and spoken == [("dev_abc", "Check the oven.")]


def test_assistant_agent_offers_speaker_tools():
    from autoyou_agents.assistant_agent.agent import create_assistant_agent

    agent = create_assistant_agent("ollama_chat/qwen3.5:4b")
    names = {getattr(tool, "__name__", getattr(tool, "name", "")) for tool in agent.tools}
    assert {"assistant_list_speakers", "assistant_set_speaker", "assistant_announce_on_speaker"} <= names


async def test_worker_tools_say_when_speakers_are_off(monkeypatch, tmp_path):
    from autoyou_agents.assistant_agent.device_link import worker

    monkeypatch.setenv(device_settings.DIR_ENV, str(tmp_path / "off"))
    assert (await worker.list_speakers())["status"] == "off"
    assert (await worker.control_speaker("colour", "red"))["success"] is False


def test_speech_text_is_cleaned_and_split():
    reply = "## Today\n- **Rain** at 3.5 mm, see [the map](https://example.com/x) 🌧️.\n```py\nx=1\n```"
    parts = protocol.sentences(reply)
    text = " ".join(parts)
    assert "*" not in text and "http" not in text and "x=1" not in text and "🌧" not in text
    assert "3.5 mm" in text and "the map" in text
    assert all(len(part) <= protocol.MAX_SENTENCE_CHARS for part in protocol.sentences("word " * 400))


def test_binary_framing_round_trip():
    for version in (1, 2, 3):
        assert protocol.opus_payload(protocol.wrap_opus(b"abc", version, 5), version) == b"abc"
    assert protocol.opus_payload(b"\x00\x02" + b"\0" * 4, 2) == b""
