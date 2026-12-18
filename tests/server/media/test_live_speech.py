# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Synthetic call audio only. Never access a real microphone or play sound locally."""
import os
import sys
import threading
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from shared import audio_manager as audio
from shared.live_speech import clean_transcript, has_speech_signal, interruption, speech_key


def _wave(path):
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", ""))
        out.writeframes(b"\x10\x01\x10\xff" * 800)


@pytest.fixture
def call(monkeypatch):
    monkeypatch.setattr(audio, "voice_runtime_available", lambda settings: True)
    manager = audio.AudioManager(lambda text: pytest.fail("interim text escaped"), enable_stt=False)
    manager.set_tts_track(audio.TTSAudioStreamTrack())
    manager.tts_track._begin_playback("synthetic.wav", source="tts")
    manager._spoken_reply = "here is the weather for this week and next week"
    manager.recorder = SimpleNamespace(realtime_processing_pause=0.45)
    try:
        yield manager
    finally:
        manager.recorder = None
        manager.close()


@pytest.mark.parametrize("held", [False, True])
def test_noise_and_echo_never_stop_playback(call, held):
    call.set_segmentation_hold(held)
    for text in ("...", "[silence]", "(noise)", "OK!", "um", "Thank you.", "Thanks for watching.",
                 "Yeah, I know.", "It is raining.",
                 "the weather for this week", "here is the weather for next week"):
        call._recording_started(call._stt_generation)
        call._speech_preview(call._stt_generation, text)
        call._speech_preview(call._stt_generation, text)
        assert call._final_speech(call.recorder, text) == ""
        assert call.tts_track.get_playback_status()["state"] == "playing"
        assert call._tts_generation == 0
    assert call._segmentation_hold is held


def test_bad_previews_are_reversible_and_cannot_commit_a_turn(call):
    call._recording_started(call._stt_generation)
    call._speech_preview(call._stt_generation, "What is")
    assert call.tts_track.get_playback_status()["state"] == "playing"
    call._speech_preview(call._stt_generation, "What is next")
    assert call.tts_track.get_playback_status()["state"] == "paused"
    assert call._final_speech(call.recorder, "[BLANK_AUDIO]") == ""
    assert call.tts_track.get_playback_status()["state"] == "playing"
    call._recording_started(call._stt_generation)
    call._speech_preview(call._stt_generation, "Show me the bus")
    assert call._final_speech(call.recorder, "Show me the **book**") == "Show me the **book**"
    assert call.tts_track.get_playback_status()["state"] == "stopped"
    assert call._tts_generation == 1


def test_explicit_stop_stays_local_and_stale_transcript_cannot_stop_new_reply(call):
    call._recording_started(call._stt_generation)
    call._tts_generation += 1
    assert not call._final_speech(call.recorder, "stop")
    assert call.tts_track.is_rendering_speech()
    call._recording_started(call._stt_generation)
    assert not call._final_speech(call.recorder, "Please stop.")
    assert not call.tts_track.is_rendering_speech()
    assert call._final_speech(call.recorder, "OK.") == "OK."


def test_silent_pcm_cannot_trigger_a_hallucinated_command(call):
    call.recorder.last_transcription_bytes = np.zeros(16000, dtype=np.float32)
    call.recorder.last_transcription_bytes[10:20] = 1.0
    assert not call._final_speech(call.recorder, "Stop.")
    assert call.tts_track.is_rendering_speech()
    assert not has_speech_signal(bytes(32000))
    assert not has_speech_signal(np.full(16000, 0.5))
    assert not has_speech_signal(np.random.default_rng(1).normal(0, 0.02, 16000))
    tone = (np.sin(np.arange(6500) / 12) * 1000).astype("<i2").tobytes()
    assert has_speech_signal(bytes(16000) + tone)
    assert clean_transcript("[noise] Go left (silence)") == "Go left"
    assert interruption(speech_key("\u505c\u4e00\u4e0b"), "") == "stop"


def test_live_parts_share_queue_and_are_cleaned_on_stop(call, monkeypatch):
    paths, texts = [], []
    def synth(text, path, settings):
        if paths:
            assert call.tts_track.q.qsize() > 0
            assert not paths[0].exists()
        texts.append(text)
        paths.append(Path(path))
        _wave(path)
        if len(paths) == 2:
            call.stop_speaking("synthetic")
    monkeypatch.setattr(call, "_synthesize_auto_tts", synth)
    call._speak_thread("A synthetic answer with several sentences. " * 20, call._current_settings(), 0)
    assert len(texts) == 2 and len(texts[0]) <= 104
    assert call.tts_track.q.empty()
    assert not any(p.exists() for p in paths)


def test_no_missing_speech_and_recorded_notes_are_one_file(call, monkeypatch, tmp_path):
    parts = []
    def synth(text, path, settings):
        parts.append(text)
        _wave(path)
    monkeypatch.setattr(call, "_synthesize_auto_tts", synth)
    text = "This sentence should arrive uninterrupted. " * 14
    call._speak_thread(text, call._current_settings(), 0)
    assert len(parts) > 1
    assert " ".join(parts) == audio._sanitize_text_for_tts(text)
    assert call.tts_track.q.qsize() >= 5 * len(parts)
    assert len({item[0] for item in call.tts_track.q.queue}) == 1
    parts.clear()
    call.synthesize_to_file(text, output_path=str(tmp_path / "recording.wav"))
    assert parts == [audio._sanitize_text_for_tts(text)]


