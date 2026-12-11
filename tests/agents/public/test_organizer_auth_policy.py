"""My Content uses the shared OTP gate, including through mobile browser proxies."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import urlsplit

import pyotp
import pytest
from fastapi.testclient import TestClient

from autoyou_agents.shared_tools import scheduler_mission_control as security
from autoyou_agents.organizer_agent.website.backend import app as organizer
from shared import agent_web_kit


REMOTE = {"X-AutoYou-Remote-Browser": "webrtc", "X-AutoYou-Remote-Access-Role": "editor"}


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOYOU_TEST_ROOT", str(tmp_path))
    secret = pyotp.random_base32()
    authenticator = pyotp.TOTP(secret)
    server = SimpleNamespace(
        STATE=SimpleNamespace(config={"agent_websites": {}, "agent_ui_security": {}}),
        _default_config=lambda: {},
        _describe_totp_capabilities=lambda cfg: {"totp_configured": True},
        _get_pairing_totp_secret=lambda cfg: secret,
        _verify_totp_secret=lambda key, code: key == secret and authenticator.verify(code, for_time=1800000000),
        agent_has_assigned_2fa_profile=lambda name: False,
        _is_logged_in=lambda request: False,
        _persist_state_config=lambda cfg: pytest.fail("An auth read or login must not rewrite config"),
        valid_code=authenticator.at(1800000000),
    )
    monkeypatch.setattr(security, "_runtime_server", lambda: server)
    monkeypatch.setattr(security, "_AGENT_UI_SESSIONS", {})
    monkeypatch.setattr(security, "_AGENT_UI_SESSIONS_FILE", str(tmp_path / "agent-sessions.json"))
    return server


@pytest.mark.parametrize("websites,override", [
    ({}, {}),
    ({"require_otp": True}, {}),
    ({}, {"auth_mode": "open"}),
    ({"disable_otp": True}, {"auth_mode": "open"}),
])
def test_private_policy_agrees_for_shell_status_and_api_and_uses_existing_otp(runtime, websites, override):
    runtime.STATE.config["agent_websites"] = websites
    runtime.STATE.config["agent_ui_security"]["organizer_agent"] = override
    with TestClient(organizer.app, headers=REMOTE) as client:
        settings = security._get_agent_security_settings("organizer_agent")
        assert settings["auth_required"] is True
        assert settings["auth_mode"] == "totp"
        before = client.get("/api/auth/status").json()["auth"]
        assert before["required"] and not before["authenticated"]
        assert before["totp_configured"] is True
        assert client.get("/api/content/summary").status_code == 401
        assert "Unlock My Content" in client.get("/").text
        assert client.post("/api/auth/login", json={"totp_code": "invalid"}).status_code == 401
        login = client.post("/api/auth/login", json={"totp_code": runtime.valid_code})
        assert login.status_code == 200
        assert "HttpOnly" in login.headers["set-cookie"]
        assert client.get("/api/content/summary").status_code == 200
        assert client.get("/api/auth/status").json()["auth"]["via"] == "mission_session"
        client.cookies.clear()
        assert client.get("/api/content/summary", headers={"Authorization": "Bearer " + login.json()["token"]}).status_code == 200
        assert client.get("/api/content/summary").status_code == 401


@pytest.mark.parametrize("sharing", [False, True])
def test_existing_shared_otp_session_is_used_only_when_enabled(runtime, sharing):
    runtime.STATE.config["agent_websites"]["shared_session_enabled"] = sharing
    session = security._create_shared_agent_session(1)
    with TestClient(organizer.app, headers=REMOTE) as client:
        client.cookies.set(security.SHARED_SESSION_COOKIE_NAME, session)
        auth = client.get("/api/auth/status").json()["auth"]
        assert auth["authenticated"] is sharing
        assert auth["via"] == ("shared_session" if sharing else "none")
        assert client.get("/api/content/summary").status_code == (200 if sharing else 401)


def test_an_assigned_profile_remains_independent_of_the_shared_authenticator(runtime, monkeypatch):
    runtime.STATE.config["agent_websites"]["shared_session_enabled"] = True
    runtime.STATE.config["agent_ui_security"]["organizer_agent"] = {"auth_mode": "open"}
    monkeypatch.setattr(runtime, "agent_has_assigned_2fa_profile", lambda name: name == "organizer_agent")
    profile_code = "654321" if runtime.valid_code != "654321" else "123456"
    monkeypatch.setattr(runtime, "verify_agent_assigned_2fa", lambda name, code: code == profile_code, raising=False)
    with TestClient(organizer.app, headers=REMOTE) as client:
        client.cookies.set(security.SHARED_SESSION_COOKIE_NAME, security._create_shared_agent_session(1))
        assert client.get("/api/auth/status").json()["auth"]["per_agent_profile"] is True
        assert client.get("/api/content/summary").status_code == 401
        assert client.post("/api/auth/login", json={"totp_code": runtime.valid_code}).status_code == 401
        assert client.post("/api/auth/login", json={"totp_code": profile_code}).status_code == 200
        assert client.get("/api/content/summary").status_code == 200


@pytest.mark.parametrize("headers", [REMOTE, {"X-AutoYou-Local-Loopback": "1"}])
def test_missing_authenticator_explains_setup_and_does_not_offer_open_private_access(runtime, monkeypatch, headers):
    monkeypatch.setattr(runtime, "_describe_totp_capabilities", lambda cfg: {"totp_configured": False})
    with TestClient(organizer.app, headers=headers) as client:
        shell = client.get("/").text
        assert "My Content needs 2FA setup" in shell
        assert "allow open access for this site" not in shell
        assert client.get("/api/content/summary").status_code == 401
        assert client.post("/api/auth/login", json={"totp_code": runtime.valid_code}).status_code == 400


def test_private_site_cannot_be_saved_as_open(runtime):
    with pytest.raises(ValueError, match="requires authenticated access"):
        security._save_agent_security_settings("organizer_agent", auth_mode="open", session_ttl_days=30)


def test_private_app_stays_gated_when_packaged_manifest_is_unavailable(runtime, monkeypatch):
    monkeypatch.setattr(security, "_resolve_manifest_auth_settings", lambda name: {})
    with TestClient(organizer.app, headers=REMOTE) as client:
        assert client.get("/api/auth/status").json()["auth"]["required"] is True
        assert client.get("/api/content/summary").status_code == 401
        assert client.post("/api/auth/login", json={"totp_code": runtime.valid_code}).status_code == 200
        assert client.get("/api/content/summary").status_code == 200


def test_admin_cookie_and_unrelated_agent_cookie_do_not_unlock_private_content(runtime):
    with TestClient(organizer.app, headers=REMOTE) as client:
        client.cookies.set("admin_session", "synthetic-admin-session")
        client.cookies.set(security._agent_cookie_name("notes_agent"), security._create_agent_session("notes_agent", 1))
        assert client.get("/api/content/summary").status_code == 401


def test_private_session_can_join_sharing_while_optional_websites_are_open(runtime):
    runtime.STATE.config["agent_websites"]["disable_otp"] = True
    with TestClient(organizer.app, headers=REMOTE) as client:
        client.cookies.set(security._agent_cookie_name("notes_agent"), security._create_agent_session("notes_agent", 1))
        assert client.post("/api/auth/login", json={"totp_code": runtime.valid_code}).status_code == 200
        assert security.SHARED_SESSION_COOKIE_NAME not in client.cookies
        runtime.STATE.config["agent_websites"]["shared_session_enabled"] = True
        assert client.get("/api/auth/status").status_code == 200
        assert security.SHARED_SESSION_COOKIE_NAME in client.cookies
        client.cookies.delete(security._agent_cookie_name("organizer_agent"))
        assert client.get("/api/auth/status").json()["auth"]["via"] == "shared_session"
        assert client.get("/api/content/summary").status_code == 200


def test_expired_private_session_returns_the_same_sign_in_requirement(runtime):
    token = security._create_agent_session("organizer_agent", 1)
    security._AGENT_UI_SESSIONS["organizer_agent"][token] = 0
    with TestClient(organizer.app, headers=REMOTE) as client:
        client.cookies.set(security._agent_cookie_name("organizer_agent"), token)
        assert client.get("/api/content/summary").status_code == 401
        assert client.get("/api/auth/status").json()["auth"]["authenticated"] is False
        assert "Unlock My Content" in client.get("/").text


def test_https_login_sets_a_secure_cookie_that_authenticates_the_content_api(runtime):
    with TestClient(organizer.app, base_url="https://example.test", headers=REMOTE) as client:
        login = client.post("/api/auth/login", json={"totp_code": runtime.valid_code})
        assert login.status_code == 200
        assert "Secure" in login.headers["set-cookie"]
        assert client.get("/api/content/summary").status_code == 200


@pytest.mark.parametrize("engine", ["chromium", "webkit"])
@pytest.mark.parametrize("existing_shared_session", [False, True])
def test_mobile_proxy_uses_the_otp_gate_then_loads_content(runtime, engine, existing_shared_session):
    browser_api = pytest.importorskip("playwright.sync_api")
    from autoyou_page_service import AutoYouPageService
    from core_server.webrtc_engine import WebRTCManager

    prefix = "/agent/organizer_agent"
    runtime.STATE.config["agent_websites"]["shared_session_enabled"] = existing_shared_session
    errors, summaries, logins = [], [], []

    class Proxy(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send_content(self, status, headers, body):
            self.send_response(status)
            for name, value in headers:
                if name not in {"content-length", "content-encoding", "transfer-encoding", "connection"}:
                    self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                pass  # The auth reload cancels any older, still-running fetch.

        def serve(self):
            parsed = urlsplit(self.path)
            if not parsed.path.startswith(prefix + "/"):
                self.send_error(404)
                return
            proxy_path = parsed.path.removeprefix(prefix + "/")
            if agent_web_kit.is_asset_request(proxy_path):
                asset = agent_web_kit.asset(proxy_path)
                if asset is None:
                    self.send_error(404)
                else:
                    body, headers = asset
                    self.send_content(200, headers.items(), body)
                return
            path = parsed.path.removeprefix(prefix) + ("?" + parsed.query if parsed.query else "")
            content = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            # A real loopback HTTP hop lets WebKit attach its cookies normally.
            # A separate upstream client for each request prevents its cookie
            # jar from masking a browser or proxy that failed to send them.
            with TestClient(organizer.app, base_url=origin, headers=REMOTE) as client:
                response = client.request(self.command, path, headers={**dict(self.headers), **REMOTE}, content=content)
            body = response.content
            if parsed.path == prefix + "/":
                body = AutoYouPageService._inject_agent_proxy_shim(body, "organizer_agent")
                body = WebRTCManager._inject_agent_proxy_shim(body, prefix)
            if parsed.path == prefix + "/api/content/summary":
                summaries.append(response.status_code)
            if parsed.path == prefix + "/api/auth/login":
                logins.append(response.status_code)
            self.send_content(response.status_code, response.headers.multi_items(), body)

        do_GET = serve
        do_POST = serve

    with ThreadingHTTPServer(("127.0.0.1", 0), Proxy) as proxy:
        origin = "http://127.0.0.1:" + str(proxy.server_port)
        thread = threading.Thread(target=lambda: proxy.serve_forever(poll_interval=0.05), daemon=True)
        thread.start()
        try:
            _check_mobile_browser(browser_api, engine, origin, prefix, runtime, existing_shared_session,
                                  errors, summaries, logins)
        finally:
            proxy.shutdown()
            thread.join(timeout=5)


def _check_mobile_browser(browser_api, engine, origin, prefix, runtime, existing_shared_session, errors, summaries, logins):
    with browser_api.sync_playwright() as automation:
        browser = getattr(automation, engine).launch()
        context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
        context.route("https://**/*", lambda route: route.abort())
        if existing_shared_session:
            context.add_cookies([{"name": security.SHARED_SESSION_COOKIE_NAME,
                                 "value": security._create_shared_agent_session(1),
                                 "url": origin, "httpOnly": True}])
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        with page.expect_response(lambda response: response.url == origin + prefix + "/api/content/summary"
                                  and response.status == 200, timeout=15000) as ready:
            page.goto(origin + prefix + "/")
            if not existing_shared_session:
                page.get_by_role("dialog", name="Unlock My Content").wait_for()
                code = page.get_by_label("Authenticator code")
                code.fill("999999" if runtime.valid_code != "999999" else "888888")
                page.locator("#autoyou-auth-submit").click()
                page.get_by_text("Invalid OTP code.", exact=True).wait_for()
                code.fill(runtime.valid_code)
                page.locator("#autoyou-auth-submit").click()
        ready.value.finished()
        page.locator("#autoyou-auth-gate").wait_for(state="hidden")
        page.get_by_role("heading", name="My Content", exact=True).wait_for()
        page.locator("#content-host .ayc-root").wait_for()
        page.wait_for_function("window.AutoYouKit")
        assert summaries and summaries[-1] == 200
        assert logins == ([] if existing_shared_session else [401, 200])
        assert not page.get_by_text("My Content could not be loaded", exact=True).is_visible()
        assert errors == []
        context.close()
        browser.close()
