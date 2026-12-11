# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License. See LICENSE.
"""Saved text must survive agent HTML and both paired-browser proxy hops."""
from __future__ import annotations

import json
import base64
import gzip
from html.parser import HTMLParser
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from autoyou_agents.shared_tools import scheduler_mission_control as mission
from autoyou_page_service import AutoYouPageService
from core_server.webrtc_engine import WebRTCManager
from shared.html_rendering import rewrite_agent_html_attributes
from shared import agent_web_kit


SAVED_TEXT = (
    "Synthetic result\n</ScRiPt><p id='synthetic-spill'>Saved markup</p>\n"
    "<!--<script>\n<a href='/reference'>Reference</a> & < >\n"
    "Unicode separators: \u2028\u2029; quotes: \" and '\n"
)


class Scripts(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.scripts = []
        self.current = None
        self.spilled = False

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.current = ""
        if dict(attrs).get("id") == "synthetic-spill":
            self.spilled = True

    def handle_endtag(self, tag):
        if tag == "script" and self.current is not None:
            self.scripts.append(self.current)
            self.current = None

    def handle_data(self, data):
        if self.current is not None:
            self.current += data


def read_bootstrap(shell, name):
    parser = Scripts()
    parser.feed(shell)
    assert not parser.spilled, "Saved markup escaped the bootstrap script into the page"
    script = next(source for source in parser.scripts if name in source)
    return json.loads(script.partition("=")[2].strip().removesuffix(";"))


def proxied(shell, agent_name):
    shell = AutoYouPageService._inject_agent_proxy_shim(shell.encode(), agent_name)
    return WebRTCManager._inject_agent_proxy_shim(shell, "/agent/" + agent_name).decode()


def shared_kit_asset(path, prefix):
    """Serve the page host's shared assets separately from the agent backend."""
    if path.startswith(prefix + "/" + agent_web_kit.ASSET_PREFIX):
        return agent_web_kit.asset(path.removeprefix(prefix + "/"))
    return None


def test_proxy_rewrites_only_real_url_attributes_and_keeps_original_bytes():
    content = (
        b'<!DoCtYpE html>\r\n<html><head><script>var sample = "href=\'/reference\'";</script>'
        b'<style>p:after { content: "src=\'/sample\'"; }</style></head><body>'
        b'<!-- <img src="/comment"> --><p>href="/text" &amp; \xc3\xa9</p>'
        b'<a data-sample="href=\'/data\'" data-href="/unchanged" href="/reference?q=1&amp;x=2">Link</a>'
        b'<img SRC=/picture.png><form action=\'/save\'></form><source src="/media"/>'
        b'<a href="/agent/other_agent/">Other</a><a href="//example.test/">External</a>'
        b'<a href="/agent-websites?tab=all">Apps</a><a href="/api/agent-directory">Directory</a>'
        b'</body></html>'
    )
    expected = content.replace(b' href="/reference', b' href="/agent/synthetic_agent/reference')
    expected = expected.replace(b'SRC=/picture.png', b'SRC=/agent/synthetic_agent/picture.png')
    expected = expected.replace(b"action='/save'", b"action='/agent/synthetic_agent/save'")
    expected = expected.replace(b'src="/media"', b'src="/agent/synthetic_agent/media"')
    rewritten = rewrite_agent_html_attributes(content, "/agent/synthetic_agent")
    assert rewritten == expected
    assert rewrite_agent_html_attributes(rewritten, "/agent/synthetic_agent") == expected


@pytest.fixture
def scheduler_payload(monkeypatch):
    def payload(kind):
        return {
            "success": True,
            "agent_kind": kind,
            "agent_name": mission.AGENT_META[kind]["agent_name"],
            "meta": mission.AGENT_META[kind],
            "auth": {"authenticated": True, "required": False, "auth_mode": "open"},
            "items": [], "total": 0, "stats": [], "activity": [],
            "targets": {"options": []},
            "queue": {"pending_count": 1, "ready_count": 0, "items": [{
                "id": "synthetic-queue", "message_preview": SAVED_TEXT,
                "source_label": "Synthetic result", "status": "waiting",
            }]},
        }

    monkeypatch.setattr(mission, "_bootstrap_payload", lambda kind, request: payload(kind))
    monkeypatch.setattr(mission, "_build_dashboard_payload", lambda kind, request: payload(kind))
    monkeypatch.setattr(mission, "_api_auth_error", lambda *args: None)
    return payload


@pytest.mark.parametrize("kind", ["notify", "tasks"])
def test_scheduler_saved_text_survives_html_and_paired_proxy(kind, scheduler_payload):
    with TestClient(mission.create_scheduler_mission_control_app(kind)) as client:
        response = client.get("/")
    assert response.status_code == 200
    assert read_bootstrap(response.text, "window.__MISSION_CONTROL_BOOTSTRAP__") == scheduler_payload(kind)
    shell = proxied(response.text, mission.AGENT_META[kind]["agent_name"])
    assert read_bootstrap(shell, "window.__MISSION_CONTROL_BOOTSTRAP__") == scheduler_payload(kind)


@pytest.mark.parametrize("factory", ["website", "chat"])
def test_shared_agent_factories_keep_metadata_inside_the_bootstrap(factory, tmp_path, monkeypatch):
    auth = {"authenticated": True, "required": False, "detail": SAVED_TEXT}
    monkeypatch.setattr(mission, "_describe_auth_state", lambda *args: auth)
    monkeypatch.setattr(mission, "_describe_chat_auth_state", lambda *args: auth)
    index = tmp_path / "index.html"
    index.write_text(
        '<html><head><script>window.__BOOTSTRAP__ = __BOOTSTRAP_JSON__;</script></head><body></body></html>',
        encoding="utf-8",
    )
    kwargs = {"agent_name": "synthetic_agent", "title": "Synthetic app", "description": SAVED_TEXT}
    if factory == "website":
        app = mission.create_agent_website_app(**kwargs, index_path=index)
    else:
        app = mission.create_agent_chat_app(**kwargs, frontend_dir=tmp_path)
    with TestClient(app) as client:
        response = client.get("/")
    expected = {**kwargs, "auth": auth}
    assert read_bootstrap(response.text, "window.__BOOTSTRAP__") == expected
    assert read_bootstrap(proxied(response.text, "synthetic_agent"), "window.__BOOTSTRAP__") == expected


@pytest.mark.parametrize("surface", ["notes", "page", "directory"])
def test_other_agent_bootstrap_serializers_preserve_saved_markup(surface):
    if surface == "notes":
        from autoyou_agents.notes_agent.website.backend.app import _serialize_inline_json as serialize
    elif surface == "page":
        from autoyou_agents.page_agent.website.backend.app import PageFeedService
        serialize = PageFeedService._serialize_inline_json
    else:
        serialize = AutoYouPageService._serialize_inline_json
    expected = {"text": SAVED_TEXT}
    shell = '<html><head><script>window.__DATA__ = ' + serialize(expected) + ';</script></head><body></body></html>'
    assert read_bootstrap(shell, "window.__DATA__") == expected
    assert read_bootstrap(proxied(shell, "synthetic_agent"), "window.__DATA__") == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("buffered", [False, True])
@pytest.mark.parametrize("kind", ["notify", "tasks"])
async def test_scheduler_html_survives_datachannel_response_modes(buffered, kind, scheduler_payload, monkeypatch):
    import httpx
    import server
    from shared.datachannel_manager import DataChannelMessage, MessageHeader, MessageType

    class Capture:
        def __init__(self):
            self.messages = []

        async def send_message(self, message):
            self.messages.append(message)
            return True

    prefix = "/agent/" + mission.AGENT_META[kind]["agent_name"]
    with TestClient(mission.create_scheduler_mission_control_app(kind)) as client:
        shell = AutoYouPageService._inject_agent_proxy_shim(client.get("/").content, mission.AGENT_META[kind]["agent_name"])
    monkeypatch.setattr(server.STATE, "config", server._default_config())
    capture = Capture()
    webrtc = server.WebRTCManager()
    webrtc.datachannel_managers["synthetic-session"] = capture
    monkeypatch.setattr(webrtc, "_get_buffered_http_response_max_bytes", lambda: 512 * 1024 if buffered else 0)
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, content=shell, headers={"Content-Type": "text/html; charset=utf-8"})
    )) as upstream:
        webrtc._http_client = upstream
        await webrtc._handle_http_request(DataChannelMessage(
            header=MessageHeader(message_id="synthetic-message", message_type=MessageType.HTTP_REQUEST,
                                 timestamp=0.0, session_id="synthetic-session", user_id="synthetic-user"),
            payload={"request_id": "synthetic-request", "method": "GET", "url": prefix + "/", "headers": {}, "body": ""},
        ))
    if buffered:
        response, = [message for message in capture.messages if message.header.message_type == MessageType.HTTP_RESPONSE]
        assert response.payload["status_code"] == 200
        body = response.payload["body"]
        if response.payload.get("compressed"):
            body = gzip.decompress(base64.b64decode(body)).decode()
    else:
        assert any(message.header.message_type == MessageType.HTTP_STREAM_END for message in capture.messages)
        frames = [message.payload for message in capture.messages if message.header.message_type == MessageType.HTTP_STREAM_DATA]
        body = "".join(frame["data"] for frame in sorted(frames, key=lambda frame: frame["seq"]))
    assert read_bootstrap(body, "window.__MISSION_CONTROL_BOOTSTRAP__") == scheduler_payload(kind)


