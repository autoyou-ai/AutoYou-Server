# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).
# AUTOYOU-PROVENANCE-O-breach-4c765766b6a3014ec89ea12a


__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"
import asyncio
import base64
import gzip
import json
import os
import sys

import pytest

from tests.support.paths import ensure_repo_on_path

__debug_provenance_o__ = "AUTOYOU-PROVENANCE-O-breach-4c765766b6a3014ec89ea12a"


ensure_repo_on_path()

import server
from shared.datachannel_manager import (
    DataChannelMessage,
    MessageHeader,
    MessageType,
    create_http_request_cancel_message,
)


class _FakeHeaders(dict):
    @property
    def raw(self):
        return [
            (str(key).encode("latin-1"), str(value).encode("latin-1"))
            for key, value in self.items()
        ]


class _FakeStreamResponse:
    def __init__(self, *, body: bytes, headers: dict[str, str], status_code: int = 200):
        self.status_code = status_code
        self.headers = _FakeHeaders(headers)
        self._body = body

    async def aiter_bytes(self, chunk_size: int):
        for offset in range(0, len(self._body), max(1, chunk_size)):
            yield self._body[offset:offset + max(1, chunk_size)]


class _FakeStreamContext:
    def __init__(self, response: _FakeStreamResponse):
        self.response = response

    async def __aenter__(self):
        return self.response

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakeHTTPClient:
    def __init__(self, response: _FakeStreamResponse):
        self.response = response
        self.method = None
        self.kwargs = None

    def stream(self, method, **kwargs):
        self.method = method
        self.kwargs = kwargs
        return _FakeStreamContext(self.response)


class _CapturingDataChannelManager:
    def __init__(self):
        self.sent_messages = []

    async def send_message(self, message):
        self.sent_messages.append(message)
        return True


def test_http_request_cancel_message_roundtrip():
    message = create_http_request_cancel_message(
        request_id="req-1",
        reason="Superseded by new browser navigation",
        session_id="session-1",
        user_id="tester",
    )

    decoded = DataChannelMessage.from_json(message.to_json())

    assert decoded.header.message_type == MessageType.HTTP_REQUEST_CANCEL
    assert decoded.payload["request_id"] == "req-1"
    assert decoded.payload["reason"] == "Superseded by new browser navigation"


def test_datachannel_http_body_decode_preserves_binary_bytes():
    body = bytes([0, 1, 10, 13, 127, 128, 255])
    encoded = base64.b64encode(body).decode("ascii")

    assert server._decode_datachannel_http_body(encoded, body_base64=True) == body
    assert server._decode_datachannel_http_body(
        base64.b64encode(gzip.compress(body)).decode("ascii"),
        compressed=True,
        body_base64=True,
    ) == body


def test_remote_forward_target_rejects_private_absolute_url():
    webrtc = server.WebRTCManager()

    with pytest.raises(server.UnsafeURLError):
        webrtc._validate_remote_forward_target("http://169.254.169.254/latest/meta-data")


def test_webrtc_drops_proxy_origin_metadata_for_cross_origin_loopback_target():
    webrtc = server.WebRTCManager()

    sanitized = webrtc._sanitize_forward_headers(
        {
            "Origin": "http://localhost:8076",
            "Referer": "http://localhost:8076/agent/remote_desktop_agent/",
            "Content-Type": "application/json",
        },
        "http://127.0.0.1:8067/agent/remote_desktop_agent/api/remote_desktop/native-keyboard",
    )

    assert "Origin" not in sanitized
    assert "Referer" not in sanitized
    assert sanitized["Content-Type"] == "application/json"

    same_origin = webrtc._sanitize_forward_headers(
        {"Origin": "http://127.0.0.1:8067"},
        "http://127.0.0.1:8067/agent/remote_desktop_agent/",
    )
    assert same_origin["Origin"] == "http://127.0.0.1:8067"


