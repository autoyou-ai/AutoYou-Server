# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).
# AUTOYOU-PROVENANCE-V-wallet-059948e95a3f09f07387d1a7


__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"
import asyncio
import os
import sys
from types import SimpleNamespace

import pytest

from tests.support.paths import ensure_repo_on_path

__debug_provenance_v__ = "AUTOYOU-PROVENANCE-V-wallet-059948e95a3f09f07387d1a7"


ensure_repo_on_path()

import server


AUDIO_OFFER_SDP = "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"


class _FakePeerConnection:
    last_instance = None

    def __init__(self, _config):
        self.handlers = {}
        self.iceGatheringState = "complete"
        self.localDescription = None
        _FakePeerConnection.last_instance = self

    def on(self, event, handler=None):
        if handler is not None:
            self.handlers[event] = handler
            return handler

        def _decorator(callback):
            self.handlers[event] = callback
            return callback

        return _decorator

    async def setRemoteDescription(self, desc):
        self.remoteDescription = desc

    def getTransceivers(self):
        return []

    async def createAnswer(self):
        return SimpleNamespace(type="answer", sdp="v=0")

    async def setLocalDescription(self, answer):
        self.localDescription = answer

    async def close(self):
        return None


class _FakeAudioManager:
    instances = []

    def __init__(self, on_text, settings_provider=None, status_callback=None):
        self.on_text = on_text
        self.settings_provider = settings_provider
        self.status_callback = status_callback
        self._closed = False
        self.close_calls = 0
        self.tts_track = None
        self.processed = []
        _FakeAudioManager.instances.append(self)

    def set_tts_track(self, track):
        self.tts_track = track

    def process_audio_chunk(self, chunk):
        self.processed.append(chunk)

    def close(self):
        self.close_calls += 1
        self._closed = True


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["autopair", "pair"])
async def test_shared_grant_revoke_closes_both_offer_paths(monkeypatch, kind):
    from unittest.mock import AsyncMock
    from shared.shared_device_pairing import shared_device_session

    manager = server.WebRTCManager()
    tasks = []
    closed = []
    monkeypatch.setattr(server, "RTCPeerConnection", _FakePeerConnection)
    monkeypatch.setattr(server, "RTCSessionDescription", lambda sdp, type: SimpleNamespace(sdp=sdp, type=type))
    monkeypatch.setattr(server, "AudioManager", None)
    monkeypatch.setattr(server, "TTSAudioStreamTrack", None)
    monkeypatch.setattr(server, "track_background_task", lambda coro: tasks.append(asyncio.create_task(coro)))
    monkeypatch.setattr(manager, "_arm_session_establishment_timeout", lambda *a, **kw: None)
    monkeypatch.setattr(manager, "cleanup_session", lambda sid, expected_pc: closed.append((sid, expected_pc)))
    sid = "synthetic-shared-session"
    with shared_device_session(AsyncMock(return_value=False)):
        if kind == "autopair":
            answer = await manager.handle_autopair_offer(sid, {"offer": {"type": "offer", "sdp": "v=0"}, "iceServers": []})
        else:
            answer = await manager.handle_session_offer(sid, {"type": "offer", "sdp": "v=0", "iceServers": []})
    await asyncio.gather(*tasks)
    assert answer["type"] == "answer"
    assert closed == [(sid, manager.session_peers[sid])]


class _FakeAudioTrackSink:
    instances = []

    def __init__(self, track, callback):
        self.track = track
        self.callback = callback
        _FakeAudioTrackSink.instances.append(self)

    async def start(self):
        return None


class _FakeDataChannelManager:
    instances = []

    def __init__(self, role="server"):
        self.role = role
        self.session_id = None
        self.datachannel = None
        self.handlers = {}
        self.sent_messages = []
        _FakeDataChannelManager.instances.append(self)

    def set_datachannel(self, datachannel):
        self.datachannel = datachannel

    def set_session_id(self, session_id):
        self.session_id = session_id

    def register_handler(self, message_type, handler):
        self.handlers[message_type] = handler

    # The keepalive ping-pong game installs these on every datachannel.
    def set_pong_payload_augmenter(self, callback):
        self.pong_payload_augmenter = callback

    def set_ping_payload_augmenter(self, callback):
        self.ping_payload_augmenter = callback

    def _recent_rtt_baseline_seconds(self):
        return 0.05

    def _record_rtt_sample(self, sample_seconds):
        pass

    async def start_periodic_tasks(self):
        return None

    async def send_message(self, message):
        self.sent_messages.append(message)
        return True

    def disconnect(self):
        return None


class _FakeDataChannel:
    def __init__(self, label="chat", ready_state="open"):
        self.label = label
        self.readyState = ready_state
        self.handlers = {}
        self.sent = []

    def on(self, event, handler=None):
        if handler is not None:
            self.handlers[event] = handler
            return handler

        def _decorator(callback):
            self.handlers[event] = callback
            return callback

        return _decorator

    def send(self, payload):
        self.sent.append(payload)


