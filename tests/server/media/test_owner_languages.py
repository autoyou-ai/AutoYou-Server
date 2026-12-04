# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
"""Speech in any of the owner's languages: language lists, owner-language
detection for voice notes and calls, repetition-loop cleanup, reply language.

Every phrase and probability here is synthetic; no recording is used.
"""

import threading
from types import SimpleNamespace

import numpy as np
import pytest

from shared import voice_messaging
from shared.audio_manager import AudioManager, _normalize_transcription_text
from shared.speech_config import effective_stt_model, normalize_speech_config, speech_language, speech_languages
from shared.speech_language import collapse_repeats, detect_language, owner_language_choice, primary_language


# --- the owner's languages ---------------------------------------------------

@pytest.mark.parametrize("value, expected", [
    ("", []),
    ("auto", []),
    ("en", ["en"]),
    ("en, ta", ["en", "ta"]),
    ("EN-us; es_MX / zh-Hans | yue", ["en", "es", "zh", "yue"]),
    ("hi hi, en", ["hi", "en"]),
    ("english, 42, ta", ["ta"]),
    (["fr", "ar-EG"], ["fr", "ar"]),
])
def test_language_lists_are_parsed_in_order(value, expected):
    assert speech_languages(value) == expected


def test_a_single_language_is_fixed_and_a_list_is_detection():
    assert speech_language("es-MX") == "es"
    assert speech_language("en, ta") == ""
    assert primary_language("ta, en") == "ta"


@pytest.mark.parametrize("language, stored", [
    ("en-US", "en-US"),
    (" hi , EN ", "hi, en"),
    ("auto", ""),
    ("not a language", ""),
])
def test_normalized_config_keeps_one_locale_or_a_clean_list(language, stored):
    assert normalize_speech_config({"stt": {"language": language}})["stt"]["language"] == stored


def test_english_only_weights_need_english_alone():
    assert effective_stt_model("small.en", "en") == "small.en"
    assert effective_stt_model("small.en", "en, es") == "small"


@pytest.mark.parametrize("model, multilingual", [
    ("distil-large-v3", "large-v3-turbo"),
    ("distil-large-v3.5", "large-v3-turbo"),
    ("distil-large-v2", "large-v2"),
])
def test_distilled_large_models_are_english_only(model, multilingual):
    assert effective_stt_model(model, "en-US") == model
    for language in ("", "auto", "ja", "en, ta"):
        assert normalize_speech_config({"stt": {"model": model, "language": language}})["stt"]["model"] == multilingual


# --- choosing among the owner's languages ------------------------------------

@pytest.mark.parametrize("detected, probabilities, owner, expected", [
    # Heard as a close relative of an owner language: use the owner's.
    ("ml", [("ml", 0.34), ("te", 0.29), ("ta", 0.12), ("en", 0.01)], "en, ta", "ta"),
    ("ur", [("ur", 0.41), ("hi", 0.38), ("en", 0.05)], "hi, en", "hi"),
    ("pt", [("pt", 0.30), ("es", 0.25), ("gl", 0.20), ("en", 0.02)], "en, es", "es"),
    ("da", [("da", 0.45), ("no", 0.40), ("sv", 0.05)], "no, sv", "no"),
    ("hr", [("hr", 0.50), ("bs", 0.30), ("sr", 0.10)], "sr, en", "sr"),
    ("id", [("id", 0.60), ("ms", 0.30)], "ms, zh", "ms"),
    # Unrelated guesses on short clips mean the recognizer did not understand.
    # Forcing an owner language there invents fluent wrong text, so keep it.
    ("pt", [("pt", 0.22), ("en", 0.15), ("ta", 0.01)], "en, ta", None),
    ("tl", [("tl", 0.17), ("th", 0.15), ("en", 0.07), ("ta", 0.01)], "en, ta", None),
    # A guess that already fits, one fixed language, or none: nothing to redo.
    ("ta", [("ta", 0.30), ("en", 0.20)], "en, ta", None),
    ("ml", [("ml", 0.50), ("ta", 0.20)], "ta", None),
    ("ml", [("ml", 0.50), ("ta", 0.20)], "", None),
    ("xx", [("xx", 1.0)], "en, ta", None),
])
def test_owner_language_choice(detected, probabilities, owner, expected):
    assert owner_language_choice(detected, probabilities, owner) == expected


# --- repetition loops in any script ------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("thank you thank you thank you thank you for calling", "thank you for calling"),
    ("Hello. Hello. hello! Hello? are you there", "Hello. are you there"),
    ("நன்றி " * 5 + "வணக்கம்",
     "நன்றி வணக்கம்"),
    ("धन्यवाद " * 6, "धन्यवाद"),
    ("شكرا جزيلا " * 4, "شكرا جزيلا"),
    ("ありがとう" * 5 + "ございます",
     "ありがとうございます"),
    ("谢谢" * 4, "谢谢"),
])
def test_repetition_loops_collapse_in_any_script(text, expected):
    assert collapse_repeats(text).strip() == expected


@pytest.mark.parametrize("text", [
    "no no no",
    "call 1010101010101010 now",
    "hahaha that is funny",
    "வணக்கம் நண்பரே",
    "",
])
def test_ordinary_speech_is_untouched(text):
    assert collapse_repeats(text) == text


def test_call_transcripts_are_cleaned_of_loops():
    assert _normalize_transcription_text("  ok ok ok ok ok  ") == "ok"


# --- voice notes and assistant mode ------------------------------------------