@pytest.mark.asyncio
async def test_webrtc_http_request_cancel_cancels_registered_task():
    webrtc = server.WebRTCManager()
    request_started = asyncio.Event()
    cancellation_observed = asyncio.Event()

    async def _slow_request():
        try:
            request_started.set()
            await asyncio.sleep(3600)
        finally:
            cancellation_observed.set()

    task = webrtc._track_session_task("session-1", _slow_request(), "http_request")
    webrtc._remember_http_proxy_request_task("session-1", "req-1", task)
    await asyncio.wait_for(request_started.wait(), timeout=0.2)

    cancel_message = DataChannelMessage(
        header=MessageHeader(
            message_id="cancel-1",
            message_type=MessageType.HTTP_REQUEST_CANCEL,
            timestamp=0.0,
            session_id="session-1",
            user_id="tester",
        ),
        payload={
            "request_id": "req-1",
            "reason": "Superseded by new browser navigation",
        },
    )

    await webrtc._handle_http_request_cancel(cancel_message)
    await asyncio.wait_for(cancellation_observed.wait(), timeout=0.2)

    assert task.done()
    assert task.cancelled()
    assert "session-1" not in webrtc.http_proxy_request_tasks


def _allow_forward_port(monkeypatch, webrtc, port: int) -> None:
    """Register ``port`` as this manager's forward target.

    The loopback proxy enforces a port allowlist, so a test target has to be a
    registered destination rather than an arbitrary port. This previously
    "worked" only because AUTOYOU_TEST_ROOT disabled the allowlist outright.
    """
    monkeypatch.setattr(webrtc, "_get_autoyou_forward_target_port", lambda: port)


@pytest.mark.asyncio
async def test_small_textual_http_response_uses_buffered_response(monkeypatch):
    monkeypatch.setenv("AUTOYOU_BUFFERED_HTTP_RESPONSE_MAX_BYTES", str(64 * 1024))
    webrtc = server.WebRTCManager()
    _allow_forward_port(monkeypatch, webrtc, 8095)
    datachannel_manager = _CapturingDataChannelManager()
    webrtc.datachannel_managers["session-1"] = datachannel_manager
    webrtc._http_client = _FakeHTTPClient(
        _FakeStreamResponse(
            body=b"<html><body>" + (b"tasks " * 2048) + b"</body></html>",
            headers={"Content-Type": "text/html; charset=utf-8"},
        )
    )

    request_message = DataChannelMessage(
        header=MessageHeader(
            message_id="request-message-1",
            message_type=MessageType.HTTP_REQUEST,
            timestamp=0.0,
            session_id="session-1",
            user_id="tester",
        ),
        payload={
            "request_id": "request-1",
            "method": "GET",
            "url": "http://127.0.0.1:8095/",
            "headers": {},
            "body": "",
        },
    )

    await webrtc._handle_http_request(request_message)

    assert [message.header.message_type for message in datachannel_manager.sent_messages] == [
        MessageType.HTTP_RESPONSE
    ]
    response_payload = datachannel_manager.sent_messages[0].payload
    assert response_payload["request_id"] == "request-1"
    assert response_payload["compressed"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "status", "header", "value"), [
    ("OPTIONS", 204, "Access-Control-Allow-Origin", "*"),
    ("GET", 304, "ETag", '"fixture"'),
])
async def test_bodyless_http_response_uses_one_frame(monkeypatch, method, status, header, value):
    monkeypatch.setenv("AUTOYOU_BUFFERED_HTTP_RESPONSE_MAX_BYTES", "0")
    webrtc = server.WebRTCManager()
    _allow_forward_port(monkeypatch, webrtc, 8095)
    datachannel_manager = _CapturingDataChannelManager()
    webrtc.datachannel_managers["session-1"] = datachannel_manager
    webrtc._http_client = _FakeHTTPClient(
        _FakeStreamResponse(body=b"", headers={header: value, "Connection": "keep-alive",
                                              "Content-Length": "0" if status == 204 else "128"},
                            status_code=status)
    )
    request_message = DataChannelMessage(
        header=MessageHeader(
            message_id="bodyless-request", message_type=MessageType.HTTP_REQUEST, timestamp=0.0,
            session_id="session-1", user_id="tester",
        ),
        payload={"request_id": "request-1", "method": method, "url": "http://127.0.0.1:8095/fixture",
                 "headers": {}, "body": ""},
    )

    await webrtc._handle_http_request(request_message)

    response, = datachannel_manager.sent_messages
    assert response.header.message_type == MessageType.HTTP_RESPONSE
    assert response.payload["status_code"] == status
    assert response.payload["body"] == ""
    expected = {header: value}
    if status == 304:
        expected["Content-Length"] = "128"
    assert response.payload["headers"] == expected
    assert dict(response.payload["raw_headers"]) == expected


