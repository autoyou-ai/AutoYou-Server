# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
"""Background refreshes must not move the reader, and Interact video must stay light.

Rebuilding the entire admin page when polled data changed used to drop
keyboard focus to the page body, send inner scroll boxes back to their top, and
interrupt text selection. Interact polls several times a second, so it showed
the problem most. Interact also shows live camera video now, which must stay off
until asked for, download a picture only when a device sent a new one, and stop
when the person leaves the screen.

The real bundle runs in headless Chromium against stubbed APIs; no live server,
config, or credential store is touched.
"""
from __future__ import annotations

import asyncio
import io
import json
import time
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.support.paths import REPO_ROOT, ensure_repo_on_path

ensure_repo_on_path()

sync_api = pytest.importorskip("playwright.sync_api")

ASSETS = REPO_ROOT / "assets"
EXPOSE_MARKER = "    boot();\n}());"
SHELL = (
    '<!DOCTYPE html><html lang="en" data-theme="light"><head><meta charset="utf-8">'
    '<link rel="stylesheet" href="/assets/admin-ui.css"><link rel="stylesheet" href="/assets/chat-rich.css"></head><body>'
    '<div id="autoyou-admin-root"><p>Loading</p></div>'
    '<script src="/assets/chat-rich.js"></script><script src="/assets/admin-ui.js"></script></body></html>'
)


def _bootstrap_json(monkeypatch) -> str:
    import server

    monkeypatch.setattr(server.STATE, "config", server._default_config())
    payload = asyncio.run(server._build_admin_ui_bootstrap_payload())
    payload.setdefault("config", {}).setdefault("onboarding", {})["wizard_completed"] = True
    return json.dumps(payload, default=str)


def _jpeg() -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (8, 6), (40, 120, 200)).save(buffer, format="JPEG")
    return buffer.getvalue()


class _Stub:
    def __init__(self, bootstrap: str):
        self.bootstrap = bootstrap
        self.script = (ASSETS / "admin-ui.js").read_text(encoding="utf-8")
        assert EXPOSE_MARKER in self.script, "The bundle no longer ends with boot(); update this test's hook"
        self.script = self.script.replace(
            EXPOSE_MARKER,
            "    window.__admin = {state, renderApp, applyBootstrap, withPendingAction, startAdminCall, chatHandleCallFrame, chatUpdateTurn, agentCategoryOf, AGENT_CATEGORIES, refreshChatFollowUps, syncChatTurnControls, loadChatSession, setModal, setScreen, chatNewConversation, chatReadSelectedFiles, sendChatTurn, setNotice};\n" + EXPOSE_MARKER,
        )
        self.picture = _jpeg()
        self.frame_requests: list[dict] = []
        self.feeds = [{"id": "synthetic-cam", "name": "Synthetic Phone", "sequence": 7, "width": 8, "height": 6, "timestamp_ms": 1}]
        self.interact = {"mode": "off", "participants": [], "inputs": [], "selected": []}
        self.listen_posts = []
        self.control_posts = []

    def handle(self, route):
        url = urlsplit(route.request.url)
        path = url.path
        if path == "/":
            return route.fulfill(status=200, content_type="text/html", body=SHELL)
        if path in {"/assets/chat-rich.js", "/assets/chat-rich.css"}:
            return route.fulfill(status=200, content_type="text/css" if path.endswith(".css") else "text/javascript",
                                 body=(ASSETS / path.split("/")[-1]).read_text(encoding="utf-8"))
        if path == "/api/chat/media/synthetic-report":
            return route.fulfill(status=200, content_type="text/markdown", body="## Attached report")
        if path == "/assets/admin-ui.js":
            return route.fulfill(status=200, content_type="application/javascript", body=self.script)
        if path == "/assets/admin-ui.css":
            return route.fulfill(status=200, content_type="text/css",
                                 body=(ASSETS / "admin-ui.css").read_text(encoding="utf-8"))
        if path.startswith("/assets/"):
            return route.fulfill(status=200, content_type="image/png", body=b"")
        if path == "/api/admin/bootstrap":
            return route.fulfill(status=200, content_type="application/json", body=self.bootstrap)
        if path == "/api/chat/session":
            return route.fulfill(json=getattr(self, "chat_response", {}))
        if path == "/api/screen-listen":
            if route.request.method == "POST":
                body = route.request.post_data_json
                self.listen_posts.append(body)
                self.interact.update(body)
                return route.fulfill(json=self.interact)
            return route.fulfill(json={**self.interact, "video_feeds": self.feeds})
        if path == "/api/screen-listen/control":
            body = route.request.post_data_json
            self.control_posts.append(body)
            if body["action"] in {"approve_all", "ask"}:
                self.interact["meet_auto_approve"] = body["action"] == "approve_all"
            return route.fulfill(json={"success": True})
        if path == "/api/screen-listen/frame.jpg":
            query = parse_qs(url.query)
            self.frame_requests.append({key: values[0] for key, values in query.items()})
            sequence = self.feeds[0]["sequence"]
            headers = {"X-AutoYou-Frame-Sequence": str(sequence), "Cache-Control": "no-store"}
            if int(query.get("after", ["0"])[0]) >= sequence:
                return route.fulfill(status=204, headers=headers, body=b"")
            return route.fulfill(status=200, content_type="image/jpeg", headers=headers, body=self.picture)
        return route.fulfill(status=200, content_type="application/json", body="{}")