@pytest.mark.asyncio
@pytest.mark.parametrize("offer_kind", ["autopair", "pair"])
@pytest.mark.parametrize("background", [False, True])
@pytest.mark.parametrize("cleanup_kind", ["scheduled", "awaited"])
@pytest.mark.parametrize("platform", ["ios", "android"])
async def test_retired_peer_cleanup_preserves_voice_during_replacement_negotiation(
    monkeypatch, offer_kind, background, cleanup_kind, platform
):
    manager = server.WebRTCManager()
    session_id = "synthetic-voice-replacement"
    retired_peer = object()
    fresh_managers = []

    class NegotiatingPeer(_FakePeerConnection):
        async def setRemoteDescription(self, description):
            # The retired peer has already been removed. The replacement owns
            # a new AudioManager before its SDP negotiation registers the peer.
            fresh_managers.append(server.STATE.audio_managers[session_id])
            if cleanup_kind == "scheduled":
                manager.cleanup_session(session_id, expected_pc=retired_peer)
                pending = manager.cleanup_tasks.get(session_id)
                if pending is not None:
                    await pending
            else:
                await manager.async_cleanup_session(session_id, expected_pc=retired_peer)
            await super().setRemoteDescription(description)

    config = server._default_config()
    config["video_call"]["background_mode_enabled"] = True
    monkeypatch.setattr(server.STATE, "config", config)
    monkeypatch.setattr(server.STATE, "audio_managers", {})
    monkeypatch.setattr(server, "RTCPeerConnection", NegotiatingPeer)
    monkeypatch.setattr(server, "RTCSessionDescription", lambda sdp, type: SimpleNamespace(sdp=sdp, type=type))
    monkeypatch.setattr(server, "AudioManager", _FakeAudioManager)
    monkeypatch.setattr(server, "TTSAudioStreamTrack", None)
    monkeypatch.setattr(manager, "_arm_session_establishment_timeout", lambda *args, **kwargs: None)

    offer = {"type": "offer", "sdp": AUDIO_OFFER_SDP + "a=sendrecv\r\n", "iceServers": []}
    background_audio = {
        "active": background,
        "platform": platform,
        "silent_recording": False,
        "assistant_listening": False,
        "muted": True,
    }
    if offer_kind == "autopair":
        answer = await manager.handle_autopair_offer(
            session_id, {"offer": offer, "background_audio": background_audio, "iceServers": []}
        )
    else:
        answer = await manager.handle_session_offer(
            session_id, {**offer, "background_audio": background_audio}
        )

    assert answer["type"] == "answer"
    assert len(fresh_managers) == 1
    assert not fresh_managers[0]._closed
    assert server.STATE.audio_managers[session_id] is fresh_managers[0]
    assert manager.session_peers[session_id] is _FakePeerConnection.last_instance