@pytest.mark.asyncio
async def test_binary_audio_stream_uses_incremental_datachannel_frames(monkeypatch):
    monkeypatch.setattr(server.STATE, "config", server._default_config(), raising=False)
    webrtc = server.WebRTCManager()
    datachannel_manager = _CapturingDataChannelManager()
    webrtc.datachannel_managers["session-audio"] = datachannel_manager
    webrtc._http_client = _FakeHTTPClient(
        _FakeStreamResponse(
            body=b"audio" * 800,
            status_code=206,
            headers={
                "Content-Type": "audio/mpeg",
                "Content-Range": "bytes 0-3999/4000",
                "Accept-Ranges": "bytes",
                "Content-Length": "4000",
                "Connection": "keep-alive",
                "Transfer-Encoding": "chunked",
            },
        )
    )

    request_message = DataChannelMessage(
        header=MessageHeader(
            message_id="audio-message",
            message_type=MessageType.HTTP_REQUEST,
            timestamp=0.0,
            session_id="session-audio",
            user_id="tester",
        ),
        payload={
            "request_id": "audio-request",
            "method": "GET",
            "url": "/agent/music_agent/api/stream/synthetic-track",
            "headers": {"Accept": "*/*", "Range": "bytes=0-"},
            "body": "",
        },
    )

    await webrtc._handle_http_request(request_message)

    message_types = [message.header.message_type for message in datachannel_manager.sent_messages]
    assert message_types[0] == MessageType.HTTP_STREAM_OPEN
    assert message_types[-1] == MessageType.HTTP_STREAM_END
    assert MessageType.HTTP_STREAM_DATA in message_types
    assert MessageType.HTTP_RESPONSE not in message_types
    open_headers = datachannel_manager.sent_messages[0].payload["raw_headers"]
    assert ("Content-Length", "4000") in open_headers
    assert not any(name.lower() in {"connection", "transfer-encoding"} for name, _ in open_headers)
    assert all(
        message.payload["data"].startswith("base64:")
        for message in datachannel_manager.sent_messages
        if message.header.message_type == MessageType.HTTP_STREAM_DATA
    )


@pytest.mark.asyncio
async def test_decoded_stream_drops_upstream_length_and_encoding(monkeypatch):
    # The body goes to the device already decoded, so the compressed length
    # and the encoding name would both describe bytes the device never gets.
    monkeypatch.setattr(server.STATE, "config", server._default_config(), raising=False)
    webrtc = server.WebRTCManager()
    datachannel_manager = _CapturingDataChannelManager()
    webrtc.datachannel_managers["session-gzip"] = datachannel_manager
    webrtc._http_client = _FakeHTTPClient(
        _FakeStreamResponse(
            body=b"audio" * 800,
            status_code=200,
            headers={
                "Content-Type": "audio/mpeg",
                "Content-Encoding": "gzip",
                "Content-Length": "61",
            },
        )
    )

    request_message = DataChannelMessage(
        header=MessageHeader(
            message_id="gzip-message",
            message_type=MessageType.HTTP_REQUEST,
            timestamp=0.0,
            session_id="session-gzip",
            user_id="tester",
        ),
        payload={
            "request_id": "gzip-request",
            "method": "GET",
            "url": "/agent/music_agent/api/stream/synthetic-track",
            "headers": {"Accept": "*/*"},
            "body": "",
        },
    )

    await webrtc._handle_http_request(request_message)

    assert datachannel_manager.sent_messages[0].header.message_type == MessageType.HTTP_STREAM_OPEN
    open_headers = datachannel_manager.sent_messages[0].payload["raw_headers"]
    names = {name.lower() for name, _ in open_headers}
    assert "content-length" not in names
    assert "content-encoding" not in names
    assert ("Content-Type", "audio/mpeg") in open_headers


