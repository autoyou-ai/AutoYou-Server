# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Start-up uses an installed model when the configured one is missing.

Owner report 2026-12-08: "Configured Ollama model ... is not installed", then
the warm-up failed with HTTP 404. Now start-up publishes an installed model,
the warm-up loads it, and nothing is logged as a warning. Ollama is a loopback
stand-in; the user's Ollama and config are never touched.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import asyncio
import logging

import pytest

import server
from core_server import ai_warmup, services
from shared import ollama_model_resolver as resolver
from tests.support.fake_ollama import FakeOllama

CONFIGURED = "synthetic-configured:3b"
INSTALLED = "synthetic-installed:4b"


@pytest.fixture
def ollama(monkeypatch):
    resolver.reset_for_tests()
    fake = FakeOllama([{"name": INSTALLED, "model": INSTALLED, "modified_at": "2026-11-01T00:00:00Z"}]).start()
    monkeypatch.setenv("AI_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_API_BASE", fake.api_base)
    monkeypatch.setenv("OLLAMA_MODEL", CONFIGURED)
    monkeypatch.setattr(server, "_OLLAMA_AUTOSTART_LAST_ATTEMPT_AT", 0.0)
    yield fake
    fake.stop()
    resolver.reset_for_tests()


def _warnings(caplog):
    return [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING]


def test_startup_publishes_the_installed_model_without_a_warning(ollama, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    scheduled = []
    monkeypatch.setattr(ai_warmup, "schedule", lambda **kwargs: scheduled.append(kwargs))

    server._ensure_local_ollama_runtime_ready()
    services._schedule_ai_runtime_warmup(server, "127.0.0.1")

    assert _warnings(caplog) == []
    assert resolver.effective_ollama_model() == INSTALLED
    assert scheduled[0]["ollama_model"] == INSTALLED
    assert any(f"Using installed Ollama model {INSTALLED}" in record.getMessage() for record in caplog.records)


def test_the_warm_up_never_asks_ollama_for_a_missing_model(ollama, caplog):
    caplog.set_level(logging.INFO)
    server._ensure_local_ollama_runtime_ready()

    report = asyncio.run(ai_warmup.warm_ai_runtime(
        host="127.0.0.1", port=ollama.port,
        ollama_api_base=ollama.api_base, ollama_model=resolver.effective_ollama_model(),
    ))

    loads = [body["model"] for method, path, body in ollama.requests if path == "/api/generate"]
    assert loads == [INSTALLED]
    assert report["model"]["ok"] is True and report["model"]["name"] == INSTALLED


def test_a_stale_model_name_still_warms_an_installed_model(ollama):
    report = ai_warmup.load_ollama_model(ollama.api_base, CONFIGURED)

    assert report["ok"] is True and report["name"] == INSTALLED


def test_the_agent_and_the_server_choose_the_same_model(ollama):
    from autoyou_agents import model_config

    server._ensure_local_ollama_runtime_ready()

    class Service:
        client = None

        def is_available(self):
            return True

        def get_available_models(self):
            return list(ollama.models)

        def list_models(self):
            return ollama.names()

    created = []

    class FakeLiteLlm:
        def __init__(self, model, api_base, **kwargs):
            created.append(model)

    from unittest.mock import patch

    with patch.object(model_config, "LiteLlm", FakeLiteLlm), \
            patch.object(model_config, "get_litellm_behavior_kwargs", return_value={}), \
            patch.object(model_config, "resolve_ollama_num_ctx", return_value=(8192, "test")):
        model_config._configure_ollama_model(Service())

    assert created == [f"ollama_chat/{resolver.effective_ollama_model()}"] == [f"ollama_chat/{INSTALLED}"]


def test_no_models_is_not_a_warning_either(ollama, caplog):
    ollama.models.clear()
    caplog.set_level(logging.INFO)

    server._ensure_local_ollama_runtime_ready()

    assert _warnings(caplog) == []
    assert resolver.resolve_ollama_model(api_base=ollama.api_base, max_age=0.0).state == resolver.STATE_NO_MODELS


def test_an_absent_ollama_is_left_to_the_setup_offer(monkeypatch, caplog):
    resolver.reset_for_tests()
    absent = FakeOllama()  # nothing listens
    monkeypatch.setenv("AI_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_API_BASE", absent.api_base)
    monkeypatch.setenv("OLLAMA_MODEL", CONFIGURED)
    monkeypatch.setattr(server, "_OLLAMA_AUTOSTART_LAST_ATTEMPT_AT", 0.0)
    monkeypatch.setattr(server.shutil, "which", lambda name: None)
    monkeypatch.setattr(server, "find_bundled_ollama_executable", lambda anchor: None)
    launches = []
    monkeypatch.setattr(server, "_launch_ollama_background", lambda path: launches.append(path))
    caplog.set_level(logging.INFO)

    server._ensure_local_ollama_runtime_ready()

    assert launches == [] and _warnings(caplog) == []
    assert any("local AI setup can install it" in record.getMessage() for record in caplog.records)