def _launch(playwright):
    try:
        return playwright.chromium.launch()
    except Exception as exc:  # browser binaries are an optional dev dependency
        pytest.skip(f"Chromium is not installed for Playwright: {exc}")


def _open(browser, stub, failures, height=700):
    page = browser.new_page(viewport={"width": 1280, "height": height})
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.route("http://admin.test/**", stub.handle)
    page.goto("http://admin.test/")
    page.wait_for_selector('[data-action="nav:agents"]')
    return page


def _change_markup_and_poll(page, name):
    """Change visible data so the update has to reach the page."""
    page.evaluate(
        "name => { window.__marker = document.querySelector('.ayu-shell');"
        " window.__admin.state.bootstrap.admin.server_name = name;"
        " window.__admin.renderApp({passive: true}); }",
        name,
    )


def test_background_refresh_keeps_scroll_focus_and_selection(monkeypatch):
    stub = _Stub(_bootstrap_json(monkeypatch))
    failures: list[str] = []
    with sync_api.sync_playwright() as playwright:
        browser = _launch(playwright)
        try:
            page = _open(browser, stub, failures, height=520)
            page.locator('[data-action="nav:agents"]').first.click()
            page.evaluate("window.scrollTo(0, 900)")
            before = page.evaluate("window.scrollY")
            assert before > 400, "the Agents page should be long enough to scroll"
            nav_scroll = page.evaluate("(() => { const nav = document.querySelector('.ayu-nav'); nav.scrollTop = 120; return nav.scrollTop; })()")
            target = page.evaluate(
                "(() => { const button = [...document.querySelectorAll('.ayu-panel [data-action^=\"select-agent:\"]')]"
                ".find(el => { const box = el.getBoundingClientRect(); return box.top > 0 && box.bottom < innerHeight; });"
                " window.__focused = button; button.focus({preventScroll: true}); return button.dataset.action; })()"
            )
            _change_markup_and_poll(page, "Synthetic Renamed")
            assert "Synthetic Renamed" in page.inner_text(".ayu-contextbar")
            assert page.evaluate("window.__marker === document.querySelector('.ayu-shell') && document.activeElement === window.__focused")
            assert abs(page.evaluate("window.scrollY") - before) <= 1, "a background refresh moved the page"
            assert page.evaluate("document.querySelector('.ayu-nav').scrollTop") == nav_scroll, "the menu scrolled back to its top"
            assert page.evaluate("document.activeElement && document.activeElement.dataset.action") == target, (
                "keyboard focus left the button the person was on")

            # Selected text holds the refresh until the selection is cleared.
            page.evaluate(
                "(() => { const text = [...document.querySelectorAll('.ayu-panel p')].find(p => p.getClientRects().length && p.innerText.trim());"
                " const range = document.createRange(); range.selectNodeContents(text);"
                " getSelection().removeAllRanges(); getSelection().addRange(range); })()"
            )
            _change_markup_and_poll(page, "Synthetic Again")
            assert page.evaluate("window.__marker === document.querySelector('.ayu-shell')"), "the refresh cleared selected text"
            assert page.evaluate("getSelection().toString().length > 0")
            page.evaluate("getSelection().removeAllRanges()")
            page.wait_for_function("document.querySelector('.ayu-contextbar').textContent.includes('Synthetic Again')")
            assert "Synthetic Again" in page.inner_text(".ayu-contextbar")
        finally:
            browser.close()
    assert not failures, failures


def test_chat_follow_up_preserves_the_player_composer_and_draft(monkeypatch):
    stub = _Stub(_bootstrap_json(monkeypatch))
    ready = {"role": "assistant", "content": "Synthetic video ready", "attachments": [{"kind": "video", "url": "/api/chat/media/synthetic-video", "available": True, "filename": "synthetic.mp4"}]}
    stub.chat_response = {"messages": [ready, {"role": "assistant", "content": "Synthetic background failure"}], "files": []}
    failures = []
    with sync_api.sync_playwright() as playwright:
        browser = _launch(playwright)
        try:
            page = _open(browser, stub, failures)
            page.evaluate("""ready => {
                const app = window.__admin;
                app.state.screen = 'chat';
                Object.assign(app.state.chat, {loaded: true, loading: false, userId: 'synthetic-admin', sessionId: 'synthetic-chat', messages: [ready], files: [], selected: {user_id: 'synthetic-admin', session_id: 'synthetic-chat', title: 'Synthetic chat'}});
                app.renderApp();
                window.__player = document.querySelector('.ayu-chat-video');
                window.__composer = document.querySelector('[data-role="chat-input"]');
                window.__composer.value = 'Synthetic unsent draft';
                window.__composer.focus();
            }""", ready)
            page.evaluate("window.__admin.refreshChatFollowUps()")
            assert "Synthetic background failure" in page.inner_text('[data-role="chat-messages"]')
            assert page.evaluate("window.__player === document.querySelector('.ayu-chat-video')")
            assert page.evaluate("window.__composer === document.activeElement")
            assert page.input_value('[data-role="chat-input"]') == "Synthetic unsent draft"
            page.evaluate("window.__composer.blur(); window.__admin.renderApp({passive: true});")
            assert page.evaluate("window.__player === document.querySelector('.ayu-chat-video')")
        finally:
            browser.close()
    assert not failures, failures