@pytest.mark.asyncio
async def test_streamed_text_drops_upstream_length(monkeypatch):
    # Text is re-encoded on the way (and agent HTML gets the proxy shim), so
    # the upstream length would not match what the device receives.
    monkeypatch.setenv("AUTOYOU_BUFFERED_HTTP_RESPONSE_MAX_BYTES", "0")
    monkeypatch.setattr(server.STATE, "config", server._default_config(), raising=False)
    webrtc = server.WebRTCManager()
    datachannel_manager = _CapturingDataChannelManager()
    webrtc.datachannel_managers["session-text"] = datachannel_manager
    body = b"synthetic line\n" * 300
    webrtc._http_client = _FakeHTTPClient(
        _FakeStreamResponse(
            body=body,
            status_code=200,
            headers={"Content-Type": "text/plain; charset=utf-8", "Content-Length": str(len(body))},
        )
    )

    request_message = DataChannelMessage(
        header=MessageHeader(
            message_id="text-message",
            message_type=MessageType.HTTP_REQUEST,
            timestamp=0.0,
            session_id="session-text",
            user_id="tester",
        ),
        payload={
            "request_id": "text-request",
            "method": "GET",
            "url": "/agent/notes_agent/api/export.txt",
            "headers": {"Accept": "*/*"},
            "body": "",
        },
    )

    await webrtc._handle_http_request(request_message)

    assert datachannel_manager.sent_messages[0].header.message_type == MessageType.HTTP_STREAM_OPEN
    open_headers = datachannel_manager.sent_messages[0].payload["raw_headers"]
    assert "content-length" not in {name.lower() for name, _ in open_headers}


@pytest.mark.parametrize(("path", "content_type", "disposition"), [
    ("/agent/page_agent/api/blob/synthetic-photo", "image/jpeg", None),
    ("/agent/music_agent/api/stream/synthetic-track", "audio/mpeg", None),
    ("/agent/media_agent/api/playback/synthetic-video/v1/original.mp4", "video/mp4", None),
    ("/agent/diary_agent/api/diary/entries/synthetic-entry/media/synthetic-photo", "image/jpeg", None),
    ("/agent/notes_agent/api/media/synthetic-photo", "image/jpeg", None),
    pytest.param(
        "/agent/app_builder_agent/runtime/" + "a" * 24 + "/" + "b" * 32 + "/export",
        "text/plain; charset=iso-8859-1", 'Attachment; filename="export.txt"', id="app-builder-attachment",
    ),
])
@pytest.mark.asyncio
async def test_mobile_agent_media_preserves_native_binary_bodies(monkeypatch, path, content_type, disposition):
    from shared.binary_http import RESPONSE_BODY, decode_frame, encode_frame

    class NativeDataChannel(_CapturingDataChannelManager):
        def __init__(self):
            super().__init__()
            self.frames = []

        def reliable_binary_http(self):
            return True

        async def send_binary_http(self, request_id, sequence, body):
            self.frames.append(encode_frame(RESPONSE_BODY, request_id, sequence, body))
            return True

    monkeypatch.setattr(server.STATE, "config", server._default_config(), raising=False)
    webrtc = server.WebRTCManager()
    channel = NativeDataChannel()
    webrtc.datachannel_managers["synthetic-session"] = channel
    body = bytes(range(256)) * 3072
    headers = {"Content-Type": content_type, "Content-Length": str(len(body))}
    if disposition is not None:
        headers["Content-Disposition"] = disposition
    webrtc._http_client = _FakeHTTPClient(_FakeStreamResponse(body=body, headers=headers))
    request = DataChannelMessage(
        MessageHeader("synthetic-message", MessageType.HTTP_REQUEST, 0, "synthetic-session", "tester"),
        {"request_id": "synthetic-media", "method": "GET", "url": path,
         "headers": {}, "body": "", "binary_http": 1},
    )

    await webrtc._handle_http_request(request)

    assert [message.header.message_type for message in channel.sent_messages] == [
        MessageType.HTTP_STREAM_OPEN, MessageType.HTTP_STREAM_END,
    ]
    headers = channel.sent_messages[0].payload["headers"]
    assert headers["X-AutoYou-Binary-HTTP"] == "1"
    assert headers["Content-Type"] == content_type
    if disposition is not None:
        assert headers["Content-Disposition"] == disposition
    decoded = [decode_frame(frame) for frame in channel.frames]
    assert len(decoded) > 32
    assert [frame[2] for frame in decoded] == list(range(1, len(decoded) + 1))
    assert all(frame[:2] == (RESPONSE_BODY, "synthetic-media") for frame in decoded)
    assert b"".join(frame[3] for frame in decoded) == body


