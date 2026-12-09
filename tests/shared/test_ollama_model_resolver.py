# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""AutoYou uses whatever chat model Ollama has, and every caller agrees on it.

Owner report 2026-12-08: the configured model was not installed, another one
was; start-up warned, the warm-up got HTTP 404, and only the chat fell back.
Every model here is synthetic and Ollama is a loopback stand-in.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import logging

import pytest

from shared import ollama_model_resolver as resolver
from tests.support.fake_ollama import FakeOllama


@pytest.fixture(autouse=True)
def _clean_resolver(monkeypatch):
    resolver.reset_for_tests()
    monkeypatch.setenv("OLLAMA_MODEL", "synthetic-configured:3b")
    yield
    resolver.reset_for_tests()


def _tag(name, modified="2026-01-01T00:00:00Z", **extra):
    return {"name": name, "model": name, "modified_at": modified, **extra}


def test_the_configured_model_is_used_when_installed():
    choice = resolver.choose_ollama_model("synthetic-configured:3b", [_tag("synthetic-other:4b"), _tag("synthetic-configured:3b")])
    assert choice == "synthetic-configured:3b"


def test_a_missing_configured_model_falls_back_to_an_installed_chat_model():
    installed = [
        _tag("synthetic-old:2b", "2025-06-01T00:00:00Z"),
        _tag("synthetic-new:4b", "2026-06-01T00:00:00Z"),
        _tag("synthetic-embed-text:latest", "2026-11-01T00:00:00Z"),
        _tag("synthetic-big:120b-cloud", "2026-12-01T00:00:00Z"),
    ]
    # The newest local chat model: never the embedding model, and not the cloud reference.
    assert resolver.choose_ollama_model("synthetic-configured:3b", installed) == "synthetic-new:4b"
    # Another tag of the configured model wins over everything else.
    installed.append(_tag("synthetic-configured:8b", "2024-01-01T00:00:00Z"))
    assert resolver.choose_ollama_model("synthetic-configured:3b", installed) == "synthetic-configured:8b"


def test_embedding_only_and_cloud_only_lists():
    assert resolver.choose_ollama_model("x", [_tag("synthetic-embed:latest"), _tag("synthetic-bert", details={"family": "bert"})]) == ""
    # A cloud reference is still better than nothing.
    assert resolver.choose_ollama_model("x", [_tag("synthetic:31b-cloud")]) == "synthetic:31b-cloud"


def test_resolution_against_a_live_stand_in_publishes_one_answer_for_every_caller():
    fake = FakeOllama([_tag("synthetic-installed:4b")]).start()
    try:
        resolution = resolver.resolve_ollama_model(api_base=fake.api_base)
    finally:
        fake.stop()

    assert resolution.state == resolver.STATE_READY
    assert resolution.configured == "synthetic-configured:3b"
    assert resolution.effective == "synthetic-installed:4b"
    assert resolution.substituted is True
    # No I/O from here on: the published answer.
    assert resolver.effective_ollama_model() == "synthetic-installed:4b"
    assert resolver.effective_ollama_model("ollama_chat/synthetic-configured:3b") == "synthetic-installed:4b"


def test_a_config_change_does_not_reuse_the_old_answer(monkeypatch):
    resolver.resolve_ollama_model(installed=[_tag("synthetic-installed:4b")])
    monkeypatch.setenv("OLLAMA_MODEL", "synthetic-chosen:7b")
    assert resolver.effective_ollama_model() == "synthetic-chosen:7b"
    resolver.republish_from_cache()
    assert resolver.effective_ollama_model() == "synthetic-installed:4b"


def test_no_models_and_no_ollama():
    empty = FakeOllama([]).start()
    try:
        assert resolver.resolve_ollama_model(api_base=empty.api_base).state == resolver.STATE_NO_MODELS
    finally:
        empty.stop()
    assert resolver.effective_ollama_model() == "synthetic-configured:3b"

    resolver.resolve_ollama_model(installed=[_tag("synthetic-installed:4b")])
    absent = FakeOllama()  # never started: nothing listens on its port
    resolution = resolver.resolve_ollama_model(api_base=absent.api_base, max_age=0.0)
    assert resolution.state == resolver.STATE_UNREACHABLE and resolution.effective == ""
    # Ollama restarting does not throw away the last good answer.
    assert resolver.effective_ollama_model() == "synthetic-installed:4b"


def test_a_substitution_is_logged_once_and_never_as_a_warning(caplog):
    caplog.set_level(logging.DEBUG, logger=resolver.logger.name)
    for _ in range(3):
        resolver.resolve_ollama_model(installed=[_tag("synthetic-installed:4b")])

    records = [record for record in caplog.records if record.name == resolver.logger.name]
    assert [record.levelno for record in records] == [logging.INFO]
    assert "synthetic-installed:4b" in records[0].getMessage()


def test_a_worker_that_inherits_the_answer_does_not_log_it_again(caplog):
    resolver.resolve_ollama_model(installed=[_tag("synthetic-installed:4b")])
    resolver._LOGGED.clear()  # a new process: the environment is inherited, the log memory is not
    caplog.clear()
    caplog.set_level(logging.DEBUG, logger=resolver.logger.name)

    resolver.resolve_ollama_model(installed=[_tag("synthetic-installed:4b")])

    assert not [record for record in caplog.records if record.name == resolver.logger.name]