def test_interact_live_video_is_opt_in_light_and_survives_refreshes(monkeypatch):
    stub = _Stub(_bootstrap_json(monkeypatch))
    failures: list[str] = []
    with sync_api.sync_playwright() as playwright:
        browser = _launch(playwright)
        try:
            page = _open(browser, stub, failures)
            page.evaluate("localStorage.removeItem('autoyou.interact.video')")
            page.locator('[data-action="nav:interact"]').first.click()
            page.wait_for_selector('[data-action="interact-video-toggle"]')
            page.wait_for_timeout(1200)
            assert stub.frame_requests == [], "video downloaded before it was turned on"
            assert "1 device is sending camera video" in page.inner_text('[data-panel-title="Participant cameras"]')

            page.add_style_tag(content=".ayu-interact-video-grid { margin-top: 100vh; }")
            page.locator('[data-action="interact-video-toggle"]').click()
            page.wait_for_selector(".ayu-interact-video-tile", state="attached")
            page.wait_for_timeout(1200)
            assert stub.frame_requests == [], "a picture scrolled out of view was downloaded"
            page.locator(".ayu-interact-video-tile").scroll_into_view_if_needed()
            page.wait_for_selector(".ayu-interact-video-tile.has-frame img[src^='blob:']")
            assert "Synthetic Phone" in page.inner_text(".ayu-interact-video-tile figcaption")
            page.evaluate("window.__grid = document.querySelector('.ayu-interact-video-grid'); window.__src = document.querySelector('.ayu-interact-video-tile img').src")

            # An unchanged camera is asked with its last frame number and sends nothing.
            page.wait_for_timeout(2600)
            assert stub.frame_requests[0] == {"id": "synthetic-cam", "after": "0"}
            assert all(request["after"] == "7" for request in stub.frame_requests[1:])
            assert 2 <= len(stub.frame_requests) <= 5, f"low rate asks about once a second: {stub.frame_requests}"
            assert page.evaluate("document.querySelector('.ayu-interact-video-tile img').src === window.__src")

            # Other parts of the page refreshing keep the same video grid and picture.
            page.evaluate("window.__admin.state.interact.error = 'synthetic'; window.__admin.renderApp({passive: true})")
            assert page.evaluate("window.__grid === document.querySelector('.ayu-interact-video-grid')"), "a refresh reloaded the video"

            # A new frame is fetched; enlarging a picture speeds only that one up.
            stub.feeds[0]["sequence"] = 8
            page.locator(".ayu-interact-video-tile").click()
            page.wait_for_function("document.querySelector('.ayu-interact-video-tile img').src !== window.__src")
            assert page.evaluate("document.querySelector('.ayu-interact-video-tile').classList.contains('focused')")

            # Leaving Interact stops the video and releases the pictures.
            page.locator('[data-action="nav:overview"]').first.click()
            page.wait_for_timeout(300)
            count = len(stub.frame_requests)
            page.wait_for_timeout(1500)
            assert len(stub.frame_requests) == count, "video kept downloading after leaving Interact"
            assert page.evaluate("document.querySelectorAll('.ayu-interact-video-tile').length") == 0

            # The choice to show video is remembered for the next visit.
            assert json.loads(page.evaluate("localStorage.getItem('autoyou.interact.video')"))["on"] is True
        finally:
            browser.close()
    assert not failures, failures


def test_interact_listens_immediately_and_separates_connection_approval_from_policy(monkeypatch):
    stub = _Stub(_bootstrap_json(monkeypatch))
    phone = {"id": "synthetic-phone", "name": "Synthetic Phone", "mode": "interactive", "muted": True}
    tablet = {"id": "synthetic-tablet", "name": "Synthetic Tablet", "mode": "interactive", "muted": False}
    stub.interact.update(control_enabled=True, participants=[phone, tablet])
    failures = []
    with sync_api.sync_playwright() as playwright:
        browser = _launch(playwright)
        try:
            page = _open(browser, stub, failures)
            page.locator('[data-action="nav:interact"]').first.click()
            page.get_by_role("button", name="Listen to Synthetic Phone", exact=True).click()
            page.get_by_text("Muted on device. Ready when they unmute.", exact=True).wait_for()
            assert stub.listen_posts[-1] == {"mode": "selected", "selected": ["synthetic-phone"]}
            assert stub.control_posts == [] and stub.frame_requests == []
            phone["muted"] = False
            stub.interact["receiving"] = [phone["id"]]
            page.get_by_text("Playing on this computer", exact=True).wait_for()

            page.get_by_role("button", name="Listen to everyone", exact=True).click()
            page.get_by_text("Listening to everyone", exact=True).wait_for()
            page.get_by_role("button", name="Stop listening to Synthetic Phone", exact=True).click()
            page.get_by_text("Listening to 1 participant", exact=True).wait_for()
            assert stub.listen_posts[-1] == {"mode": "selected", "selected": ["synthetic-tablet"]}
            page.get_by_role("button", name="Stop listening to Synthetic Tablet", exact=True).click()
            page.get_by_text("Listening is off", exact=True).wait_for()
            assert stub.listen_posts[-1] == {"mode": "off", "selected": []}

            phone.update(control_state="requested", control_id="synthetic-request")
            request = page.locator("article").filter(has_text="Synthetic Phone")
            request.get_by_role("button", name="Allow once", exact=True).wait_for()
            assert request.get_by_role("button", name="Auto-approve paired devices").count() == 0
            request.get_by_role("button", name="Allow until disconnect", exact=True).click()
            page.get_by_role("button", name="Auto-approve paired devices", exact=True).click()
            page.get_by_role("button", name="Require approval", exact=True).wait_for()
            assert stub.control_posts == [
                {"action": "approve_client", "session_id": "synthetic-phone", "control_id": "synthetic-request"},
                {"action": "approve_all"},
            ]
        finally:
            browser.close()
    assert not failures, failures