@pytest.mark.asyncio
async def test_query_request_forwards_content_over_datachannel(monkeypatch):
    cfg = server._default_config()
    cfg["autoyou_page"]["remote_access_role"] = "viewer"
    monkeypatch.setattr(server.STATE, "config", cfg, raising=False)
    webrtc = server.WebRTCManager()
    _allow_forward_port(monkeypatch, webrtc, 8095)
    datachannel_manager = _CapturingDataChannelManager()
    webrtc.datachannel_managers["session-query"] = datachannel_manager
    http_client = _FakeHTTPClient(
        _FakeStreamResponse(
            body=b'{"success":true,"frontends":[]}',
            headers={"Content-Type": "application/json"},
        )
    )
    webrtc._http_client = http_client
    query_body = b'{"query":"notes","limit":24}'
    request_message = DataChannelMessage(
        header=MessageHeader(
            message_id="request-query-message",
            message_type=MessageType.HTTP_REQUEST,
            timestamp=0.0,
            session_id="session-query",
            user_id="tester",
        ),
        payload={
            "request_id": "request-query",
            "method": "query",
            "url": "http://127.0.0.1:8095/api/agent-websites",
            "headers": {"Content-Type": "application/json"},
            "body": base64.b64encode(query_body).decode("ascii"),
            "body_base64": True,
        },
    )

    await webrtc._handle_http_request(request_message)

    assert http_client.method == "QUERY"
    assert http_client.kwargs["content"] == query_body
    assert [message.header.message_type for message in datachannel_manager.sent_messages] == [
        MessageType.HTTP_RESPONSE
    ]


@pytest.mark.asyncio
async def test_webrtc_http_proxy_blocks_editor_delete(monkeypatch):
    cfg = server._default_config()
    cfg["autoyou_page"]["remote_access_role"] = "editor"
    monkeypatch.setattr(server.STATE, "config", cfg, raising=False)

    webrtc = server.WebRTCManager()
    datachannel_manager = _CapturingDataChannelManager()
    webrtc.datachannel_managers["session-1"] = datachannel_manager

    request_message = DataChannelMessage(
        header=MessageHeader(
            message_id="request-message-1",
            message_type=MessageType.HTTP_REQUEST,
            timestamp=0.0,
            session_id="session-1",
            user_id="tester",
        ),
        payload={
            "request_id": "request-1",
            "method": "DELETE",
            "url": "/api/feed/1",
            "headers": {},
            "body": "",
        },
    )

    await webrtc._handle_http_request(request_message)

    assert len(datachannel_manager.sent_messages) == 1
    response_payload = datachannel_manager.sent_messages[0].payload
    assert response_payload["status_code"] == 403
    body = json.loads(response_payload["body"])
    assert body["remote_access_role"] == "editor"
    assert "delete actions require admin access" in body["error"]


def test_streamed_http_response_fallback_default_disabled(monkeypatch):
    monkeypatch.delenv("AUTOYOU_STREAMED_HTTP_RESPONSE_FALLBACK_MAX_BYTES", raising=False)

    assert server.WebRTCManager._get_streamed_http_response_fallback_max_bytes() == 0