@pytest.mark.parametrize("engine", ["chromium", "webkit"])
@pytest.mark.parametrize("kind", ["notify", "tasks"])
def test_mobile_scheduler_loads_saved_markup_through_both_proxy_hops(engine, kind, scheduler_payload):
    browser_api = pytest.importorskip("playwright.sync_api")
    prefix = "/agent/" + mission.AGENT_META[kind]["agent_name"]
    failures, paths = [], []
    with TestClient(mission.create_scheduler_mission_control_app(kind)) as client:
        shell = proxied(client.get("/").text, mission.AGENT_META[kind]["agent_name"])

        def serve(route):
            path = urlsplit(route.request.url).path
            paths.append(path)
            if path == prefix + "/":
                return route.fulfill(content_type="text/html", body=shell)
            kit = shared_kit_asset(path, prefix)
            if kit:
                return route.fulfill(body=kit[0], headers=kit[1])
            if path.startswith(prefix + "/"):
                response = client.get(path.removeprefix(prefix))
                return route.fulfill(status=response.status_code, body=response.content,
                                     content_type=response.headers.get("content-type", "application/octet-stream"))
            if urlsplit(route.request.url).hostname == "example.test":
                failures.append(path)
            return route.abort()

        with browser_api.sync_playwright() as automation:
            browser = getattr(automation, engine).launch()
            context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
            context.route("**/*", serve)
            page = context.new_page()
            page.on("pageerror", lambda error: failures.append(str(error)))
            page.goto("https://example.test" + prefix + "/")
            page.wait_for_function("window.state && state.dashboard !== null")
            assert page.evaluate("window.__MISSION_CONTROL_BOOTSTRAP__.queue.items[0].message_preview") == SAVED_TEXT
            assert page.locator("#synthetic-spill").count() == 0
            assert page.locator("#topbar-title").inner_text() == mission.AGENT_META[kind]["title"]
            page.locator('[data-view="queue"]').click()
            assert page.locator("#queue-list").inner_text().find("Saved markup") >= 0
            assert prefix + "/assets/app.js" in paths
            assert prefix + "/api/dashboard" in paths
            assert failures == []
            context.close()
            browser.close()