def test_interact_places_live_and_recent_text_inside_the_sending_device(monkeypatch):
    stub = _Stub(_bootstrap_json(monkeypatch))
    text = "Hello <b>world</b>"
    phone = {"id": "synthetic-phone", "name": "Synthetic Phone", "mode": "interactive", "typing": text}
    tablet = {"id": "synthetic-tablet", "name": "Synthetic Tablet", "mode": "interactive"}
    stub.interact["participants"] = [phone, tablet]
    failures = []
    with sync_api.sync_playwright() as playwright:
        browser = _launch(playwright)
        try:
            page = _open(browser, stub, failures)
            page.locator('[data-action="nav:interact"]').first.click()
            cards = page.locator(".ayu-interact-person")
            preview = cards.filter(has_text=phone["name"]).locator(".ayu-interact-text")
            activity = page.locator(".ayu-interact-feed")
            preview.get_by_text("Typing…", exact=True).wait_for()
            assert preview.locator("p").inner_text() == text
            assert cards.filter(has_text=tablet["name"]).get_by_text(text).count() == 0
            assert activity.get_by_text(text).count() == 0

            del phone["typing"]
            phone["recent_text"] = text
            stub.interact["inputs"] = [{
                "session_id": phone["id"], "name": phone["name"], "kind": "text",
                "value": text, "timestamp": time.time(),
            }]
            preview.get_by_text("Recently sent", exact=True).wait_for()
            activity.get_by_text(text, exact=True).wait_for()

            del phone["recent_text"]
            preview.wait_for(state="detached")
            assert activity.get_by_text(text, exact=True).count() == 1
        finally:
            browser.close()
    assert not failures, failures


def test_every_built_in_agent_is_listed_in_one_category_and_boot_lists_startup_items(monkeypatch):
    from autoyou_agents.shared_tools.agent_install_registry import DEFAULT_AGENT_INSTALL_STATES

    stub = _Stub(_bootstrap_json(monkeypatch))
    failures: list[str] = []
    with sync_api.sync_playwright() as playwright:
        browser = _launch(playwright)
        try:
            page = _open(browser, stub, failures)
            listed = page.evaluate("window.__admin.AGENT_CATEGORIES.flatMap(category => category[2])")
            assert len(listed) == len(set(listed)), "an agent is listed in two categories"
            assert sorted(set(DEFAULT_AGENT_INSTALL_STATES) - set(listed)) == []
            assert page.evaluate("window.__admin.agentCategoryOf({agent_name: 'assistant_agent'})") == "assistant"
            assert page.evaluate("window.__admin.agentCategoryOf({agent_name: 'games_agent'})") == "media"
            assert page.evaluate("window.__admin.agentCategoryOf({agent_name: 'client_browser_control_agent'})") == "assistant"
            # A new agent from outside the list is grouped by what it does.
            assert page.evaluate("window.__admin.agentCategoryOf({agent_name: 'my_flashcards_agent', description: 'Study lessons with flashcards'})") == "learning"

            page.locator('[data-action="nav:agents"]').first.click()
            chips = page.eval_on_selector_all(".ayu-filter-chip", "els => els.map(el => el.dataset.action)")
            assert "agent-category:connections" not in chips
            assert "agent-category:assistant" in chips

            page.locator('[data-action="nav:setup"]').first.click()
            page.evaluate("window.__admin.state.setup.mode = 'boot'; window.__admin.renderApp()")
            page.wait_for_selector('[data-panel-title="Also starts with AutoYou"]')
            assert page.locator('[data-bind="videoCall.remote_desktop.keep_awake"]').count() == 1
        finally:
            browser.close()
    assert not failures, failures