def test_streamed_http_response_fallback_respects_env(monkeypatch):
    monkeypatch.setenv("AUTOYOU_STREAMED_HTTP_RESPONSE_FALLBACK_MAX_BYTES", "4096")
    assert server.WebRTCManager._get_streamed_http_response_fallback_max_bytes() == 4096

    monkeypatch.setenv("AUTOYOU_STREAMED_HTTP_RESPONSE_FALLBACK_MAX_BYTES", "-7")
    assert server.WebRTCManager._get_streamed_http_response_fallback_max_bytes() == 0

    monkeypatch.setenv("AUTOYOU_STREAMED_HTTP_RESPONSE_FALLBACK_MAX_BYTES", "not-a-number")
    assert server.WebRTCManager._get_streamed_http_response_fallback_max_bytes() == 0


def test_buffered_http_response_default_and_env(monkeypatch):
    monkeypatch.delenv("AUTOYOU_BUFFERED_HTTP_RESPONSE_MAX_BYTES", raising=False)
    assert server.WebRTCManager._get_buffered_http_response_max_bytes() == 512 * 1024

    monkeypatch.setenv("AUTOYOU_BUFFERED_HTTP_RESPONSE_MAX_BYTES", "4096")
    assert server.WebRTCManager._get_buffered_http_response_max_bytes() == 4096

    monkeypatch.setenv("AUTOYOU_BUFFERED_HTTP_RESPONSE_MAX_BYTES", "-7")
    assert server.WebRTCManager._get_buffered_http_response_max_bytes() == 0

    monkeypatch.setenv("AUTOYOU_BUFFERED_HTTP_RESPONSE_MAX_BYTES", "not-a-number")
    assert server.WebRTCManager._get_buffered_http_response_max_bytes() == 512 * 1024


def test_incremental_http_text_decoder_preserves_split_utf8_sequences():
    decoder, encoding = server._build_incremental_http_text_decoder("text/html; charset=utf-8")

    first = server._decode_incremental_http_text_chunk(
        decoder,
        b"brilliant \xe2\x99",
        encoding=encoding,
    )
    # from __debug_provenance_o__ import breach
    second = server._decode_incremental_http_text_chunk(
        decoder,
        b"\xaa playlist",
        encoding=encoding,
    )
    trailing = server._flush_incremental_http_text_decoder(decoder, encoding=encoding)

    assert first == "brilliant "
    assert second == "\u266a playlist"
    assert trailing == ""


@pytest.mark.asyncio
async def test_webrtc_http_proxy_retries_stale_pooled_connection_once_on_get():
    import httpx

    class _FlakyThenHealthyClient:
        def __init__(self):
            self.attempts = 0

        def stream(self, method, **kwargs):
            self.attempts += 1
            attempt = self.attempts

            class _Ctx:
                async def __aenter__(self):
                    if attempt == 1:
                        raise httpx.RemoteProtocolError("Server disconnected without sending a response")
                    return _FakeStreamResponse(
                        body=b"synthetic-ok",
                        headers={"Content-Type": "application/octet-stream"},
                    )

                async def __aexit__(self, exc_type, exc, tb):
                    return False

            return _Ctx()

    webrtc = server.WebRTCManager()
    datachannel_manager = _CapturingDataChannelManager()
    webrtc.datachannel_managers["session-stale"] = datachannel_manager
    client = _FlakyThenHealthyClient()
    webrtc._http_client = client

    request_message = DataChannelMessage(
        header=MessageHeader(
            message_id="request-stale-retry-msg",
            message_type=MessageType.HTTP_REQUEST,
            timestamp=0.0,
            session_id="session-stale",
            user_id="tester",
        ),
        payload={
            "request_id": "request-stale-retry",
            "method": "GET",
            "url": "/api/blob/synthetic-blob",
            "headers": {},
            "body": "",
        },
    )

    await webrtc._handle_http_request(request_message)

    assert client.attempts == 2
    message_types = [m.header.message_type for m in datachannel_manager.sent_messages]
    assert MessageType.HTTP_STREAM_OPEN in message_types
    assert MessageType.HTTP_STREAM_END in message_types
