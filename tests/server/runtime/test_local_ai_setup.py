# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""A first-time user without Ollama or a model gets local AI after one consent.

Ollama is a loopback stand-in that starts only when the setup "launches" it;
the download, install and pull are the setup's real code paths against
stand-ins. Nothing here downloads a model, installs software or touches the
user's Ollama or configuration.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routers.local_ai import register_routes
from shared import local_ai_setup as local_ai
from shared import ollama_installer
from shared import ollama_model_resolver as resolver
from shared.local_ai_setup import LocalAISetup, SetupSettings
from tests.support.fake_ollama import FakeOllama

STARTER = "synthetic-starter:4b"
CONFIGURED = "synthetic-configured:3b"


@pytest.fixture(autouse=True)
def _clean_resolver():
    resolver.reset_for_tests()
    yield
    resolver.reset_for_tests()


def _settings(fake: FakeOllama, **overrides) -> SetupSettings:
    values = dict(api_base=fake.api_base, configured_model=CONFIGURED, starter_model=STARTER)
    values.update(overrides)
    return SetupSettings(**values)


class Machine:
    """This computer, as the setup sees it: where Ollama is and whether it runs."""

    def __init__(self, tmp_path: Path, fake: FakeOllama, *, installed: bool) -> None:
        self.fake = fake
        self.plan = ollama_installer.InstallPlan(
            platform="darwin",
            url="https://download.invalid/Ollama-darwin.zip",
            filename="Ollama-darwin.zip",
            install_root=tmp_path / "Applications",
            executable=tmp_path / "Applications" / "Ollama.app" / "Contents" / "Resources" / "ollama",
        )
        if installed:
            self._place_executable()
        self.events: list = []
        self.download_failures = 0
        self.progress: list = []

    def _place_executable(self) -> None:
        self.plan.executable.parent.mkdir(parents=True, exist_ok=True)
        self.plan.executable.write_text("synthetic ollama")

    def find(self):
        return str(self.plan.executable) if self.plan.executable.is_file() else None

    def download(self, url, destination, *, progress, cancelled):
        self.events.append(("download", url))
        if self.download_failures:
            self.download_failures -= 1
            raise ollama_installer.InstallError("Ollama could not be downloaded. Check the internet connection and try again.")
        for done in (250, 500, 1000):
            progress(done, 1000)
        Path(destination).write_bytes(b"synthetic archive")
        return 1000

    def install(self, plan, archive):
        self.events.append(("install", Path(archive).name))
        self._place_executable()
        return plan.executable

    def launch(self, executable):
        self.events.append(("launch", executable))
        self.fake.start()

    def setup(self, tmp_path: Path) -> LocalAISetup:
        return LocalAISetup(
            plan=lambda: self.plan,
            find_ollama=self.find,
            download=self.download,
            install=self.install,
            launch=self.launch,
            sleep=lambda _seconds: None,
            start_timeout=5.0,
            work_dir=tmp_path / "downloads",
        )


@pytest.fixture
def fake():
    instance = FakeOllama(pullable={STARTER: 4_000, CONFIGURED: 2_000})
    yield instance
    instance.stop()


def test_a_missing_configured_model_needs_nothing_when_another_is_installed(fake, tmp_path):
    fake.models.append({"name": "synthetic-other:7b", "model": "synthetic-other:7b"})
    fake.start()
    status = Machine(tmp_path, fake, installed=True).setup(tmp_path).status(_settings(fake))

    assert status["state"] == local_ai.STATE_READY
    assert status["prompt"] is False and status["needs_consent"] is False
    assert status["model"]["effective"] == "synthetic-other:7b"
    assert status["model"]["substituted"] is True


def test_no_models_asks_once_then_downloads_with_progress(fake, tmp_path):
    fake.start()
    machine = Machine(tmp_path, fake, installed=True)
    setup = machine.setup(tmp_path)

    status = setup.status(_settings(fake))
    assert status["state"] == local_ai.STATE_NEEDS_MODEL
    assert status["prompt"] is True and status["download"]["model"] == CONFIGURED
    assert setup.status(_settings(fake, dismissed=True))["prompt"] is False

    ready = []
    setup.start(_settings(fake), on_ready=ready.append)
    job = setup.wait(10)

    assert job["status"] == "completed", job
    assert [step["id"] for step in job["steps"]] == ["model", "finish"]
    assert all(step["state"] == "done" for step in job["steps"])
    assert job["progress_percent"] == 100.0
    assert [resolution.effective for resolution in ready] == [CONFIGURED]
    assert resolver.effective_ollama_model(CONFIGURED) == CONFIGURED
    assert setup.status(_settings(fake))["state"] == local_ai.STATE_READY