def test_windows_direct_speech_skips_subprocess(monkeypatch, tmp_path):
    manager = audio.AudioManager.__new__(audio.AudioManager)
    monkeypatch.setattr(audio.sys, "platform", "win32")
    monkeypatch.setattr(audio.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected subprocess"))
    called = []
    def synth(text, path, voice, rate):
        called.append((text, voice, rate))
        _wave(path)
    monkeypatch.setattr(audio, "_sapi_wave", synth)
    manager._synthesize_system_tts("Example", str(tmp_path / "sample.wav"),
                                   {"tts": {"system_voice": "synthetic", "rate": 1.0}})
    assert called == [("Example", "synthetic", audio.SYSTEM_TTS_BASE_RATE)]


def test_caption_is_bounded_ephemeral_and_not_a_command(call):
    events = []
    call.status_callback = events.append
    call.tts_track = None
    generation = call._stt_generation
    call._recording_started(generation, capture=False)
    call._speech_preview(generation, "no opt in")
    assert not events
    call.set_transcript_previews(True)
    call._recording_started(generation, capture=False)
    assert call.recorder.realtime_processing_pause == 1.2
    call._speech_preview(generation - 1, "stale")
    call._speech_preview(generation, "[silence]")
    assert not events
    call._speech_preview(generation, "First words")
    call._speech_preview(generation, "First words too soon")
    assert [e["detail"] for e in events] == ["First words"]
    call._caption_next = 0
    call._speech_preview(generation, " ".join(f"word{i}" for i in range(100)))
    assert len(events[-1]["detail"]) == 320
    assert call._final_speech(call.recorder, "") == ""
    assert events[-1]["detail"] == ""
    assert all(e["event"] == "transcript_preview" for e in events)
    assert call.get_readiness_status().get("event") != "transcript_preview"
    call._speech_preview(generation, "late")
    assert len(events) == 3
    call._recording_started(generation, capture=False)
    call._caption_until = 0.001
    call._speech_preview(generation, "beyond budget")
    assert call.recorder.realtime_processing_pause == audio.WUIFT_HOLD_SILENCE_SECONDS
    call.set_segmentation_hold(True)
    call._recording_started(generation, capture=False)
    call._speech_preview(generation, "held")
    assert len(events) == 3


def test_caption_never_repeats_a_spoken_answer(call):
    events = []
    call.status_callback = events.append
    call.set_transcript_previews(True)
    call._recording_started(call._stt_generation)
    call._speech_preview(call._stt_generation, "here is the weather")
    assert not any(e.get("event") == "transcript_preview" for e in events)


def test_caption_budget_expires_without_decoder_callbacks(call):
    call.tts_track = None
    received = []
    call.recorder.feed_audio = received.append
    call.set_transcript_previews(True)
    call._recording_started(call._stt_generation, capture=False)
    call._caption_until = time.monotonic() - 1
    call.input_queue.put_nowait(b"\0" * 640)
    call.input_queue.put_nowait(None)
    call._feed_audio_loop()
    assert received == [b"\0" * 640]
    assert call._caption_until == 0
    assert call.recorder.realtime_processing_pause == audio.WUIFT_HOLD_SILENCE_SECONDS
    call._recording_started(call._stt_generation, capture=False)
    assert call.recorder.realtime_processing_pause == 1.2


@pytest.mark.skipif(sys.platform != "win32" or os.getenv("AUTOYOU_TEST_REALTIME_STT") != "1",
                    reason="requires the optional RealtimeSTT runtime and Windows speech synthesis")
def test_live_synthetic_speech_captions_then_one_final(tmp_path, monkeypatch):
    """Feed synthesized 20 ms PCM frames through the same headless recorder as a call."""
    import soundfile
    from scipy.signal import resample_poly

    assert os.environ.get("AUTOYOU_TEST_ROOT")
    assert audio.AudioToTextRecorder is not None
    monkeypatch.setenv("TORCH_HOME", str(tmp_path / "torch"))
    path = tmp_path / "synthetic.wav"
    audio._sapi_wave(
        "The yellow umbrella is by the front door and the blue notebook is on the table by the window.",
        str(path), "default", audio.SYSTEM_TTS_BASE_RATE,
    )
    samples, rate = soundfile.read(path, always_2d=True)
    mono = resample_poly(samples.mean(axis=1), 16000, rate)
    pcm = bytes(16000) + (mono.clip(-1, 1) * 32767).astype("<i2").tobytes() + bytes(64000)
    captions, turns = [], []
    finished = threading.Event()

    def status(event):
        if event["event"] == "transcript_preview":
            captions.append(event["detail"])

    def submit(text):
        turns.append(text)
        finished.set()

    settings = {"stt": {"model": "base", "device": "cpu", "compute_type": "int8",
                        "language": "en", "post_speech_silence_duration": 0.9}}
    manager = audio.AudioManager(submit, settings_provider=lambda: settings, status_callback=status)
    try:
        manager._voice_capture_enabled = False
        manager.set_transcript_previews(True)
        assert manager._stt_initialization_event.wait(60) and manager.recorder is not None
        for offset in range(0, len(pcm), 640):
            manager.process_audio_chunk(pcm[offset:offset + 640])
            time.sleep(0.02)
        assert finished.wait(15)
        assert any(captions) and captions[-1] == ""
        assert len(turns) == 1 and "umbrella" in turns[0].lower()
    finally:
        manager.close()