def test_rich_transcript_resizes_and_previews_keep_the_editor(monkeypatch):
    stub = _Stub(_bootstrap_json(monkeypatch))
    failures = []
    markdown = (
        "## Report\n\n- **Finished**\n- [Guide](https://example.test)\n\n"
        "> Review the results.\n\n~~~python\n" + "print('synthetic') " * 40 + "\n~~~\n"
        "A | B\n--- | ---\n1 | 2\n\n"
        "<svg onload=fail()> [bad](javascript:fail) ![external](https://example.test/pixel.png)"
    )
    with sync_api.sync_playwright() as playwright:
        browser = _launch(playwright)
        try:
            page = _open(browser, stub, failures, height=900)
            page.evaluate("""markdown => {
                const app = window.__admin;
                const request = {role: 'user', author: 'self', content: 'Write a **report**', requestId: 'synthetic-id', deliveryState: 'thinking'};
                app.state.screen = 'chat';
                Object.assign(app.state.chat, {loaded: true, loading: false, userId: 'synthetic-admin', sessionId: 'synthetic-chat',
                    selected: {user_id:'synthetic-admin',session_id:'synthetic-chat',title:'Synthetic chat'},
                    messages: [request, {role:'assistant', content:markdown, attachments:[
                        {kind:'file',filename:'report.md',available:true,url:'/api/chat/media/synthetic-report'},
                        {kind:'audio',filename:'voice.wav',available:true,url:'/api/chat/media/synthetic-audio'}]}],
                    turns: [{id:'synthetic-id', status:'thinking', userId:'synthetic-admin', sessionId:'synthetic-chat',
                             dispatched:true, message:request, preview:'First', revision:1}]});
                app.renderApp();
                app.syncChatTurnControls();
            }""", markdown)
            root = page.locator('[data-role="chat-messages"]')
            assert root.locator(".user strong").last.inner_text() == "report"
            assert root.locator(".ay-rich h2").first.inner_text() == "Report"
            assert root.locator(".ay-rich li").count() == 2
            assert root.locator(".ay-rich td").count() == 2
            assert root.locator('.ay-rich :is(svg,img,script), .ay-rich a[href^="javascript:"]').count() == 0
            assert root.locator('a[data-rich="image"]').count() == 1
            assert root.locator("audio[controls]").count() == 1
            page.evaluate("""() => {
                Object.defineProperty(navigator, 'clipboard', {value: {writeText: async text => { window.__copied = text; }}});
            }""")
            root.locator(".ay-code button").first.click()
            assert page.evaluate("window.__copied") == "print('synthetic') " * 40
            menu = root.locator(".assistant .ay-actions").first
            menu.locator("summary").click()
            menu.locator('[data-rich="copy"]').click()
            assert page.evaluate("window.__copied") == markdown
            menu.locator('[data-rich="select"]').click()
            assert "Review the results" in page.evaluate("getSelection().toString()")
            assert menu.locator("summary").evaluate("el => el === document.activeElement")
            menu.locator("summary").click()
            page.keyboard.press("Tab")
            page.keyboard.press("Escape")
            assert menu.locator("summary").evaluate("el => el === document.activeElement && !el.parentElement.open")
            root.locator(".ay-file summary").first.click()
            root.get_by_text("Attached report", exact=True).first.wait_for()
            editor = page.locator('[data-role="chat-input"]')
            editor.fill("Synthetic draft")
            page.evaluate("""() => {
                const app = window.__admin;
                window.__editor = document.activeElement;
                Object.assign(app.state.chat.turns[0], {preview:'**Second**',revision:2});
                app.syncChatTurnControls();
            }""")
            assert root.locator("[data-chat-preview] strong").inner_text() == "Second"
            assert page.evaluate("window.__editor === document.activeElement")
            page.evaluate("""() => {
                window.__report = document.querySelector('.ay-file[open]');
                window.__audio = document.querySelector('audio');
                window.__picker = document.querySelector('[data-role="chat-file-input"]');
                document.activeElement.setSelectionRange(3, 3);
            }""")
            _change_markup_and_poll(page, "Synthetic update")
            assert page.evaluate("""() => window.__report.open && window.__report.isConnected &&
                window.__audio.isConnected && window.__picker.isConnected &&
                window.__editor === document.activeElement && window.__editor.selectionStart === 3""")
            assert "Attached report" in root.inner_text()
            for width in (320, 390, 600, 820, 1280, 1920):
                page.set_viewport_size({"width": width, "height": 860})
                page.wait_for_function("""() => {
                    const send = document.querySelector('[data-action="chat-send"]').getBoundingClientRect();
                    return send.bottom <= innerHeight && send.right <= innerWidth && send.width > 0;
                }""", timeout=3000)
                assert root.evaluate("el => el.clientWidth > 0 && el.scrollWidth <= el.clientWidth + 1"), width
            page.evaluate("""async () => {
                const app = window.__admin;
                app.state.chat.turns = [];
                await app.loadChatSession("synthetic-admin", "another");
            }""")
            assert editor.input_value() == ""
            page.evaluate('window.__admin.loadChatSession("synthetic-admin", "synthetic-chat")')
            assert editor.input_value() == "Synthetic draft"
        finally:
            browser.close()
    assert not failures, failures


def test_each_screen_updates_in_place_and_keeps_the_keyboard_target(monkeypatch):
    stub = _Stub(_bootstrap_json(monkeypatch))
    failures = []
    with sync_api.sync_playwright() as playwright:
        browser = _launch(playwright)
        try:
            page = _open(browser, stub, failures)
            screens = page.evaluate("""() => {
                const app = window.__admin;
                const ids = [...document.querySelectorAll('.ayu-nav-btn[data-action^="nav:"]')]
                    .map(button => button.dataset.action.slice(4));
                let mounts = 0;
                window.AutoYouContent = {
                    mount(host) { mounts++; host.innerHTML = '<input value="Editing">'; },
                    unmount() {}, detach() {}
                };
                for (const id of ids) {
                    app.state.screen = id;
                    app.renderApp();
                    const main = document.querySelector('.ayu-main');
                    const target = main.querySelector('[data-content-host] input') ||
                        [...main.querySelectorAll('button, a[href], input, textarea, summary')]
                            .find(node => !node.disabled && node.getClientRects().length) ||
                        document.querySelector('.ayu-nav-btn.active');
                    target.focus({preventScroll:true});
                    if (document.activeElement !== target) throw Error('Cannot focus ' + id);
                    app.state.bootstrap.admin.server_name = 'Synthetic ' + id;
                    app.renderApp({passive:true});
                    if (!main.isConnected || document.activeElement !== target) throw Error('Lost focus on ' + id);
                    if (!document.querySelector('.ayu-contextbar').textContent.includes('Synthetic ' + id))
                        throw Error('Poll failed on ' + id);
                }
                if (mounts !== 1) throw Error('Content was remounted ' + mounts + ' times');
                return ids;
            }""")
            assert len(set(screens)) >= 16
        finally:
            browser.close()
    assert not failures, failures


