# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License. See LICENSE.

"""The shared design kit every agent website loads through the page service."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

import autoyou_page_service
from shared import agent_web_kit


def test_only_the_kit_files_are_served_and_versioned_names_cache_forever():
    css = agent_web_kit.asset_name("css")
    js = agent_web_kit.asset_name("js")
    body, headers = agent_web_kit.asset("__autoyou/" + css)
    assert b"--ay-accent" in body
    assert headers["Content-Type"].startswith("text/css")
    assert "immutable" in headers["Cache-Control"]
    body, headers = agent_web_kit.asset("__autoyou/" + js)
    assert b"AutoYouKit" in body
    assert headers["Content-Type"].startswith("text/javascript")
    # The unversioned name is for tools: always revalidated.
    assert agent_web_kit.asset("__autoyou/kit.js")[1]["Cache-Control"] == "no-cache"
    for name in ("__autoyou/../server.py", "__autoyou/kit-000000000000.js", "__autoyou/__init__.py", "__autoyou/", "kit.js"):
        assert agent_web_kit.asset(name) is None, name


def test_gzip_variant_is_the_same_file():
    body, headers = agent_web_kit.asset("__autoyou/" + agent_web_kit.asset_name("js"), "br, gzip")
    assert headers["Content-Encoding"] == "gzip"
    assert gzip.decompress(body) == agent_web_kit.asset("__autoyou/kit.js")[0]


def test_every_agent_page_gets_the_kit_once_after_the_proxy_shim():
    html = b"<!doctype html><html><head><title>Notes</title></head><body></body></html>"
    out = autoyou_page_service.AutoYouPageService._inject_agent_proxy_shim(html, "notes_agent").decode()
    css = agent_web_kit.asset_path("/agent/notes_agent", "css")
    js = agent_web_kit.asset_path("/agent/notes_agent", "js")
    assert out.count(f'href="{css}"') == 1
    assert out.count(f'src="{js}"') == 1
    # The fetch shim comes first, so the kit's requests go through the agent prefix too.
    assert out.index("window.fetch=function") < out.index(js)
    again = autoyou_page_service.AutoYouPageService._inject_agent_proxy_shim(out.encode(), "notes_agent").decode()
    assert again.count(f'src="{js}"') == 1


def test_opted_out_and_sandboxed_pages_get_no_kit():
    opted_out = b'<html><head><meta name="autoyou-kit" content="off"></head><body></body></html>'
    out = autoyou_page_service.AutoYouPageService._inject_agent_proxy_shim(opted_out, "games_agent")
    assert b"data-autoyou-kit" not in out
    page = b"<html><head></head><body>user file</body></html>"
    out = autoyou_page_service.AutoYouPageService._inject_agent_proxy_shim(page, "notes_agent", content_security_policy="sandbox; default-src 'none'")
    assert b"data-autoyou-kit" not in out


def test_webrtc_shim_adds_the_kit_too():
    import server

    out = server.WebRTCManager._inject_agent_proxy_shim(b"<html><head></head><body></body></html>", "/agent/page_agent").decode()
    assert agent_web_kit.asset_path("/agent/page_agent", "js") in out


def test_page_service_serves_the_kit_for_any_agent_path_with_revalidation(monkeypatch):
    monkeypatch.setattr(autoyou_page_service, "load_frontend_registry", lambda: {"frontends": []}, raising=False)
    service = autoyou_page_service.AutoYouPageService.__new__(autoyou_page_service.AutoYouPageService)
    path = "/agent/notes_agent/__autoyou/" + agent_web_kit.asset_name("css")

    app = FastAPI()

    @app.get("/agent/{agent_name}/{proxy_path:path}")
    async def proxy(request: Request, agent_name: str, proxy_path: str):
        return await service._proxy_agent_frontend_request(request, agent_name=agent_name, proxy_path=proxy_path)

    client = TestClient(app)
    first = client.get(path)
    assert first.status_code == 200
    assert b"--ay-accent" in first.content
    assert "immutable" in first.headers["cache-control"]
    cached = client.get(path, headers={"If-None-Match": first.headers["etag"]})
    assert cached.status_code == 304
    missing = client.get("/agent/notes_agent/__autoyou/secrets.txt")
    assert missing.status_code == 404


PAGE = """<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">{kit}</head>
<body><button id="go" type="button">Start backup</button><button id="poll" type="button">Check job</button>
<script>
document.querySelector('#go').addEventListener('click', () => fetch('/api/backup', {{method: 'POST'}}));
document.querySelector('#poll').addEventListener('click', () => fetch('/api/jobs/7'));
</script></body></html>"""


@pytest.mark.parametrize("width", [390, 1280])
def test_kit_shows_live_task_cards_offline_banner_and_job_progress(width):
    sync_api = pytest.importorskip("playwright.sync_api")
    css = "/__autoyou/" + agent_web_kit.asset_name("css")
    js = "/__autoyou/" + agent_web_kit.asset_name("js")
    kit = f'<link rel="stylesheet" href="{css}" data-autoyou-kit><script src="{js}" data-css="{css}" defer data-autoyou-kit></script>'
    errors: list[str] = []
    job_polls = {"count": 0}

    def serve(route):
        path = urlsplit(route.request.url).path
        if path == "/":
            return route.fulfill(content_type="text/html", body=PAGE.format(kit=kit))
        if path.startswith("/__autoyou/"):
            body, headers = agent_web_kit.asset(path.lstrip("/"))
            return route.fulfill(content_type=headers["Content-Type"], body=body)
        if path == "/api/backup":
            import time

            time.sleep(1.1)
            return route.fulfill(content_type="application/json", body='{"ok": true}')
        if path == "/api/jobs/7":
            job_polls["count"] += 1
            status = "running" if job_polls["count"] == 1 else "completed"
            payload = {"job_id": "7", "status": status, "progress": 40, "label": "backup", "message": "Copying photos"}
            return route.fulfill(content_type="application/json", body=json.dumps(payload))
        return route.fulfill(status=404, body="")

    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as exc:  # pragma: no cover - browsers not installed
            pytest.skip(f"Chromium unavailable: {exc}")
        context = browser.new_context(viewport={"width": width, "height": 800}, has_touch=width < 600)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("http://kit.test/**", serve)
        page.goto("http://kit.test/")
        page.wait_for_function("window.AutoYouKit && document.documentElement.dataset.aySize")
        size = page.evaluate("document.documentElement.dataset.aySize")
        assert size == ("compact" if width < 600 else "expanded")
        assert page.evaluate("document.documentElement.dataset.ayHost") == "browser"

        # A slow action the person started gets a card named after the button, then a clear finish.
        page.click("#go")
        card = page.locator("autoyou-kit .ayk-task").first
        card.wait_for(timeout=3000)
        assert card.locator(".ayk-label").text_content() == "Start backup"
        page.wait_for_function(
            "document.querySelector('autoyou-kit').shadowRoot.querySelector('.ayk-task[data-state=\"done\"]')",
            timeout=4000,
        )
        page.wait_for_function("!document.querySelector('autoyou-kit').shadowRoot.querySelector('.ayk-task')", timeout=4000)

        # Job status a page polls becomes a progress card that finishes with the job.
        page.click("#poll")
        job = page.locator("autoyou-kit .ayk-task").first
        job.wait_for(timeout=3000)
        assert job.locator(".ayk-label").text_content() == "Backup"
        assert job.locator(".ayk-meta").text_content() == "40%"
        page.click("#poll")
        page.wait_for_function(
            "document.querySelector('autoyou-kit').shadowRoot.querySelector('.ayk-task[data-state=\"done\"]')",
            timeout=4000,
        )

        # Losing the connection says so, and coming back says that too.
        context.set_offline(True)
        page.wait_for_function("document.documentElement.dataset.ayNet === 'offline'", timeout=3000)
        banner = page.locator("autoyou-kit .ayk-banner")
        assert "offline" in banner.text_content().lower()
        context.set_offline(False)
        page.wait_for_function("document.documentElement.dataset.ayNet === 'ok'", timeout=3000)
        assert banner.text_content() == "Back online"

        # Nothing the kit draws widens the page on a phone.
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        browser.close()
    assert errors == []


def test_kit_palettes_meet_wcag_aa_for_text():
    import re

    css = (Path(agent_web_kit.__file__).parent / "kit.css").read_text(encoding="utf-8")
    palette = dict(re.findall(r"--(ay-[ld]-[a-z0-9-]+):\s*(#[0-9a-fA-F]{6})", css))

    def luminance(hex_color: str) -> float:
        channels = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    def ratio(a: str, b: str) -> float:
        hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
        return (hi + 0.05) / (lo + 0.05)

    failing = []
    for mode in "ld":
        tone = lambda name: palette[f"ay-{mode}-{name}"]
        pairs = [(fg, bg) for fg in ("text", "text-2", "muted", "accent", "success", "warning", "danger")
                 for bg in ("bg", "surface", "surface-2", "surface-3")]
        pairs += [("on-accent", "accent"), ("on-accent", "accent-strong"),
                  ("on-accent-soft", "accent-soft"), ("on-danger", "danger")]
        failing += [(mode, fg, bg, round(ratio(tone(fg), tone(bg)), 2))
                    for fg, bg in pairs if ratio(tone(fg), tone(bg)) < 4.5]
    assert not failing