class _FakeModel:
    """Stands in for a faster-whisper model: fixed language guess, records calls."""

    def __init__(self, detected, probabilities, text="synthetic words"):
        self.detected = detected
        self.probabilities = probabilities
        self.text = text
        self.transcribe_calls = []

    def detect_language(self, audio):
        return self.detected, dict(self.probabilities).get(self.detected, 0.0), self.probabilities

    def transcribe(self, audio, **options):
        self.transcribe_calls.append(options)
        segment = SimpleNamespace(text=self.text, no_speech_prob=0.0, avg_logprob=-0.2, compression_ratio=1.2)
        return iter([segment]), SimpleNamespace(language=options.get("language"))


@pytest.fixture
def fake_whisper(monkeypatch, tmp_path):
    def install(model):
        monkeypatch.setattr(voice_messaging, "_WhisperModel", object())
        monkeypatch.setattr(voice_messaging, "_get_whisper_model", lambda *args, **kwargs: model)
        monkeypatch.setattr(voice_messaging, "_decode_16k", lambda path: np.zeros(16000, dtype="float32"))
        clip = tmp_path / "note.wav"
        clip.write_bytes(b"synthetic audio")
        return str(clip)
    return install


def test_voice_note_heard_outside_the_owners_languages_uses_the_likeliest_of_them(fake_whisper):
    model = _FakeModel("te", [("te", 0.4), ("ta", 0.3), ("en", 0.1)], text="x x x x x and more")
    clip = fake_whisper(model)
    text = voice_messaging.transcribe_voice_note(clip, settings={"stt": {"language": "en, ta"}})
    assert model.transcribe_calls[0]["language"] == "ta"
    assert text == "x and more"


@pytest.mark.parametrize("configured, detected, expected", [
    ("", "en", None),
    ("auto", "en", None),
    ("ta", "en", "ta"),
    ("en, ta", "en", "en"),
    ("en, ta", "pt", "pt"),   # unrelated: Whisper's own guess, never a forced owner language
])
def test_voice_note_language_follows_the_setting(fake_whisper, configured, detected, expected):
    model = _FakeModel(detected, [(detected, 0.4), ("en", 0.3), ("ta", 0.01)])
    clip = fake_whisper(model)
    voice_messaging.transcribe_voice_note(clip, settings={"stt": {"language": configured}})
    assert model.transcribe_calls[0]["language"] == expected


# --- live calls ---------------------------------------------------------------

def test_call_audio_heard_outside_the_owners_languages_is_transcribed_again(monkeypatch):
    model = _FakeModel("ml", [("ml", 0.34), ("ta", 0.12), ("en", 0.01)], text="redone in the owner's language")
    monkeypatch.setattr(voice_messaging, "_get_whisper_model", lambda *args, **kwargs: model)
    samples = np.zeros(32000, dtype="float32")
    settings = {"stt": {"language": "en, ta"}}
    assert voice_messaging.transcribe_in_owner_language(samples, "ml", settings=settings) == "redone in the owner's language"
    assert model.transcribe_calls[0]["language"] == "ta"
    # A guess that fits, a single fixed language, or no audio needs no second pass.
    assert voice_messaging.transcribe_in_owner_language(samples, "ta", settings=settings) is None
    model.detected = "pt"   # an unrelated guess is not forced into an owner language
    assert voice_messaging.transcribe_in_owner_language(samples, "pt", settings=settings) is None
    model.detected = "ml"
    assert voice_messaging.transcribe_in_owner_language(samples, "ml", settings={"stt": {"language": "ta"}}) is None
    assert voice_messaging.transcribe_in_owner_language(np.zeros(0, dtype="float32"), "ml", settings=settings) is None
    assert len(model.transcribe_calls) == 1


def _manager_with(language):
    manager = AudioManager.__new__(AudioManager)
    manager._settings_lock = threading.Lock()
    manager._settings_snapshot = normalize_speech_config({"stt": {"language": language}})
    return manager


def test_call_loop_replaces_an_utterance_heard_in_another_language(monkeypatch):
    seen = []

    def redo(samples, detected, *, settings=None):
        seen.append((len(samples), detected, settings["stt"]["language"]))
        return "owner-language text"

    monkeypatch.setattr(voice_messaging, "transcribe_in_owner_language", redo)
    recorder = SimpleNamespace(detected_language="pt", last_transcription_bytes=np.zeros(8, dtype="float32"))
    assert _manager_with("en, ta")._in_owner_language(recorder, "heard as something else") == "owner-language text"
    assert seen == [(8, "pt", "en, ta")]


@pytest.mark.parametrize("language, recorder", [
    ("ta", SimpleNamespace(detected_language="pt", last_transcription_bytes=np.zeros(8, dtype="float32"))),
    ("", SimpleNamespace(detected_language="pt", last_transcription_bytes=np.zeros(8, dtype="float32"))),
    ("en, ta", SimpleNamespace()),
])
def test_call_loop_keeps_text_when_there_is_nothing_to_redo(monkeypatch, language, recorder):
    monkeypatch.setattr(voice_messaging, "transcribe_in_owner_language",
                        lambda *args, **kwargs: pytest.fail("must not transcribe again"))
    assert _manager_with(language)._in_owner_language(recorder, "kept") == "kept"


# --- replies ------------------------------------------------------------------

def test_reply_hint_uses_the_first_listed_language():
    pytest.importorskip("lingua")
    assert detect_language("", "ta, en") == "ta"


def test_assistant_replies_in_the_users_language_and_asks_again_on_gibberish():
    from autoyou_agents import prompt

    for text in (prompt.SPECIAL_POLICIES, prompt.AGENT_INSTRUCTION, prompt.DEFAULT_INSTRUCTION):
        assert "reply in the language of the user's latest message" in text
        assert "Gibberish in a voice transcript is a recognition error: ask them to repeat" in text
