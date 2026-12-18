# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
"""Optional loopback check. Uses generated media, never the application server or its history."""
import base64
import io
import os
import subprocess
import sys

import pytest

import rest_api
from shared.ollama_gateway import OllamaConversationStore


def _use_loopback_model(monkeypatch, store):
    monkeypatch.setattr(rest_api, "_NATIVE_OLLAMA_HISTORY", store)
    monkeypatch.setattr(rest_api, "_native_ollama_settings", lambda: {
        "model": os.environ["AUTOYOU_TEST_OLLAMA_MULTIMODAL"], "api_base": "http://127.0.0.1:11434",
        "behavior": {"temperature": 0, "num_ctx": 4096, "show_thinking": False}, "presets": {},
    })


@pytest.mark.skipif(not os.environ.get("AUTOYOU_TEST_OLLAMA_MULTIMODAL"), reason="requires a local multimodal Ollama model")
@pytest.mark.parametrize("kind", ["text", "image", "voice"])
@pytest.mark.asyncio
async def test_streamed_multimodal_turn_uses_one_history_entry(kind, tmp_path, monkeypatch):
    assert os.environ.get("AUTOYOU_TEST_ROOT")
    media = []
    metadata = {}
    prompt, expected = "Write a short sentence about a red kite. Include the word kite.", "kite"
    if kind == "image":
        from PIL import Image

        image = io.BytesIO()
        Image.new("RGB", (192, 192), color=(0, 0, 255)).save(image, "PNG")
        media.append(base64.b64encode(image.getvalue()).decode("ascii"))
        prompt, expected = "Name the main color of this image in a short sentence.", "blue"
    elif kind == "voice":
        if sys.platform != "win32":
            pytest.skip("Uses Windows offline speech synthesis to generate the test note.")
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             "Add-Type -AssemblyName System.Speech; "
             "$speaker = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
             "try { $speaker.SetOutputToWaveFile((Join-Path $PWD 'note.wav')); "
             "$speaker.Speak('Repeat exactly. The yellow umbrella is by the front door.') } finally { $speaker.Dispose() }"],
            check=True, cwd=tmp_path, timeout=30
        )
        media.append(base64.b64encode((tmp_path / "note.wav").read_bytes()).decode("ascii"))
        # A recorded note takes the same local STT path as process_chat_message.
        # Some models advertise audio but cannot reliably decipher the raw waveform.
        from shared import voice_messaging
        prompt = await voice_messaging.transcribe_voice_note_async(
            str(tmp_path / "note.wav"),
            settings={"stt": {"model": "base", "device": "cpu", "compute_type": "int8", "language": "en"}},
        )
        expected = "umbrella"
        assert expected in prompt.lower()
        metadata = {"voice_note": {"mode": "recorded_voice_note", "inbound_transcript": prompt}}

    snapshots = []

    async def update(chunk):
        snapshots.append(chunk["content"]["parts"][0]["text"])

    store = OllamaConversationStore()
    _use_loopback_model(monkeypatch, store)
    mime, name = ("audio/wav", "note.wav") if kind == "voice" else ("image/png", "color.png")
    result = await rest_api.send_message_to_native_ollama(
        prompt, "synthetic-turn", metadata=metadata, on_chunk=update,
        attachments=[{"data": data, "mimetype": mime, "filename": name} for data in media],
    )
    assert result["attachments_forwarded"] == len(media)
    answer = result["response"]
    assert expected in answer.lower()
    assert snapshots and all(answer.startswith(part) for part in snapshots)
    history = store.messages("synthetic-turn", "test")
    assert [item["role"] for item in history] == ["system", "user", "assistant"]
    assert all("images" not in message for message in history)
    assert history[-1]["content"] == answer


@pytest.mark.skipif(not os.environ.get("AUTOYOU_TEST_OLLAMA_MULTIMODAL"), reason="requires a local Ollama model")
def test_live_admin_reply_preserves_selection_in_the_next_draft(monkeypatch):
    """Run the browser, real ASGI job endpoints and local model with isolated bootstrap/history."""
    from urllib.parse import urlsplit

    from fastapi.testclient import TestClient
    from tests.server.admin.test_admin_chat_jobs_routes import application
    from tests.server.admin.test_admin_ui_refresh_stability import _Stub, _bootstrap_json, _launch, _open, sync_api

    assert os.environ.get("AUTOYOU_TEST_ROOT")
    _use_loopback_model(monkeypatch, OllamaConversationStore())

    async def handler(request, url, **kwargs):
        result = await rest_api.send_message_to_native_ollama(
            request.message, "synthetic-live-admin", on_chunk=kwargs["on_chunk"]
        )
        return {"session_id": request.session_id, "response": result["response"]}

    app, _ = application(handler)
    previews, failures = [], []
    stub = _Stub(_bootstrap_json(monkeypatch))
    with TestClient(app) as client, sync_api.sync_playwright() as playwright:
        def dispatch(route):
            path = urlsplit(route.request.url).path
            response = client.request(route.request.method, path, content=route.request.post_data,
                                      headers={"Content-Type": "application/json"})
            body = response.json()
            if body.get("preview"):
                previews.append(body["preview"])
            route.fulfill(status=response.status_code, json=body)

        browser = _launch(playwright)
        try:
            page = _open(browser, stub, failures)
            page.route("http://admin.test/api/chat", dispatch)
            page.route("http://admin.test/api/chat/requests/**", dispatch)
            page.locator('.ayu-nav-btn[data-action="nav:chat"]').click()
            page.wait_for_function("window.__admin.state.chat.loaded")
            editor = page.locator('[data-role="chat-input"]')
            editor.fill("Write a Markdown report headed '## Kites' with 12 numbered tips on flying kites.")
            page.locator('[data-action="chat-send"]').click()
            editor.fill("Synthetic next draft")
            editor.evaluate("(field) => { window.savedField = field; field.setSelectionRange(3, 8); }")
            page.wait_for_function("document.querySelector('.ayu-chat-message.assistant:not([data-chat-preview]) .ay-rich h2')",
                                   timeout=120000)
            assert previews and not failures
            assert page.locator(".ayu-chat-message.assistant").count() == 1
            assert editor.input_value() == "Synthetic next draft"
            assert page.evaluate("document.activeElement === savedField && savedField.selectionStart === 3 && savedField.selectionEnd === 8")
        finally:
            browser.close()