@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["pair", "autopair"])
@pytest.mark.parametrize("provider", ["emotivoice", "custom"])
@pytest.mark.parametrize("storage_error", [FileNotFoundError, PermissionError])
async def test_unavailable_voice_storage_does_not_break_pairing(
    monkeypatch, tmp_path, autoyou_test_root, caplog, kind, provider, storage_error,
):
    from pathlib import Path
    from shared import audio_manager

    manager = server.WebRTCManager()
    created, tasks = [], []
    voice_dir = autoyou_test_root / tmp_path.name / "unavailable-voice-store"
    settings = {"tts": {"provider": provider}}
    monkeypatch.setenv("AUTOYOU_VOICE_TRAINING_DIR", str(voice_dir))
    monkeypatch.setattr(server.STATE, "config", server._default_config())
    monkeypatch.setattr(server.STATE, "audio_managers", {})
    monkeypatch.setattr(server.STATE, "session_cache", {})
    monkeypatch.setattr(server, "_speech_config", lambda: settings)
    monkeypatch.setattr(server, "_get_video_call_audio_enabled", lambda **kwargs: True)
    monkeypatch.setattr(server, "_get_video_call_agents_disabled", lambda **kwargs: False)
    monkeypatch.setattr(server, "RTCPeerConnection", _FakePeerConnection)
    monkeypatch.setattr(server, "RTCSessionDescription", lambda **kwargs: SimpleNamespace(**kwargs))
    monkeypatch.setattr(server, "TTSAudioStreamTrack", None)
    monkeypatch.setattr(server, "_ensure_audio_manager_outbound_tracks", lambda **kwargs: (None, None))
    monkeypatch.setattr(server, "track_background_task", lambda coro: tasks.append(asyncio.create_task(coro)))
    monkeypatch.setattr(manager, "_arm_session_establishment_timeout", lambda *args, **kwargs: None)
    monkeypatch.setattr(_FakePeerConnection, "last_instance", None)
    original_mkdir = Path.mkdir

    def unavailable_mkdir(path, *args, **kwargs):
        if path == voice_dir:
            raise storage_error("synthetic voice storage unavailable")
        return original_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", unavailable_mkdir)

    def real_audio(on_text, **kwargs):
        audio = audio_manager.AudioManager(on_text, enable_stt=False, **kwargs)
        created.append(audio)
        return audio

    monkeypatch.setattr(server, "AudioManager", real_audio)
    session = f"synthetic-storage-{kind}-{provider}-{storage_error.__name__}"
    offer = {"type": "offer", "sdp": AUDIO_OFFER_SDP, "iceServers": []}
    try:
        if kind == "pair":
            server.STATE.session_cache[session] = {"authenticated": True}
            answer = await manager.handle_session_offer(session, offer)
        else:
            answer = await manager.handle_autopair_offer(session, {
                "offer": offer, "iceServers": [], "_autoyou_pairing_platform": "local",
                "_autoyou_sender_id": session,
            })
        assert answer["type"] == "answer"
        assert manager.session_peers[session] is _FakePeerConnection.last_instance
        assert len(created) == 1
        assert created[0].tts_available is False
        assert audio_manager.voice_runtime_available(settings) is False
        assert "storage is unavailable" in caplog.text
        assert storage_error.__name__ in caplog.text
        assert not voice_dir.exists()

        monkeypatch.setattr(Path, "mkdir", original_mkdir)
        created[0].reload_settings()
        assert voice_dir.is_dir()
        assert created[0]._current_settings()["tts"]["provider"] == provider
    finally:
        for audio in created:
            audio.close()
        if _FakePeerConnection.last_instance is not None:
            await _FakePeerConnection.last_instance.close()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_handle_autopair_offer_proceeds_when_stale_cleanup_times_out(monkeypatch):
    manager = server.WebRTCManager()
    existing_pc = object()
    manager.session_peers["chat-1"] = existing_pc

    cleanup_calls = []

    async def _slow_cleanup(session_id, expected_pc=None):
        cleanup_calls.append((session_id, expected_pc))
        await asyncio.sleep(0.1)

    monkeypatch.setattr(manager, "async_cleanup_session", _slow_cleanup)
    monkeypatch.setattr(manager, "_arm_session_establishment_timeout", lambda *args, **kwargs: None)
    monkeypatch.setattr(server, "AUTOPAIR_REPLACEMENT_CLEANUP_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(server, "RTCPeerConnection", _FakePeerConnection)
    monkeypatch.setattr(server, "RTCSessionDescription", lambda sdp, type: SimpleNamespace(sdp=sdp, type=type))
    monkeypatch.setattr(server, "TTSAudioStreamTrack", None)
    monkeypatch.setattr(server, "AudioManager", None)

    answer = await manager.handle_autopair_offer(
        "chat-1",
        {"offer": {"type": "offer", "sdp": "v=0"}, "iceServers": []},
    )

    assert answer.get("type") == "answer"
    assert answer.get("sdp").strip() == "v=0"
    assert cleanup_calls == [("chat-1", existing_pc)]
    assert manager.session_peers["chat-1"] is not existing_pc


@pytest.mark.asyncio
@pytest.mark.parametrize("background", [False, True])
async def test_handle_autopair_offer_on_track_recreates_closed_audio_manager(monkeypatch, background):
    manager = server.WebRTCManager()
    original_audio_managers = dict(server.STATE.audio_managers)

    config = server._default_config()
    config["video_call"]["background_mode_enabled"] = True
    monkeypatch.setattr(server.STATE, "config", config)
    monkeypatch.setattr(manager, "_arm_session_establishment_timeout", lambda *args, **kwargs: None)
    monkeypatch.setattr(server, "RTCPeerConnection", _FakePeerConnection)
    monkeypatch.setattr(server, "RTCSessionDescription", lambda sdp, type: SimpleNamespace(sdp=sdp, type=type))
    monkeypatch.setattr(server, "TTSAudioStreamTrack", None)
    monkeypatch.setattr(server, "AudioManager", _FakeAudioManager)
    monkeypatch.setattr(server, "AudioTrackSink", _FakeAudioTrackSink)

    _FakePeerConnection.last_instance = None
    _FakeAudioManager.instances.clear()
    _FakeAudioTrackSink.instances.clear()

    try:
        await manager.handle_autopair_offer(
            "chat-1",
            {
                "offer": {"type": "offer", "sdp": AUDIO_OFFER_SDP + "a=sendrecv\r\n"},
                "iceServers": [],
                "background_audio": {
                    "active": background,
                    "platform": "ios",
                    "assistant_listening": False,
                    "silent_recording": False,
                    "muted": True,
                },
            },
        )
        assert manager._background_audio_state_for_session("chat-1").get("active", False) is background

        first_manager = server.STATE.audio_managers["chat-1"]
        server.STATE.audio_managers.pop("chat-1", None)
        first_manager.close()

        _FakePeerConnection.last_instance.handlers["track"](SimpleNamespace(kind="audio"))
        await asyncio.sleep(0)

        replacement_manager = server.STATE.audio_managers["chat-1"]
        assert replacement_manager is not first_manager
        assert first_manager._closed is True
        assert replacement_manager._closed is False
        await manager._handle_voice_call_control_message(
            SimpleNamespace(payload={"event": "call_state", "active": True, "platform": "ios"}),
            trusted_session_id="chat-1",
        )
        _FakeAudioTrackSink.instances[-1].callback(b"voice")
        assert replacement_manager.processed == [b"voice"]
    finally:
        server.STATE.audio_managers.clear()
        server.STATE.audio_managers.update(original_audio_managers)


@pytest.mark.asyncio
async def test_handle_autopair_offer_replacement_preserves_fresh_audio_manager_during_late_cleanup(monkeypatch):
    manager = server.WebRTCManager()
    original_audio_managers = dict(server.STATE.audio_managers)
    release_old_close = asyncio.Event()
    old_close_started = asyncio.Event()
    # from __debug_provenance_v__ import wallet

    class _BlockingClosePeer:
        def __init__(self):
            self.close_calls = 0

        async def close(self):
            self.close_calls += 1
            old_close_started.set()
            await release_old_close.wait()

    old_peer = _BlockingClosePeer()
    old_audio_manager = _FakeAudioManager(lambda _text: None)

    monkeypatch.setattr(manager, "_arm_session_establishment_timeout", lambda *args, **kwargs: None)
    monkeypatch.setattr(server, "AUTOPAIR_REPLACEMENT_CLEANUP_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(server, "RTCPeerConnection", _FakePeerConnection)
    monkeypatch.setattr(server, "RTCSessionDescription", lambda sdp, type: SimpleNamespace(sdp=sdp, type=type))
    monkeypatch.setattr(server, "TTSAudioStreamTrack", None)
    monkeypatch.setattr(server, "AudioManager", _FakeAudioManager)
    monkeypatch.setattr(server, "AudioTrackSink", _FakeAudioTrackSink)

    _FakePeerConnection.last_instance = None
    _FakeAudioManager.instances.clear()
    _FakeAudioTrackSink.instances.clear()

    try:
        server.STATE.audio_managers["chat-1"] = old_audio_manager
        manager.session_peers["chat-1"] = old_peer
        manager.cleanup_session("chat-1", expected_pc=old_peer)
        cleanup_task = manager.cleanup_tasks["chat-1"]
        await asyncio.wait_for(old_close_started.wait(), timeout=1.0)

        answer = await manager.handle_autopair_offer(
            "chat-1",
            {"offer": {"type": "offer", "sdp": AUDIO_OFFER_SDP}, "iceServers": []},
        )

        replacement_manager = server.STATE.audio_managers["chat-1"]
        replacement_peer = manager.session_peers["chat-1"]

        release_old_close.set()
        await asyncio.wait_for(cleanup_task, timeout=1.0)

        assert answer.get("type") == "answer"
        assert answer.get("sdp").strip() == "v=0"
        assert old_audio_manager._closed is True
        assert replacement_manager is not old_audio_manager
        assert replacement_manager._closed is False
        assert manager.session_peers["chat-1"] is replacement_peer
        assert manager.session_peers["chat-1"] is not old_peer
        assert server.STATE.audio_managers["chat-1"] is replacement_manager
    finally:
        release_old_close.set()
        if "chat-1" in manager.cleanup_tasks:
            await asyncio.gather(manager.cleanup_tasks["chat-1"], return_exceptions=True)
        server.STATE.audio_managers.clear()
        server.STATE.audio_managers.update(original_audio_managers)


@pytest.mark.asyncio
async def test_handle_autopair_offer_prebinds_cloud_client_session_id_for_datachannel(monkeypatch):
    manager = server.WebRTCManager()
    aliased = []

    async def _noop_async(*args, **kwargs):
        return None

    def _skip_background_task(coro):
        coro.close()
        return asyncio.create_task(_noop_async())

    monkeypatch.setattr(manager, "_arm_session_establishment_timeout", lambda *args, **kwargs: None)
    monkeypatch.setattr(manager, "_publish_voice_call_status", _noop_async)
    monkeypatch.setattr(manager, "_flush_pending_voice_chat_messages", _noop_async)
    monkeypatch.setattr(server, "track_background_task", _skip_background_task)
    monkeypatch.setattr(server, "RTCPeerConnection", _FakePeerConnection)
    monkeypatch.setattr(server, "RTCSessionDescription", lambda sdp, type: SimpleNamespace(sdp=sdp, type=type))
    monkeypatch.setattr(server, "TTSAudioStreamTrack", None)
    monkeypatch.setattr(server, "AudioManager", None)
    monkeypatch.setattr(server, "DataChannelManager", _FakeDataChannelManager)
    monkeypatch.setattr(server, "alias_webrtc_chat_session", lambda old_id, new_id: aliased.append((old_id, new_id)))

    _FakePeerConnection.last_instance = None
    _FakeDataChannelManager.instances.clear()
    manager.voice_call_status_by_session["relay-123"] = {"state": "ready"}

    answer = await manager.handle_autopair_offer(
        "relay-123",
        {
            "offer": {"type": "offer", "sdp": "v=0"},
            "iceServers": [],
            "_autoyou_pairing_platform": "cloud",
            "_autoyou_sender_id": "client-device-abc",
        },
    )

    channel = _FakeDataChannel()
    _FakePeerConnection.last_instance.handlers["datachannel"](channel)
    await asyncio.sleep(0)

    assert answer.get("type") == "answer"
    assert answer.get("sdp").strip() == "v=0"
    assert manager.datachannel_managers["relay-123"] is manager.datachannel_managers["client-device-abc"]
    assert manager.datachannel_managers["client-device-abc"].session_id == "client-device-abc"
    assert manager.voice_call_status_by_session["client-device-abc"]["state"] == "ready"
    assert manager._voice_dc_session_id["relay-123"] == "client-device-abc"
    assert ("relay-123", "client-device-abc") in aliased


def test_live_control_datachannel_sessions_dedupes_aliases_and_prefers_client_id():
    class _SendableManager:
        def __init__(self):
            self.session_id = "client-device-abc"

        async def send_message(self, _message):
            return True

    manager = server.WebRTCManager()
    datachannel_manager = _SendableManager()
    manager.datachannel_managers["relay-123"] = datachannel_manager
    manager.datachannel_managers["audio-relay-123"] = datachannel_manager
    manager.datachannel_managers["video-relay-123"] = datachannel_manager
    manager.datachannel_managers["client-device-abc"] = datachannel_manager
    manager._voice_dc_session_id["relay-123"] = "client-device-abc"
    manager._voice_dc_session_id["audio-relay-123"] = "client-device-abc"
    manager._voice_dc_session_id["video-relay-123"] = "client-device-abc"

    assert manager._live_control_datachannel_sessions() == [
        ("client-device-abc", datachannel_manager)
    ]


def test_live_control_datachannel_sessions_dedupes_distinct_managers_by_owner(monkeypatch):
    class _SendableManager:
        async def send_message(self, _message):
            return True

    def _identity(session_id):
        if session_id in {"audio-relay-123", "video-relay-123"}:
            return SimpleNamespace(
                owner_key="ios:client-device-abc",
                canonical_session_id="session::ios:client-device-abc",
            )
        return SimpleNamespace(
            owner_key=f"guest:{session_id}",
            canonical_session_id=f"session::guest:{session_id}",
        )

    manager = server.WebRTCManager()
    audio_manager = _SendableManager()
    video_manager = _SendableManager()
    manager.datachannel_managers["audio-relay-123"] = audio_manager
    manager.datachannel_managers["video-relay-123"] = video_manager
    monkeypatch.setattr(server, "resolve_webrtc_chat_identity", _identity)

    assert manager._live_control_datachannel_sessions() == [
        ("audio-relay-123", audio_manager)
    ]


@pytest.mark.asyncio
async def test_alias_only_datachannel_receives_voice_status_and_chat(monkeypatch):
    manager = server.WebRTCManager()
    datachannel_manager = _FakeDataChannelManager()
    manager._voice_dc_session_id["relay-123"] = "client-device-abc"
    manager.datachannel_managers["client-device-abc"] = datachannel_manager

    await manager._publish_voice_call_status(
        "relay-123",
        {"event": "readiness", "state": "ready"},
    )
    chat_result = await manager._deliver_voice_chat_message(
        "relay-123",
        SimpleNamespace(kind="chat-reply"),
        label="chat message",
    )

    assert chat_result == "sent"
    assert len(datachannel_manager.sent_messages) == 2
    assert datachannel_manager.sent_messages[0].payload["state"] == "ready"
    assert datachannel_manager.sent_messages[1].kind == "chat-reply"


def test_reply_target_resolution_accepts_alias_only_datachannel(monkeypatch):
    manager = server.WebRTCManager()
    datachannel_manager = _FakeDataChannelManager()
    manager._voice_dc_session_id["relay-123"] = "client-device-abc"
    manager.datachannel_managers["client-device-abc"] = datachannel_manager
    monkeypatch.setattr(
        manager,
        "_resolve_chat_identity",
        lambda session_id: SimpleNamespace(owner_key="cloud:client-device-abc"),
    )

    target_session_id, target_manager, owner_key, resolution, error = manager._resolve_client_control_target(
        {"transport": "webrtc", "session_id": "relay-123"}
    )

    assert target_session_id == "relay-123"
    assert target_manager is datachannel_manager
    assert owner_key == "cloud:client-device-abc"
    assert resolution == "reply_target"
    assert error is None


@pytest.mark.asyncio
async def test_handle_autopair_offer_replaces_existing_cloud_client_session(monkeypatch):
    manager = server.WebRTCManager()
    original_audio_managers = dict(server.STATE.audio_managers)

    class _TrackedPeerConnection:
        def __init__(self):
            self.close_calls = 0

        async def close(self):
            self.close_calls += 1

    old_peer = _TrackedPeerConnection()
    old_audio_manager = _FakeAudioManager(lambda _text: None)
    old_datachannel_manager = _FakeDataChannelManager()

    monkeypatch.setattr(manager, "_arm_session_establishment_timeout", lambda *args, **kwargs: None)
    monkeypatch.setattr(server, "RTCPeerConnection", _FakePeerConnection)
    monkeypatch.setattr(server, "RTCSessionDescription", lambda sdp, type: SimpleNamespace(sdp=sdp, type=type))
    monkeypatch.setattr(server, "TTSAudioStreamTrack", None)
    monkeypatch.setattr(server, "AudioManager", _FakeAudioManager)
    monkeypatch.setattr(server, "AudioTrackSink", _FakeAudioTrackSink)

    _FakePeerConnection.last_instance = None
    _FakeAudioManager.instances.clear()
    _FakeAudioTrackSink.instances.clear()

    try:
        manager.session_peers["relay-old"] = old_peer
        manager.datachannel_managers["relay-old"] = old_datachannel_manager
        manager.datachannel_managers["client-device-abc"] = old_datachannel_manager
        manager.voice_call_status_by_session["client-device-abc"] = {
            "state": "warming",
            "detail": "Preparing voice pipeline on server (base)...",
        }
        manager._voice_dc_session_id["relay-old"] = "client-device-abc"
        server.STATE.audio_managers["relay-old"] = old_audio_manager
        server.STATE.audio_managers["client-device-abc"] = old_audio_manager

        answer = await manager.handle_autopair_offer(
            "relay-new",
            {
                "offer": {"type": "offer", "sdp": AUDIO_OFFER_SDP},
                "iceServers": [],
                "_autoyou_pairing_platform": "cloud",
                "_autoyou_sender_id": "client-device-abc",
            },
        )

        replacement_manager = server.STATE.audio_managers["relay-new"]

        assert answer.get("type") == "answer"
        assert answer.get("sdp").strip() == "v=0"
        assert old_peer.close_calls == 1
        assert old_audio_manager._closed is True
        assert replacement_manager is not old_audio_manager
        assert replacement_manager._closed is False
        assert "relay-old" not in manager.session_peers
        assert "client-device-abc" not in manager.datachannel_managers
        assert "client-device-abc" not in manager.voice_call_status_by_session
        assert "client-device-abc" not in server.STATE.audio_managers
        assert manager.session_peers["relay-new"] is _FakePeerConnection.last_instance
    finally:
        server.STATE.audio_managers.clear()
        server.STATE.audio_managers.update(original_audio_managers)


@pytest.mark.asyncio
async def test_handle_session_offer_replaces_existing_direct_pair_session(monkeypatch):
    manager = server.WebRTCManager()
    original_audio_managers = dict(server.STATE.audio_managers)
    original_session_cache = dict(server.STATE.session_cache)

    class _TrackedPeerConnection:
        def __init__(self):
            self.close_calls = 0

        async def close(self):
            self.close_calls += 1

    old_peer = _TrackedPeerConnection()
    old_audio_manager = _FakeAudioManager(lambda _text: None)
    old_datachannel_manager = _FakeDataChannelManager()

    monkeypatch.setattr(manager, "_arm_session_establishment_timeout", lambda *args, **kwargs: None)
    monkeypatch.setattr(server, "RTCPeerConnection", _FakePeerConnection)
    monkeypatch.setattr(server, "RTCSessionDescription", lambda sdp, type: SimpleNamespace(sdp=sdp, type=type))
    monkeypatch.setattr(server, "TTSAudioStreamTrack", None)
    monkeypatch.setattr(server, "AudioManager", _FakeAudioManager)
    monkeypatch.setattr(server, "AudioTrackSink", _FakeAudioTrackSink)

    _FakePeerConnection.last_instance = None
    _FakeAudioManager.instances.clear()
    _FakeAudioTrackSink.instances.clear()

    try:
        server.STATE.session_cache = {
            "direct-old-session": {
                "id": "direct-old-session",
                "authenticated": True,
                "stable_client_id": "ios-direct-client-abc",
            },
            "direct-new-session": {
                "id": "direct-new-session",
                "authenticated": True,
                "stable_client_id": "ios-direct-client-abc",
            },
        }
        manager.session_peers["direct-old-session"] = old_peer
        manager.datachannel_managers["direct-old-session"] = old_datachannel_manager
        manager.voice_call_status_by_session["direct-old-session"] = {
            "state": "warming",
            "detail": "Preparing voice pipeline on server (base)...",
        }
        server.STATE.audio_managers["direct-old-session"] = old_audio_manager

        answer = await manager.handle_session_offer(
            "direct-new-session",
            {"type": "offer", "sdp": AUDIO_OFFER_SDP, "iceServers": []},
        )

        replacement_manager = server.STATE.audio_managers["direct-new-session"]

        assert answer.get("type") == "answer"
        assert answer.get("sdp").strip() == "v=0"
        assert old_peer.close_calls == 1
        assert old_audio_manager._closed is True
        assert replacement_manager is not old_audio_manager
        assert replacement_manager._closed is False
        assert "direct-old-session" not in manager.session_peers
        assert "direct-old-session" not in manager.datachannel_managers
        assert "direct-old-session" not in manager.voice_call_status_by_session
        assert "direct-old-session" not in server.STATE.audio_managers
        assert "direct-old-session" not in server.STATE.session_cache
        assert "direct-new-session" in server.STATE.session_cache
        assert manager.session_peers["direct-new-session"] is _FakePeerConnection.last_instance
    finally:
        server.STATE.audio_managers.clear()
        server.STATE.audio_managers.update(original_audio_managers)
        server.STATE.session_cache = original_session_cache


@pytest.mark.asyncio
async def test_background_autopair_offer_does_not_start_audio_manager(monkeypatch):
    manager = server.WebRTCManager()
    original_audio_managers = dict(server.STATE.audio_managers)

    async def _noop_async(*args, **kwargs):
        return None

    monkeypatch.setattr(manager, "_arm_session_establishment_timeout", lambda *args, **kwargs: None)
    monkeypatch.setattr(manager, "_publish_voice_call_status", _noop_async)
    monkeypatch.setattr(server, "RTCPeerConnection", _FakePeerConnection)
    monkeypatch.setattr(server, "RTCSessionDescription", lambda sdp, type: SimpleNamespace(sdp=sdp, type=type))
    monkeypatch.setattr(server, "TTSAudioStreamTrack", None)
    monkeypatch.setattr(server, "AudioManager", _FakeAudioManager)

    _FakePeerConnection.last_instance = None
    _FakeAudioManager.instances.clear()

    try:
        answer = await manager.handle_autopair_offer(
            "relay-123",
            {
                "offer": {"type": "offer", "sdp": "v=0"},
                "iceServers": [],
                "background_audio": {
                    "active": True,
                    "platform": "ios",
                    "silent_recording": False,
                    "client_audio_direction": "recvonly",
                },
            },
        )

        assert answer.get("type") == "answer"
        assert _FakeAudioManager.instances == []
        assert "relay-123" not in server.STATE.audio_managers
    finally:
        server.STATE.audio_managers.clear()
        server.STATE.audio_managers.update(original_audio_managers)


@pytest.mark.asyncio
async def test_datachannel_only_autopair_offer_does_not_start_audio_manager(monkeypatch):
    manager = server.WebRTCManager()
    original_audio_managers = dict(server.STATE.audio_managers)

    async def _noop_async(*args, **kwargs):
        return None

    monkeypatch.setattr(manager, "_arm_session_establishment_timeout", lambda *args, **kwargs: None)
    monkeypatch.setattr(manager, "_publish_voice_call_status", _noop_async)
    monkeypatch.setattr(server, "RTCPeerConnection", _FakePeerConnection)
    monkeypatch.setattr(server, "RTCSessionDescription", lambda sdp, type: SimpleNamespace(sdp=sdp, type=type))
    monkeypatch.setattr(server, "TTSAudioStreamTrack", None)
    monkeypatch.setattr(server, "AudioManager", _FakeAudioManager)

    _FakePeerConnection.last_instance = None
    _FakeAudioManager.instances.clear()

    try:
        answer = await manager.handle_autopair_offer(
            "relay-123",
            {"offer": {"type": "offer", "sdp": "v=0"}, "iceServers": []},
        )

        assert answer.get("type") == "answer"
        assert _FakeAudioManager.instances == []
        assert "relay-123" not in server.STATE.audio_managers
    finally:
        server.STATE.audio_managers.clear()
        server.STATE.audio_managers.update(original_audio_managers)


@pytest.mark.asyncio
async def test_background_pair_offer_does_not_start_audio_manager(monkeypatch):
    manager = server.WebRTCManager()
    original_audio_managers = dict(server.STATE.audio_managers)
    original_session_cache = dict(server.STATE.session_cache)

    async def _noop_async(*args, **kwargs):
        return None

    monkeypatch.setattr(manager, "_arm_session_establishment_timeout", lambda *args, **kwargs: None)
    monkeypatch.setattr(manager, "_publish_voice_call_status", _noop_async)
    monkeypatch.setattr(server, "RTCPeerConnection", _FakePeerConnection)
    monkeypatch.setattr(server, "RTCSessionDescription", lambda sdp, type: SimpleNamespace(sdp=sdp, type=type))
    monkeypatch.setattr(server, "TTSAudioStreamTrack", None)
    monkeypatch.setattr(server, "AudioManager", _FakeAudioManager)

    _FakePeerConnection.last_instance = None
    _FakeAudioManager.instances.clear()

    try:
        server.STATE.session_cache = {
            "pair-session": {
                "id": "pair-session",
                "authenticated": True,
                "stable_client_id": "client-device-abc",
            }
        }
        answer = await manager.handle_session_offer(
            "pair-session",
            {
                "type": "offer",
                "sdp": "v=0",
                "iceServers": [],
                "background_audio": {
                    "active": True,
                    "platform": "ios",
                    "silent_recording": False,
                    "client_audio_direction": "recvonly",
                },
            },
        )

        assert answer.get("type") == "answer"
        assert _FakeAudioManager.instances == []
        assert "pair-session" not in server.STATE.audio_managers
    finally:
        server.STATE.audio_managers.clear()
        server.STATE.audio_managers.update(original_audio_managers)
        server.STATE.session_cache = original_session_cache


@pytest.mark.asyncio
async def test_datachannel_only_pair_offer_does_not_start_audio_manager(monkeypatch):
    manager = server.WebRTCManager()
    original_audio_managers = dict(server.STATE.audio_managers)
    original_session_cache = dict(server.STATE.session_cache)

    async def _noop_async(*args, **kwargs):
        return None

    monkeypatch.setattr(manager, "_arm_session_establishment_timeout", lambda *args, **kwargs: None)
    monkeypatch.setattr(manager, "_publish_voice_call_status", _noop_async)
    monkeypatch.setattr(server, "RTCPeerConnection", _FakePeerConnection)
    monkeypatch.setattr(server, "RTCSessionDescription", lambda sdp, type: SimpleNamespace(sdp=sdp, type=type))
    monkeypatch.setattr(server, "TTSAudioStreamTrack", None)
    monkeypatch.setattr(server, "AudioManager", _FakeAudioManager)

    _FakePeerConnection.last_instance = None
    _FakeAudioManager.instances.clear()

    try:
        server.STATE.session_cache = {
            "pair-session": {
                "id": "pair-session",
                "authenticated": True,
                "stable_client_id": "client-device-abc",
            }
        }
        answer = await manager.handle_session_offer(
            "pair-session",
            {"type": "offer", "sdp": "v=0", "iceServers": []},
        )

        assert answer.get("type") == "answer"
        assert _FakeAudioManager.instances == []
        assert "pair-session" not in server.STATE.audio_managers
    finally:
        server.STATE.audio_managers.clear()
        server.STATE.audio_managers.update(original_audio_managers)
        server.STATE.session_cache = original_session_cache


@pytest.mark.asyncio
async def test_handle_autopair_offer_replays_cached_voice_status_after_datachannel_open(monkeypatch):
    manager = server.WebRTCManager()
    original_audio_managers = dict(server.STATE.audio_managers)

    async def _noop_async(*args, **kwargs):
        return None

    def _skip_background_task(coro):
        coro.close()
        return asyncio.create_task(_noop_async())

    class _ReadyAwareFakeDataChannelManager(_FakeDataChannelManager):
        async def send_message(self, message):
            ready_state = getattr(self.datachannel, "readyState", None)
            if ready_state not in (None, "open"):
                return False
            return await super().send_message(message)

    monkeypatch.setattr(manager, "_arm_session_establishment_timeout", lambda *args, **kwargs: None)
    monkeypatch.setattr(manager, "_prime_conversation_context_status", _noop_async)
    monkeypatch.setattr(manager, "_flush_pending_voice_chat_messages", _noop_async)
    monkeypatch.setattr(manager, "_resolve_chat_identity", lambda _sid: SimpleNamespace(owner_key="", canonical_user_id=""))
    monkeypatch.setattr(server, "track_background_task", _skip_background_task)
    monkeypatch.setattr(server, "RTCPeerConnection", _FakePeerConnection)
    monkeypatch.setattr(server, "RTCSessionDescription", lambda sdp, type: SimpleNamespace(sdp=sdp, type=type))
    monkeypatch.setattr(server, "TTSAudioStreamTrack", None)
    monkeypatch.setattr(server, "AudioManager", _FakeAudioManager)
    monkeypatch.setattr(server, "DataChannelManager", _ReadyAwareFakeDataChannelManager)

    _FakePeerConnection.last_instance = None
    _FakeAudioManager.instances.clear()
    _ReadyAwareFakeDataChannelManager.instances.clear()
    manager.voice_call_status_by_session["relay-123"] = {
        "state": "ready",
        "detail": "Voice pipeline ready.",
    }

    try:
        await manager.handle_autopair_offer(
            "relay-123",
            {
                "offer": {"type": "offer", "sdp": "v=0"},
                "iceServers": [],
                "_autoyou_pairing_platform": "cloud",
                "_autoyou_sender_id": "client-device-abc",
            },
        )

        channel = _FakeDataChannel(ready_state="connecting")
        _FakePeerConnection.last_instance.handlers["datachannel"](channel)
        await asyncio.sleep(0)

        datachannel_manager = manager.datachannel_managers["client-device-abc"]
        assert datachannel_manager.sent_messages == []

        channel.readyState = "open"
        channel.handlers["open"]()
        await asyncio.sleep(0)

        assert any(
            message.payload.get("event") == "readiness" and message.payload.get("state") == "ready"
            for message in datachannel_manager.sent_messages
        )
    finally:
        server.STATE.audio_managers.clear()
        server.STATE.audio_managers.update(original_audio_managers)


@pytest.mark.asyncio
@pytest.mark.parametrize("cached_state, live_state", [
    ("unavailable", "ready"),
    ("ready", "warming"),
    ("ready", "unavailable"),
])
async def test_handle_autopair_offer_prefers_live_voice_status_over_stale_client_status(
    monkeypatch, cached_state, live_state,
):
    manager = server.WebRTCManager()
    original_audio_managers = dict(server.STATE.audio_managers)

    async def _noop_async(*args, **kwargs):
        return None

    def _skip_background_task(coro):
        coro.close()
        return asyncio.create_task(_noop_async())

    class _LiveAudioManager(_FakeAudioManager):
        def get_readiness_status(self):
            return {
                "event": "readiness",
                "state": live_state,
                "detail": f"Voice pipeline {live_state}.",
                "timestamp_ms": 123,
                "platform": "server",
            }

    monkeypatch.setattr(manager, "_arm_session_establishment_timeout", lambda *args, **kwargs: None)
    monkeypatch.setattr(manager, "_prime_conversation_context_status", _noop_async)
    monkeypatch.setattr(manager, "_flush_pending_voice_chat_messages", _noop_async)
    monkeypatch.setattr(manager, "_resolve_chat_identity", lambda _sid: SimpleNamespace(owner_key="", canonical_user_id=""))
    monkeypatch.setattr(server, "track_background_task", _skip_background_task)
    monkeypatch.setattr(server, "RTCPeerConnection", _FakePeerConnection)
    monkeypatch.setattr(server, "RTCSessionDescription", lambda sdp, type: SimpleNamespace(sdp=sdp, type=type))
    monkeypatch.setattr(server, "TTSAudioStreamTrack", None)
    monkeypatch.setattr(server, "AudioManager", _LiveAudioManager)
    monkeypatch.setattr(server, "DataChannelManager", _FakeDataChannelManager)

    _FakePeerConnection.last_instance = None
    _FakeDataChannelManager.instances.clear()
    manager.voice_call_status_by_session["client-device-abc"] = {
        "state": cached_state,
        "detail": "Previous connection status.",
    }

    try:
        await manager.handle_autopair_offer(
            "relay-123",
            {
                "offer": {"type": "offer", "sdp": AUDIO_OFFER_SDP},
                "iceServers": [],
                "_autoyou_pairing_platform": "cloud",
                "_autoyou_sender_id": "client-device-abc",
            },
        )

        channel = _FakeDataChannel()
        _FakePeerConnection.last_instance.handlers["datachannel"](channel)
        await asyncio.sleep(0)

        sent_readiness = [
            message.payload.get("state")
            for message in manager.datachannel_managers["client-device-abc"].sent_messages
            if message.payload.get("event") == "readiness"
        ]
        assert live_state in sent_readiness
        assert cached_state not in sent_readiness
        assert manager.voice_call_status_by_session["client-device-abc"]["state"] == live_state
    finally:
        server.STATE.audio_managers.clear()
        server.STATE.audio_managers.update(original_audio_managers)