def test_keyboard_navigation_dialog_history_and_compact_sidebar(monkeypatch):
    stub = _Stub(_bootstrap_json(monkeypatch))
    failures = []
    with sync_api.sync_playwright() as playwright:
        browser = _launch(playwright)
        try:
            page = _open(browser, stub, failures, height=560)
            page.set_viewport_size({"width": 960, "height": 560})
            agents = page.locator('.ayu-nav-btn[data-action="nav:agents"]')
            assert agents.is_visible()
            agents.focus()
            page.keyboard.press("Enter")
            page.wait_for_function("location.hash.startsWith('#agents')")
            assert page.evaluate("document.activeElement.matches('.ayu-main, .ayu-main h1')")
            _change_markup_and_poll(page, "Synthetic heading")
            assert page.evaluate("document.activeElement.matches('.ayu-main, .ayu-main h1')")
            offset = page.evaluate("""async () => {
                window.scrollTo(0, 800);
                const start = window.scrollY;
                await new Promise(requestAnimationFrame);
                return start;
            }""")
            assert offset > 500 and page.evaluate("scrollY") == offset
            page.locator('.ayu-nav-btn[data-action="nav:page"]').click()
            page.wait_for_function("location.hash.startsWith('#page') && scrollY === 0")
            initial = page.url
            page.locator(".ayu-section-nav .ayu-tab:not(.active)").first.click()
            page.wait_for_function("initial => location.href !== initial", arg=initial)
            last = page.url
            assert page.evaluate("document.activeElement.matches('.ayu-section-nav .ayu-tab.active')")
            page.go_back()
            assert page.url == initial
            page.go_back()
            page.wait_for_function("y => Math.abs(scrollY - y) <= 1", arg=offset)
            page.go_forward()
            page.go_forward()
            assert page.url == last
            assert page.evaluate("location.hash.endsWith('/' + document.querySelector('.ayu-section-nav').dataset.activeSection)")
            page.reload()
            page.wait_for_selector('.ayu-section-nav .ayu-tab.active')
            assert page.evaluate("location.hash.endsWith('/' + document.querySelector('.ayu-section-nav').dataset.activeSection)")
            page.evaluate("""() => {
                window.__opener = document.querySelector('.ayu-section-nav .ayu-tab.active');
                window.__opener.focus();
                window.__admin.setModal({title: 'Details', text: 'Synthetic', copyValue: 'Synthetic'});
            }""")
            assert page.evaluate("document.activeElement.dataset.action === 'close-modal'")
            page.keyboard.press("Shift+Tab")
            _change_markup_and_poll(page, "Synthetic overlay")
            assert page.evaluate("document.activeElement.dataset.action === 'modal-copy' && document.querySelector('.ayu-shell').inert")
            page.keyboard.press("Tab")
            assert page.evaluate("document.activeElement.dataset.action === 'close-modal'")
            page.keyboard.press("Escape")
            assert page.evaluate("document.activeElement === window.__opener")
            page.set_viewport_size({"width": 390, "height": 770})
            toggle = page.locator('[data-action="toggle-nav"]')
            toggle.click()
            assert page.evaluate("document.activeElement.matches('.ayu-nav-btn.active')")
            page.keyboard.press("Escape")
            assert page.evaluate("document.activeElement.dataset.action === 'toggle-nav'")
            assert not agents.is_visible()
        finally:
            browser.close()
    assert not failures, failures


def test_composition_live_selection_and_deferred_attachment_stay_in_their_thread(monkeypatch):
    stub = _Stub(_bootstrap_json(monkeypatch))
    failures = []
    with sync_api.sync_playwright() as playwright:
        browser = _launch(playwright)
        try:
            page = _open(browser, stub, failures)
            page.evaluate("""() => {
                const app = window.__admin;
                app.state.screen = 'chat';
                const request = {role:'user', content:'Draft', requestId:'synthetic-id', deliveryState:'thinking'};
                Object.assign(app.state.chat, {loaded:true, loading:false, userId:'synthetic-admin', sessionId:'synthetic-chat',
                    messages:[request], turns:[{id:'synthetic-id', userId:'synthetic-admin', sessionId:'synthetic-chat',
                         status:'thinking', message:request, dispatched:true, preview:'Select these words', revision:1}]});
                app.renderApp();
            }""")
            editor = page.locator('[data-role="chat-input"]')
            editor.fill("Synthetic draft")
            editor.evaluate("""el => {
                window.__editor = el;
                el.setSelectionRange(4, 4);
                el.dispatchEvent(new CompositionEvent('compositionstart', {bubbles:true}));
            }""")
            _change_markup_and_poll(page, "Synthetic IME")
            assert "Synthetic IME" not in page.inner_text(".ayu-contextbar")
            editor.evaluate("el => el.dispatchEvent(new CompositionEvent('compositionend', {bubbles:true}))")
            page.wait_for_function("document.querySelector('.ayu-contextbar').textContent.includes('Synthetic IME')")
            assert page.evaluate("document.activeElement === window.__editor && window.__editor.selectionStart === 4")
            page.evaluate("""() => {
                const app = window.__admin;
                const range = document.createRange();
                range.selectNodeContents(document.querySelector('[data-chat-preview] p'));
                getSelection().removeAllRanges();
                getSelection().addRange(range);
                Object.assign(app.state.chat.turns[0], {preview:'New words', revision:2});
                app.syncChatTurnControls();
            }""")
            assert page.evaluate("getSelection().toString()") == "Select these words"
            page.evaluate("getSelection().removeAllRanges()")
            page.wait_for_function("document.querySelector('[data-chat-preview]').textContent.includes('New words')")
            page.evaluate("""async () => {
                const app = window.__admin;
                const importing = app.chatReadSelectedFiles([new File(['Synthetic'], 'notes.md', {type:'text/markdown'})]);
                app.state.chat.turns = [];
                app.chatNewConversation();
                await importing;
            }""")
            assert editor.input_value() == ""
            assert page.evaluate("window.__admin.state.chat.attachments.length") == 0
            page.evaluate('window.__admin.loadChatSession("synthetic-admin", "synthetic-chat")')
            assert editor.input_value() == "Synthetic draft"
            assert page.evaluate("window.__admin.state.chat.attachments.length") == 1
        finally:
            browser.close()
    assert not failures, failures