def test_progress_rises_through_the_download(fake, tmp_path):
    fake.start()
    fake.pull_chunks = 8
    machine = Machine(tmp_path, fake, installed=True)
    setup = machine.setup(tmp_path)
    seen = []
    real_advance = setup._advance

    def recording_advance(fraction, **kwargs):
        real_advance(fraction, **kwargs)
        seen.append(setup.job()["progress"])

    setup._advance = recording_advance
    setup.start(_settings(fake))
    assert setup.wait(10)["status"] == "completed"

    assert len(seen) >= 8 and seen == sorted(seen) and 0 <= seen[0] < seen[-1] <= 1
    assert len(set(seen)) >= 8  # each layer chunk moves the bar


def test_without_ollama_one_consent_installs_starts_and_downloads(fake, tmp_path):
    machine = Machine(tmp_path, fake, installed=False)
    setup = machine.setup(tmp_path)

    status = setup.status(_settings(fake))
    assert status["state"] == local_ai.STATE_NEEDS_OLLAMA
    assert status["prompt"] is True and status["download"]["includes_ollama"] is True

    setup.start(_settings(fake))
    job = setup.wait(10)

    assert job["status"] == "completed", job
    assert [step["id"] for step in job["steps"]] == ["install", "start", "model", "finish"]
    assert [event[0] for event in machine.events] == ["download", "install", "launch"]
    assert fake.names() == [CONFIGURED]
    # The download folder is cleaned up, and it was inside the test's folder.
    assert list((tmp_path / "downloads").iterdir()) == []


def test_an_installed_but_stopped_ollama_starts_without_a_download(fake, tmp_path):
    fake.models.append({"name": STARTER, "model": STARTER})
    machine = Machine(tmp_path, fake, installed=True)
    setup = machine.setup(tmp_path)

    status = setup.status(_settings(fake))
    assert status["state"] == local_ai.STATE_STOPPED and status["needs_consent"] is False

    setup.start(_settings(fake))
    assert setup.wait(10)["status"] == "completed"
    assert [event[0] for event in machine.events] == ["launch"]


def test_a_failed_download_is_reported_and_a_retry_finishes(fake, tmp_path):
    machine = Machine(tmp_path, fake, installed=False)
    machine.download_failures = 1
    setup = machine.setup(tmp_path)

    setup.start(_settings(fake))
    failed = setup.wait(10)
    assert failed["status"] == "failed"
    assert "internet connection" in failed["error"]
    assert [step["state"] for step in failed["steps"]][:1] == ["failed"]
    # A failed job is shown with its retry, not as a fresh offer.
    assert setup.status(_settings(fake))["prompt"] is False

    setup.start(_settings(fake))
    assert setup.wait(10)["status"] == "completed"


def test_an_unknown_configured_model_falls_back_to_the_starter(fake, tmp_path):
    fake.start()
    fake.pullable.pop(CONFIGURED)
    setup = Machine(tmp_path, fake, installed=True).setup(tmp_path)

    setup.start(_settings(fake))
    job = setup.wait(10)

    assert job["status"] == "completed", job
    assert job["model"] == STARTER and fake.names() == [STARTER]


def test_a_cancelled_setup_can_start_again(fake, tmp_path):
    fake.start()
    machine = Machine(tmp_path, fake, installed=True)
    setup = machine.setup(tmp_path)
    real_pull = setup._pull
    cancelled_once = []

    def pull(api_base, model, *, progress, cancelled):
        if not cancelled_once:
            cancelled_once.append(True)
            setup.cancel()
            if cancelled():
                raise ollama_installer.InstallCancelled("Setup was cancelled.")
        return real_pull(api_base, model, progress=progress, cancelled=cancelled)

    setup._pull = pull
    setup.start(_settings(fake))
    job = setup.wait(10)
    assert job["status"] == "cancelled" and "downloads resume" in job["message"]
    assert fake.names() == []

    setup.start(_settings(fake))
    assert setup.wait(10)["status"] == "completed" and fake.names() == [CONFIGURED]


