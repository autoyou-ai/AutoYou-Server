# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.

"""Synthetic voice tests. No real audio, downloads or live call connections."""

import threading
from types import SimpleNamespace

import numpy as np
import pytest

from shared import audio_manager as audio, native_tts, speech_language
from shared.speech_config import normalize_speech_config


@pytest.fixture
def local_voice(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTOYOU_TEST_ROOT", str(tmp_path))
    monkeypatch.setattr(native_tts, "runtime_available", lambda: True)
    monkeypatch.setattr(native_tts, "model_installed", lambda name: True)
    monkeypatch.setattr(native_tts, "prewarm", lambda settings: None)
    monkeypatch.setattr(audio, "list_system_tts_voices", lambda: pytest.fail("unneeded OS voice lookup"))
    settings = normalize_speech_config({"tts": {"native": {"voice": "M2", "auto_download": False}}})
    assert settings["tts"]["provider"] == "auto"
    manager = audio.AudioManager(lambda _: None, settings_provider=lambda: settings, enable_stt=False)
    spoken = []

    def synthesize(text, path, config, language):
        spoken.append((config["tts"]["native"]["voice"], language, text))
        with open(path, "wb") as handle:
            handle.write(b"RIFF" + bytes(256))

    monkeypatch.setattr(native_tts, "synthesize", synthesize)
    try:
        yield manager, settings, spoken
    finally:
        manager.recorder = None
        manager.close()


def _reply(manager, text):
    paths = list(manager._live_tts_files(text, manager._current_settings(), manager._tts_generation, "", True))
    assert paths


def test_ambiguous_then_confident_then_other_language_keeps_one_voice(monkeypatch, local_voice, tmp_path):
    manager, settings, spoken = local_voice
    detections = []

    def guesses(text):
        detections.append(text)
        if text == "Hi":
            return [("en", 0.14), ("tl", 0.05)]
        return [("fr" if text.startswith("Bonjour") else "en", 0.98)]

    monkeypatch.setattr(speech_language, "_guesses", guesses)
    manager.set_voice_call_active(True)
    manager.recorder = SimpleNamespace(detected_language="en")
    answer = " ".join(["Here is an example of a longer spoken response."] * 8)
    for reply in ("Hi", answer, "Bonjour le monde"):
        _reply(manager, reply)
    assert detections == ["Hi", answer, "Bonjour le monde"]
    assert len(spoken) > 3
    assert {voice for voice, _, _ in spoken} == {"M2"}
    assert [language for _, language, _ in spoken] == ["en"] * (len(spoken) - 1) + ["fr"]
    assert " ".join(part for _, _, part in spoken[1:-1]) == answer
    manager.synthesize_to_file("Hi", output_path=str(tmp_path / "note.wav"))
    assert spoken[-1] == ("M2", "", "Hi")
    assert not any(k.startswith("_") for k in settings["tts"])


def test_download_finishing_mid_call_does_not_switch_speakers(monkeypatch, local_voice):
    manager, settings, spoken = local_voice
    settings["tts"]["language"] = "en"
    installed = False
    monkeypatch.setattr(native_tts, "model_installed", lambda model: installed)
    monkeypatch.setattr(audio, "list_system_tts_voices", lambda: [{"id": "example", "languages": "en"}])
    def system_speech(text, path, config):
        spoken.append(config["tts"]["system_voice"])
        with open(path, "wb") as handle:
            handle.write(b"RIFF" + bytes(256))

    monkeypatch.setattr(manager, "_synthesize_system_tts", system_speech)
    manager.set_voice_call_active(True)
    _reply(manager, "First")
    installed = True
    manager.set_voice_call_active(True)
    _reply(manager, "Second")
    assert spoken == ["example", "example"]
    manager.set_voice_call_active(False)
    manager.set_voice_call_active(True)
    _reply(manager, "Third")
    assert spoken[-1] == ("M2", "en", "Third")


def test_unsupported_language_has_local_fallback_without_losing_native_voice(monkeypatch, local_voice, tmp_path):
    manager, settings, spoken = local_voice
    monkeypatch.setattr(audio, "list_system_tts_voices", lambda: [{"id": "example", "languages": "ta"}])
    monkeypatch.setattr(manager, "_synthesize_system_tts",
                        lambda text, path, config: spoken.append(config["tts"]["system_voice"]))
    settings["tts"]["language"] = "ta"
    manager._synthesize_auto_tts("Example", None, settings)
    assert spoken == ["example"]
    settings["tts"]["language"] = "en"
    manager._synthesize_auto_tts("Hello", str(tmp_path / "reply.wav"), settings)
    assert spoken[-1] == ("M2", "en", "Hello")


def test_failed_model_uses_matched_system_voice_only_in_auto(monkeypatch, local_voice):
    manager, settings, spoken = local_voice
    settings["tts"]["language"] = "en"
    settings["tts"]["system_voice"] = "preferred"
    monkeypatch.setattr(audio, "list_system_tts_voices", lambda: [
        {"id": "other", "languages": "en"}, {"id": "preferred", "languages": "en-US"}])
    monkeypatch.setattr(manager, "_synthesize_system_tts",
                        lambda text, path, config: spoken.append(config["tts"]["system_voice"]))

    def fail(*args, **kwargs):
        raise RuntimeError("synthetic model error")

    monkeypatch.setattr(native_tts, "synthesize", fail)
    manager._synthesize_auto_tts("Hello", None, settings)
    settings["tts"]["provider"] = "native"
    with pytest.raises(RuntimeError, match="synthetic model error"):
        manager._synthesize_part("Hello", None, settings, "")
    assert spoken == ["preferred"]


def test_call_start_and_explicit_voice_change_prepare_once(monkeypatch, local_voice):
    manager, settings, _ = local_voice
    warmed = []
    monkeypatch.setattr(native_tts, "prewarm", lambda cfg: warmed.append(cfg["tts"]["native"]["voice"]))
    manager.set_tts_track(audio.TTSAudioStreamTrack())
    manager.set_voice_call_active(False)
    assert not warmed
    manager.set_voice_call_active(True)
    manager.set_voice_call_active(True)
    settings["tts"]["native"]["voice"] = "F4"
    manager.reload_settings()
    assert warmed == ["M2", "F4"]
    settings["tts"]["provider"] = "off"
    manager.reload_settings()
    manager.set_voice_call_active(False)
    manager.set_voice_call_active(True)
    assert warmed == ["M2", "F4"]


def test_concurrent_warmup_and_synthesis_share_engine_and_preset(monkeypatch, tmp_path):
    sdk = pytest.importorskip("supertonic")
    monkeypatch.setenv("AUTOYOU_TEST_ROOT", str(tmp_path))
    monkeypatch.setattr(native_tts, "runtime_available", lambda: True)
    monkeypatch.setattr(native_tts, "_ENGINES", {})
    started, release = threading.Event(), threading.Event()
    calls, threads = [], []
    settings = normalize_speech_config({"tts": {"native": {"auto_download": False}, "language": "en"}})

    def ensure(name, download):
        assert not download
        return tmp_path / name

    class Engine:
        def __init__(self, **kwargs):
            calls.append("load")
            threads.append(threading.current_thread())
            started.set()
            assert release.wait(5)

        def get_voice_style(self, voice):
            calls.append(voice)
            return voice

        def synthesize(self, text, **kwargs):
            calls.append("speak")
            return np.zeros((1, 2000)), 1

        def save_audio(self, waveform, path):
            calls.append("save")

    monkeypatch.setattr(sdk, "TTS", Engine)
    monkeypatch.setattr(native_tts, "model_installed", lambda name: True)
    monkeypatch.setattr(native_tts, "ensure_model", ensure)
    native_tts.prewarm(settings)
    try:
        assert started.wait(5)
        native_tts.prewarm(settings)
        assert calls == ["load"]
    finally:
        release.set()
        for thread in threads:
            thread.join(5)
    assert calls == ["load", "F1"]
    native_tts.synthesize("Example", str(tmp_path / "out.wav"), settings)
    assert calls == ["load", "F1", "speak", "save"]


@pytest.mark.parametrize("provider", ["off", "system", "custom", "openai", "azure", "emotivoice"])
def test_explicit_other_provider_never_starts_a_model_worker(monkeypatch, provider):
    settings = normalize_speech_config({"tts": {"provider": provider}})
    monkeypatch.setattr(native_tts, "runtime_available", lambda: pytest.fail("unneeded native probe"))
    native_tts.prewarm(settings)


def test_installed_only_warmup_never_requests_a_missing_model(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTOYOU_TEST_ROOT", str(tmp_path))
    monkeypatch.setattr(native_tts, "runtime_available", lambda: True)
    monkeypatch.setattr(native_tts, "model_installed", lambda name: False)
    monkeypatch.setattr(native_tts, "ensure_model", lambda *a, **k: pytest.fail("unexpected install"))
    monkeypatch.setattr(native_tts, "threading", SimpleNamespace(
        Thread=lambda target, **kwargs: SimpleNamespace(start=target)))
    native_tts.prewarm(normalize_speech_config({"tts": {"native": {"auto_download": False}}}))
    assert not native_tts._WARMING


def test_live_silence_trimming_preserves_quiet_edges_and_internal_pauses():
    speech = np.tile([0.001, -0.001], 500).astype(np.float32)
    gap = np.zeros(5000, np.float32)
    wave = np.concatenate([gap, speech, gap, speech, gap])[None, :]
    trimmed = native_tts._trim_live_padding(wave, 10000)
    np.testing.assert_array_equal(trimmed, wave[:, 4300:-3500])
    assert native_tts._trim_live_padding(gap, 10000) is gap
    assert native_tts._trim_live_padding(speech[:25], 10000).size == 25