def test_settings_and_pending_action_keep_edits_across_full_bootstrap(monkeypatch):
    stub = _Stub(_bootstrap_json(monkeypatch))
    failures = []
    with sync_api.sync_playwright() as playwright:
        browser = _launch(playwright)
        try:
            page = _open(browser, stub, failures)
            field = page.locator('[data-bind="overview.serverName"]').first
            field.fill("Synthetic unsaved name")
            page.evaluate("""async () => {
                const app = window.__admin;
                const button = document.querySelector('[data-action="save-overview"]');
                button.focus();
                window.__button = button;
                await app.withPendingAction(button.dataset.action, async () => {
                    if (document.activeElement !== button || button.getAttribute('aria-busy') !== 'true')
                        throw Error('The pending action lost keyboard focus');
                    app.applyBootstrap({...app.state.bootstrap});
                    app.renderApp({passive:true});
                });
            }""")
            assert page.evaluate("document.activeElement === window.__button && !window.__button.hasAttribute('aria-busy')")
            assert field.input_value() == "Synthetic unsaved name"
        finally:
            browser.close()
    assert not failures, failures


def test_voice_answers_replace_previews_and_pending_permission_cannot_reopen_chat(monkeypatch):
    stub = _Stub(_bootstrap_json(monkeypatch))
    failures = []
    with sync_api.sync_playwright() as playwright:
        browser = _launch(playwright)
        try:
            page = _open(browser, stub, failures)
            page.locator('.ayu-nav-btn[data-action="nav:chat"]').click()
            page.evaluate("""() => {
                const app = window.__admin;
                const call = app.state.chat.call;
                call.phase = 'active';
                const caption = detail => app.chatHandleCallFrame({
                    header:{message_type:'voice_call_control'}, payload:{event:'transcript_preview', detail}
                });
                caption('First words');
                const audio = document.querySelector('[data-role=chat-call-audio]');
                caption('Next <strong>words</strong>');
                if (!audio.isConnected || document.querySelector('.ayu-chat-call-copy p').textContent !== 'Next <strong>words</strong>') {
                    throw new Error('The caption changed the audio element or injected markup');
                }
                caption('');
                call.phase = 'idle';
                caption('late');
                if (call.caption || app.state.chat.messages.length) throw new Error('Speech preview leaked into chat');
                const deliver = (text, meta = {}) => app.chatHandleCallFrame({
                    header: {message_type:'chat', message_id:text, timestamp:1234},
                    payload: {message:text, metadata:{source:'voice_call', original_message_id:'synthetic-answer', ...meta}}
                });
                deliver('Synthetic question', {is_transcription:true});
                deliver('Progress', {is_progress:true});
                deliver('First', {is_streaming:true});
                window.__answer = document.querySelector('.ayu-chat-message.assistant');
                deliver('Updated', {is_streaming:true});
                deliver('**Completed**');
                deliver('Stale partial', {is_streaming:true});
            }""")
            assert page.locator(".ayu-chat-message").count() == 2
            assert page.evaluate("window.__answer.isConnected")
            assert page.locator(".assistant .ay-rich strong").inner_text() == "Completed"
            assert page.evaluate("""async () => {
                const app = window.__admin;
                let resolve, stopped = 0;
                Object.defineProperty(navigator, 'mediaDevices', {value:{
                    getUserMedia: () => new Promise(r => { resolve = r; })
                }});
                window.RTCPeerConnection = class { constructor() { throw Error('Opened stale peer'); } };
                const pending = app.startAdminCall();
                app.setScreen('overview');
                resolve({getTracks:() => [{stop:() => stopped++}]});
                await pending;
                return stopped === 1 && app.state.chat.call.phase === 'idle' && app.state.screen === 'overview';
            }""")
        finally:
            browser.close()
    assert not failures, failures