@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_mobile_organizer_can_render_its_authenticator_gate(engine, monkeypatch):
    browser_api = pytest.importorskip("playwright.sync_api")
    from autoyou_agents.organizer_agent.website.backend import app as organizer

    monkeypatch.setattr(mission, "_get_agent_security_settings", lambda name: {
        "auth_mode": "totp", "auth_required": True, "session_ttl_days": 30,
    })
    monkeypatch.setattr(mission, "_totp_capabilities", lambda: {"totp_configured": True})
    monkeypatch.setattr(mission, "_agent_session_is_valid", lambda *args: False)
    monkeypatch.setattr(mission, "_shared_session_authenticates", lambda *args: False)
    prefix = "/agent/organizer_agent"
    errors, asset_statuses = [], []
    with TestClient(organizer.app) as client:
        denied = client.get("/api/content/summary")
        assert denied.status_code == 401
        assert denied.json()["auth"]["required"] is True
        assert client.get("/api/content/assets/content-screen.js").status_code == 200
        assert client.get("/api/content/assets/not-a-bundled-file.js").status_code == 404
        shell = proxied(client.get("/").text, "organizer_agent")

        def serve(route):
            path = urlsplit(route.request.url).path
            if path == prefix + "/":
                return route.fulfill(content_type="text/html", body=shell)
            kit = shared_kit_asset(path, prefix)
            if kit:
                return route.fulfill(body=kit[0], headers=kit[1])
            if path.startswith(prefix + "/"):
                response = client.get(path.removeprefix(prefix))
                if path.startswith(prefix + "/api/content/assets/"):
                    asset_statuses.append(response.status_code)
                return route.fulfill(status=response.status_code, body=response.content,
                                     content_type=response.headers.get("content-type", "application/octet-stream"))
            return route.abort()

        with browser_api.sync_playwright() as automation:
            browser = getattr(automation, engine).launch()
            context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
            context.route("**/*", serve)
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto("https://example.test" + prefix + "/")
            page.get_by_role("dialog", name="Unlock My Content").wait_for()
            assert asset_statuses == [200] * 5
            assert errors == []
            context.close()
            browser.close()