def test_a_sandboxed_app_points_to_ollamas_download_page(fake, tmp_path):
    machine = Machine(tmp_path, fake, installed=False)
    machine.plan = ollama_installer.InstallPlan(**{**machine.plan.__dict__, "manual": True})
    setup = machine.setup(tmp_path)

    status = setup.status(_settings(fake))
    assert status["download"]["manual_ollama"] is True

    setup.start(_settings(fake))
    job = setup.wait(10)
    assert job["status"] == "failed" and ollama_installer.OLLAMA_DOWNLOAD_PAGE in job["error"]
    assert machine.events == []


# ── routes ───────────────────────────────────────────────────────────────────

def _app(fake: FakeOllama, tmp_path: Path, *, installed: bool = True):
    machine = Machine(tmp_path, fake, installed=installed)
    restarts = []
    config = {
        "ollama": {"api_base": fake.api_base, "model": CONFIGURED},
        "ai_provider": {"provider": "ollama"},
        "ai_agent": {"enabled": True},
    }
    saved = []

    def on_models_changed(api_base, *, restart_agent=False, wait=False, loop=None):
        restarts.append((api_base, restart_agent, wait))
        return {}

    fake_server = SimpleNamespace(
        STATE=SimpleNamespace(config=config, local_ai_prompt_dismissed=False),
        os=__import__("os"),
        asyncio=__import__("asyncio"),
        DEFAULT_WIZARD_MODEL=STARTER,
        LOGGER=__import__("logging").getLogger("synthetic"),
        local_ai_setup=machine.setup(tmp_path),
        model_library_service=SimpleNamespace(forget_local_models=lambda *args, **kwargs: None),
        _default_config=lambda: config,
        _require_login=lambda request: None,
        _is_local_ollama_api_base=lambda base: "127.0.0.1" in base,
        _effective_ollama_api_base=lambda cfg: str(cfg["ollama"].get("api_base") or "http://localhost:11434"),
        _config_write_block_reason=lambda: None,
        _loaded_config_for_update=lambda: config,
        _persist_state_config=lambda cfg: saved.append(cfg),
        _on_local_models_changed=on_models_changed,
    )
    app = FastAPI()
    register_routes(app, FastAPI(), fake_server)
    return TestClient(app), fake_server, restarts, saved


def test_setup_routes_need_consent_and_report_progress(fake, tmp_path):
    fake.start()
    client, fake_server, restarts, _saved = _app(fake, tmp_path)

    status = client.get("/api/local-ai/status").json()
    assert status["success"] and status["state"] == "needs_model" and status["prompt"] is True

    refused = client.post("/api/local-ai/setup", json={})
    assert refused.status_code == 400 and fake_server.local_ai_setup.job() is None

    started = client.post("/api/local-ai/setup", json={"consent": True}).json()
    assert started["job"]["status"] in {"running", "completed"}
    assert fake_server.local_ai_setup.wait(10)["status"] == "completed"
    assert restarts and restarts[-1][1:] == (True, True)  # the assistant restarts on the new model
    assert client.get("/api/local-ai/status").json()["state"] == "ready"


def test_not_now_is_remembered(fake, tmp_path):
    fake.start()
    client, fake_server, _restarts, saved = _app(fake, tmp_path)

    answer = client.post("/api/local-ai/prompt/dismiss").json()

    assert answer["prompt"] is False and answer["needs_consent"] is True
    assert saved[-1]["local_ai_setup"]["prompt_dismissed"] is True
    assert fake_server.STATE.local_ai_prompt_dismissed is True


def test_a_cloud_provider_has_nothing_to_set_up(fake, tmp_path):
    client, fake_server, _restarts, _saved = _app(fake, tmp_path)
    fake_server.STATE.config["ai_provider"]["provider"] = "openrouter"

    assert client.get("/api/local-ai/status").json()["state"] == "not_used"
    assert client.post("/api/local-ai/setup", json={"consent": True}).status_code == 409
