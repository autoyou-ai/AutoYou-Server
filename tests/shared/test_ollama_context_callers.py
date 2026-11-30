"""Background callers must share the chat model's Ollama runner settings."""

import json
from types import SimpleNamespace

import pytest

from shared import content_organization, ollama_context_policy


@pytest.fixture
def context_policy(monkeypatch):
    # Never read or write the operator's registry while exercising the policy.
    monkeypatch.setenv("AUTOYOU_OLLAMA_CONTEXT_SIZING", "auto")
    monkeypatch.setenv("AUTOYOU_OLLAMA_KEEP_ALIVE", "15m")
    monkeypatch.setenv("AUTOYOU_OLLAMA_CPU_MODELS", "")
    monkeypatch.setattr(ollama_context_policy, "registered_context", lambda model: (32768, "test"))
    monkeypatch.setattr(ollama_context_policy, "context_limit", lambda model: None)


@pytest.mark.parametrize("override, expected, cpu_only", [(None, 32768, False), (8192, 8192, True)])
def test_content_organization_uses_the_chat_context(context_policy, monkeypatch, override, expected, cpu_only):
    if cpu_only:
        monkeypatch.setenv("AUTOYOU_OLLAMA_CPU_MODELS", "synthetic-model:latest")
    sent = []

    def fake_request(url, payload):
        sent.append((url, payload))
        if url.endswith("/api/show"):
            return {"capabilities": ["completion", "thinking"], "details": {"family": "synthetic"}}
        return {"done": True, "message": {"content": json.dumps({
            "labels": ["example"], "summary": "Synthetic summary", "collection": "Notes",
        })}}

    row = {"title": "Synthetic note", "kind": "note", "source": "notes", "path": "",
           "source_text": "Synthetic content", "source_labels": "[]", "source_collection": ""}
    config = {"ollama": {"model": "synthetic-model:latest"}, "model_behavior": {"num_ctx": override}}
    result = content_organization.suggest(row, config, request=fake_request)

    assert result["organization_state"] == "ready"
    assert len(sent) == 2 and sent[1][0].endswith("/api/chat")
    payload = sent[1][1]
    assert payload["options"]["num_ctx"] == expected
    assert payload["options"].get("num_gpu") == (0 if cpu_only else None)
    assert payload["options"]["num_predict"] == 350
    assert payload["keep_alive"] == "15m"
    assert payload["think"] is False


@pytest.mark.parametrize("show, expected", [
    ({"capabilities": ["completion"], "details": {"family": "synthetic"}}, None),
    ({"capabilities": ["completion", "thinking"], "details": {"family": "gptoss"}}, "low"),
    (None, None),
])
def test_content_organization_handles_model_thinking_capabilities(context_policy, show, expected):
    sent = []

    def fake_request(url, payload):
        if url.endswith("/api/show"):
            if show is None:
                raise OSError("Synthetic metadata failure")
            return show
        sent.append(payload)
        return {"done": True, "message": {"content": json.dumps({
            "labels": [], "summary": "", "collection": "Notes",
        })}}

    row = {"title": "Synthetic note", "kind": "note", "source": "notes", "path": "",
           "source_text": "Synthetic content", "source_labels": "[]", "source_collection": ""}
    content_organization.suggest(row, {"ollama": {"model": "synthetic-model:latest"}}, request=fake_request)
    assert sent[0].get("think") == expected


def test_content_organization_keeps_vision_for_capable_models(context_policy, monkeypatch, tmp_path):
    from contextlib import nullcontext
    from PIL import Image
    from shared import content_files, content_storage

    path = tmp_path / "synthetic.png"
    Image.new("RGB", (4, 4), "blue").save(path)
    monkeypatch.setattr(content_storage, "resolve_path", lambda row: path)
    monkeypatch.setattr(content_files, "size", lambda value: path.stat().st_size)
    monkeypatch.setattr(content_files, "materialized", lambda value: nullcontext(path))
    sent = []

    def fake_request(url, payload):
        if url.endswith("/api/show"):
            return {"capabilities": ["completion", "vision"], "details": {"family": "synthetic"}}
        sent.append(payload)
        return {"done": True, "message": {"content": json.dumps({
            "labels": [], "summary": "Synthetic picture", "collection": "Images",
        })}}

    row = {"title": "Synthetic image", "kind": "image", "source": "files", "path": str(path),
           "source_text": "", "source_labels": "[]", "source_collection": ""}
    result = content_organization.suggest(row, {"ollama": {"model": "synthetic-model:latest"}}, request=fake_request)
    assert len(sent[0]["messages"][-1]["images"]) == 1
    assert result["organization_basis"].startswith("Local AI using image")


@pytest.mark.parametrize("override, expected, cpu_only", [(None, 32768, False), (8192, 8192, True)])
def test_assistant_warmup_uses_the_chat_context(context_policy, monkeypatch, override, expected, cpu_only):
    import urllib.request
    from autoyou_agents.assistant_agent.website.backend import app as backend

    if cpu_only:
        monkeypatch.setenv("AUTOYOU_OLLAMA_CPU_MODELS", "synthetic-model:latest")
    # The real test-root guard stays in force. Only this module's view of the
    # environment is replaced, and urlopen is intercepted before any network.
    values = {"AI_PROVIDER": "ollama", "OLLAMA_MODEL": "synthetic-model:latest"}
    monkeypatch.setattr(backend, "os", SimpleNamespace(getenv=lambda key, default=None: values.get(key, default)))
    server = SimpleNamespace(STATE=SimpleNamespace(config={"model_behavior": {"num_ctx": override}}))
    monkeypatch.setattr(backend._smc, "_runtime_server", lambda: server)
    sent = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b"{}"

    def fake_urlopen(request, timeout):
        sent.append((request.full_url, json.loads(request.data), timeout))
        return Response()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert backend.warm_ai_model() is True
    assert len(sent) == 1 and sent[0][0].endswith("/api/generate")
    options = {"num_ctx": expected}
    if cpu_only:
        options["num_gpu"] = 0
    assert sent[0][1]["options"] == options
    assert sent[0][1]["keep_alive"] == "15m"


def test_assistant_warmup_stays_disabled_under_test_root(monkeypatch, tmp_path):
    from autoyou_agents.assistant_agent.website.backend import app as backend

    monkeypatch.setenv("AUTOYOU_TEST_ROOT", str(tmp_path))
    assert backend.warm_ai_model() is False