def test_new_conversation_drafts_remain_accessible_after_navigation_and_reload(monkeypatch):
    stub = _Stub(_bootstrap_json(monkeypatch))
    failures = []
    with sync_api.sync_playwright() as playwright:
        browser = _launch(playwright)
        try:
            page = _open(browser, stub, failures)
            page.locator('.ayu-nav-btn[data-action="nav:chat"]').click()
            page.locator('[data-action="chat-new"]').first.click()
            editor = page.locator('[data-role="chat-input"]')
            editor.fill("Unsent synthetic text")
            page.locator('[data-action="chat-new"]').first.click()
            assert editor.input_value() == ""
            page.locator('[data-action="chat-open-draft"]').wait_for()
            page.reload()
            page.locator('[data-action="chat-open-draft"]').click()
            assert editor.input_value() == "Unsent synthetic text"
            assert page.evaluate("document.activeElement === document.querySelector('[data-role=chat-input]')")
            assert page.url.endswith("#chat")
        finally:
            browser.close()
    assert not failures, failures


def test_long_answer_keeps_the_reading_position_until_the_reader_returns_to_the_end(monkeypatch):
    stub = _Stub(_bootstrap_json(monkeypatch))
    failures = []
    with sync_api.sync_playwright() as playwright:
        browser = _launch(playwright)
        try:
            page = _open(browser, stub, failures)
            page.evaluate(r"""() => {
                const app = window.__admin;
                const question = {role:'user', content:'Test task', requestId:'synthetic-task', deliveryState:'thinking'};
                const turn = {id:'synthetic-task', userId:'synthetic-admin', sessionId:'synthetic-chat',
                    status:'thinking', message:question, dispatched:true,
                    preview:'## Result\n\n' + 'Synthetic paragraph\n\n'.repeat(120), revision:1};
                app.state.screen = 'chat';
                Object.assign(app.state.chat, {loaded:true, loading:false, userId:turn.userId, sessionId:turn.sessionId,
                    messages:[question], turns:[turn]});
                app.renderApp();
                window.__scroll = document.querySelector('.ayu-chat-transcript');
                window.__article = document.querySelector('[data-chat-preview]');
                window.__scroll.scrollTop = 570;
            }""")
            page.wait_for_function("!window.__scroll._following")
            page.evaluate(r"""() => {
                const app = window.__admin;
                const turn = app.state.chat.turns[0];
                turn.preview += 'Another paragraph\n\n'.repeat(12);
                turn.revision++;
                app.syncChatTurnControls();
                app.chatUpdateTurn(turn, 'completed');
                app.state.chat.messages.push({role:'assistant', content:turn.preview + '**Finished**', id:turn.id});
                app.state.chat.turns = [];
                app.renderApp({passive:true});
            }""")
            assert page.evaluate("window.__article.isConnected && !window.__article.hasAttribute('data-chat-preview')")
            assert abs(page.evaluate("window.__scroll.scrollTop") - 570) <= 2
            page.evaluate("window.__scroll.scrollTop = window.__scroll.scrollHeight")
            page.wait_for_function("window.__scroll._following")
            page.evaluate("""() => {
                window.__admin.state.chat.messages.push({role:'assistant', content:'New answer', id:'synthetic-follow-up'});
                window.__admin.renderApp({passive:true});
            }""")
            assert page.evaluate("window.__scroll.scrollHeight - window.__scroll.scrollTop - window.__scroll.clientHeight < 2")
        finally:
            browser.close()
    assert not failures, failures


def test_compact_conversation_picker_and_landscape_send_controls(monkeypatch):
    stub = _Stub(_bootstrap_json(monkeypatch))
    failures = []
    with sync_api.sync_playwright() as playwright:
        browser = _launch(playwright)
        try:
            page = _open(browser, stub, failures)
            page.locator('.ayu-nav-btn[data-action="nav:chat"]').click()
            page.wait_for_function("window.__admin.state.chat.loaded")
            page.evaluate("""() => {
                const app = window.__admin;
                app.state.chat.sessions = Array.from({length: 20}, (_, index) => ({
                    user_id:'synthetic-admin', session_id:'synthetic-' + index, title:'Thread ' + index,
                }));
                app.renderApp();
            }""")
            editor = page.locator('[data-role="chat-input"]')
            editor.fill("Draft in progress")
            toggle = page.locator('[data-action="chat-history-toggle"]')
            for width, height in [(320, 600), (390, 844), (568, 320), (940, 700)]:
                page.set_viewport_size({"width": width, "height": height})
                page.wait_for_function("""() => {
                    const send = document.querySelector('[data-action="chat-send"]');
                    const box = send.getBoundingClientRect();
                    return box.height > 0 && box.bottom <= innerHeight && box.right <= innerWidth &&
                        document.elementFromPoint(box.x + 5, box.y + box.height / 2)?.closest('button') === send;
                }""", timeout=4000)
                toggle.click()
                assert page.evaluate("document.activeElement.dataset.role === 'chat-search'")
                assert page.locator(".ayu-chat-history-list").evaluate("el => el.clientHeight") > (80 if height < 500 else 180)
                assert not editor.is_visible()
                _change_markup_and_poll(page, f"Synthetic {width}")
                assert page.evaluate("document.activeElement.dataset.role === 'chat-search'")
                page.keyboard.press("Escape")
                assert toggle.evaluate("el => el === document.activeElement && el.getAttribute('aria-expanded') === 'false'")
                assert editor.is_visible() and editor.input_value() == "Draft in progress"
        finally:
            browser.close()
    assert not failures, failures
