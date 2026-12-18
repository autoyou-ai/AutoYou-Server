# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Synthetic hardware profiles for source, desktop and Docker entrypoints."""
import io
import json

import pytest

from shared import local_model_policy as policy
from shared.gpu_memory import GIB, GpuMemory
from scripts import pull_ollama_model


@pytest.mark.parametrize("ram,vendor,memory,unified,expected", [
    (0, "", 0, False, policy.SMALL),
    (16, "", 0, False, policy.SMALL),
    (32, "", 0, False, policy.MEDIUM),
    (64, "intel", 8, False, policy.SMALL),
    (16, "intel", 12, False, policy.MEDIUM),
    (32, "amd", 16, False, policy.MEDIUM),
    (64, "nvidia", 24, False, policy.MEDIUM),
    (32, "nvidia", 31.8, False, policy.LARGE),
    (64, "amd", 64, False, policy.LARGE),
    (16, "apple", 10.7, True, policy.MEDIUM),
    (32, "apple", 21, True, policy.MEDIUM),
    (48, "apple", 36, True, policy.LARGE),
    (64, "nvidia", 54, True, policy.LARGE),
    (8, "amd", 64, False, policy.SMALL),
])
def test_starter_uses_memory_visible_to_the_runtime(monkeypatch, ram, vendor, memory, unified, expected):
    gpu = GpuMemory(int(memory * GIB), 0, vendor, "synthetic", unified) if vendor else None
    monkeypatch.setattr(policy, "detect_gpu_memory", lambda: gpu)
    monkeypatch.setattr(policy, "system_memory_limit", lambda: ram * GIB)
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    assert policy.starter_model() == policy.starter_model("auto") == expected
    assert policy.MODEL_DOWNLOAD_BYTES[expected] > 0
    monkeypatch.setenv("OLLAMA_MODEL", "synthetic:custom")
    assert policy.starter_model() == "synthetic:custom"


def test_container_avoids_pulling_an_installed_model(monkeypatch):
    urls = []
    def request(url, **kwargs):
        urls.append(url)
        return io.BytesIO(json.dumps({"models": [{"name": policy.SMALL}]}).encode())
    monkeypatch.setattr(pull_ollama_model.urllib.request, "urlopen", request)
    pull_ollama_model.pull_model(policy.SMALL, "http://example.invalid")
    assert urls == ["http://example.invalid/api/tags"]


def test_container_uses_same_resolved_tag_for_pull_and_server(monkeypatch):
    from scripts import prepare_embedded_models as setup
    calls = []
    monkeypatch.setattr(setup.sys, "argv", ["synthetic", "--start-server"])
    monkeypatch.setenv("AUTOYOU_PREPARE_OLLAMA_MODEL", "1")
    monkeypatch.setenv("OLLAMA_MODEL", "auto")
    monkeypatch.setenv("OLLAMA_API_BASE", "http://example.invalid")
    monkeypatch.setattr(policy, "system_memory_limit", lambda: 32 * GIB)
    monkeypatch.setattr(policy, "detect_gpu_memory", lambda: None)
    monkeypatch.setattr(pull_ollama_model, "pull_model", lambda model, url: calls.append(model))
    monkeypatch.setattr(setup, "prepare_models", lambda **kwargs: {"stt_model": "test", "tts_model": "test"})
    monkeypatch.setattr(setup.os, "execv", lambda *args: calls.append(setup.os.environ["OLLAMA_MODEL"]))
    assert setup.main() == 0
    assert calls == [policy.MEDIUM, policy.MEDIUM]

def test_guide_and_resolver_never_offer_literal_auto(monkeypatch):
    from shared.admin_onboarding import build_ollama_install_guide_html
    from shared import ollama_model_resolver as resolver

    monkeypatch.setenv("OLLAMA_MODEL", "auto")
    monkeypatch.delenv(resolver.EFFECTIVE_MODEL_ENV, raising=False)
    monkeypatch.setattr(policy, "system_memory_limit", lambda: 64 * GIB)
    monkeypatch.setattr(policy, "detect_gpu_memory", lambda: GpuMemory(32 * GIB, None, "amd", "synthetic"))
    assert f"ollama pull {policy.LARGE}" in build_ollama_install_guide_html()
    assert resolver.configured_ollama_model() == resolver.DEFAULT_OLLAMA_MODEL
    assert resolver.effective_ollama_model("auto") == resolver.DEFAULT_OLLAMA_MODEL
