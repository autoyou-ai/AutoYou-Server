# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
import json

import pytest

import rest_api
from shared.chat_preview import ChatPreview, MAX_PREVIEW
from shared.ollama_gateway import _read_chat_stream, OllamaGatewayError


def test_preview_replaces_partial_text_and_ignores_private_parts():
    preview = ChatPreview()
    assert not preview.update({"content": {"parts": [{"thought": True, "text": "private"}, {"functionCall": {"name": "tool"}}]}})
    assert preview.update({"partial": True, "message": {"parts": [{"text": "This "}]}})
    assert preview.update({"partial": True, "content": {"parts": [{"text": "works"}]}})
    assert preview.text == "This works"
    assert not preview.update({"content": {"parts": [{"text": "This works"}]}})
    assert preview.update({"_autoyou_progress": True})
    assert preview.text == "This works"
    assert preview.update({"_autoyou_stream_reset": True})
    assert not preview.text
    assert preview.update({"type": "content", "content": "a" * (MAX_PREVIEW + 10)})
    assert len(preview.text) == MAX_PREVIEW


@pytest.mark.asyncio
@pytest.mark.parametrize("done", [True, False])
async def test_ollama_commits_only_complete_turns_and_keeps_thoughts_private(done):
    async def frames():
        yield b'{"message":{"thinking":"private"}}\n'
        yield b'{"message":{"content":"A"}}\n'
        yield b'{"message":{"content":" test"}}\n'
        if done:
            yield b'{"done":true,"message":{"content":"."}}\n'

    previews = []

    async def receive(text):
        previews.append(text)

    if not done:
        with pytest.raises(OllamaGatewayError, match="did not complete"):
            await _read_chat_stream(frames(), receive, False)
    else:
        result = await _read_chat_stream(frames(), receive, True)
        assert result["message"] == {"content": "A test.", "thinking": "private"}
    assert previews[0] == "A" and "private" not in str(previews)


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupted", [False, True])
async def test_adk_stream_splits_utf8_and_ignores_partial_as_final(monkeypatch, interrupted):
    answer = "## Result\n\ncaf\u00e9 **ready**"
    payloads = []
    previews = []
    monkeypatch.setattr(rest_api, "_show_thinking_enabled", lambda: False)
    monkeypatch.setenv("AUTOYOU_CHAT_STREAM", "1")

    class Session:
        status = 200

        def __init__(self, **kwargs):
            self.content = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def post(self, url, json, **kwargs):
            payloads.append(json)
            return self

        async def iter_any(self):
            for part in [{"thought": True, "text": "hidden"}, {"text": "## Result"}, {"text": "\n\n"}, {"text": "caf\u00e9"}]:
                event = {"partial": True, "content": {"role": "model", "parts": [part]}}
                yield ("data: " + json.dumps(event) + "\n\n").encode()
            if not interrupted:
                event = {"content": {"role": "model", "parts": [{"text": answer}]}}
                data = ("data: " + json.dumps(event, ensure_ascii=False) + "\r\n\r\n").encode()
                for byte in data:
                    yield bytes([byte])
                # An echoed user event must never turn the committed answer into an interruption.
                yield b'data: {"partial":true,"content":{"role":"user","parts":[{"text":"echo"}]}}\n\n'

    monkeypatch.setattr(rest_api.aiohttp, "ClientSession", Session)
    result = await rest_api.send_message_to_ai_agent("synthetic-user", "synthetic-session", "test",
                                                     "http://synthetic.test", on_chunk=previews.append)
    assert payloads[0]["streaming"]
    assert previews[0]["content"]["parts"] == [{"text": "## Result"}]
    assert "hidden" not in str(previews)
    if interrupted:
        assert result["errorCode"] == "interrupted_stream"
    else:
        assert result["content"]["parts"] == [{"text": answer}]


@pytest.mark.asyncio
async def test_disabled_previews_and_split_thinking_tags(monkeypatch):
    frames = []
    monkeypatch.setenv("AUTOYOU_CHAT_STREAM", "off")
    await rest_api._emit_answer_preview(frames.append, "disabled")
    assert not frames and not rest_api._live_previews(frames.append)
    monkeypatch.setenv("AUTOYOU_CHAT_STREAM", "1")
    assert not rest_api._live_previews(None)
    monkeypatch.setattr(rest_api, "_show_thinking_enabled", lambda: False)
    await rest_api._emit_answer_preview(frames.append, "<think>private")
    await rest_api._emit_answer_preview(frames.append, "<think>private</think>Public")
    assert frames == [{"content": {"role": "model", "parts": [{"text": "Public"}]}}]
