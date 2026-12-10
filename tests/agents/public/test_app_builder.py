import asyncio
import base64
from contextlib import contextmanager
import gzip
import json
import os
import re
import socket
import threading
import time
import zipfile
from types import SimpleNamespace

import pytest
import requests
import uvicorn
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from autoyou_agents.app_builder_agent import builds, source
from autoyou_agents.app_builder_agent.plan import BuildPlan, InvalidModelPlan, detect_plan, suggested_plan
from autoyou_agents.app_builder_agent.runner import PREVIEW_NETWORK_ENV, AppEndpoint, DockerRunner
from autoyou_agents.app_builder_agent.website.backend import app as website
from shared import platform_runtime


OWN_REMOTE = {"X-AutoYou-Remote-Browser": "webrtc", "X-AutoYou-Remote-Access-Role": "admin",
              "X-AutoYou-Device-Ownership": "own"}
SHARED_REMOTE = {**OWN_REMOTE, "X-AutoYou-Device-Ownership": "shared"}


def test_docker_jobs_use_the_mounted_user_data_directory(tmp_path, monkeypatch):
    monkeypatch.setenv(PREVIEW_NETWORK_ENV, "autoyou_fixture_app_builder_preview")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "volume"))
    monkeypatch.setenv("AUTOYOU_TEST_ROOT", str(tmp_path / "test"))
    monkeypatch.delenv("AUTOYOU_RUNTIME_ROOT", raising=False)
    monkeypatch.setattr(platform_runtime, "get_platform", lambda: "linux")
    assert builds.builds_root() == tmp_path / "test" / "AutoYou" / "app_builder"
    monkeypatch.delenv("AUTOYOU_TEST_ROOT")
    assert builds.builds_root() == tmp_path / "volume" / "AutoYou" / "app_builder"


def folder_upload(files: dict[str, bytes]) -> bytes:
    listing = json.dumps([[path, len(value)] for path, value in files.items()]).encode("utf-8")
    return len(listing).to_bytes(4, "big") + listing + b"".join(files.values())


def wait_ready(client, path, seconds=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = client.get(path).json()
        if result.get("phase") == "ready":
            return result
        assert result.get("phase") != "failed", result.get("message")
        time.sleep(0.1)
    pytest.fail(f"Timed out waiting for build {path}")


@pytest.mark.parametrize("archive_name", ["../escape.html", "C:/escape.html", "safe/../escape.html", "safe/CON"])
def test_archive_rejects_unsafe_names(tmp_path, archive_name):
    path = tmp_path / "project.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(archive_name, "fixture")
    with pytest.raises(source.BuildError):
        source.extract_archive(path, tmp_path / "source")
    assert not (tmp_path / "escape.html").exists()


def test_browser_folder_rejects_case_collisions(tmp_path):
    upload = tmp_path / "upload.bin"
    upload.write_bytes(folder_upload({"Example/app.txt": b"one", "example/app.txt": b"two"}))
    with pytest.raises(source.BuildError, match="conflicting"):
        source.unpack_browser_folder(upload, tmp_path / "source")


def test_project_urls_and_private_address_pinning(monkeypatch):
    assert source.project_url("https://github.com/example/demo.git") == ("https://codeload.github.com/example/demo/zip/HEAD", "demo")
    assert source.project_url("github.com/example/demo?tab=readme-ov-file#readme")[1] == "demo"
    assert source.project_url("https://gitlab.com/group/demo") == (
        "https://gitlab.com/api/v4/projects/group%2Fdemo/repository/archive.zip", "demo",
    )
    with pytest.raises(source.BuildError):
        source.project_url("https://example:secret@github.com/example/demo")

    async def check():
        async def private_answer(*_args, **_kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.0.10", 443))]

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", private_answer)
        with pytest.raises(OSError, match="public IP"):
            await source.PublicResolver().resolve("repo.example", 443)

    asyncio.run(check())


@pytest.mark.parametrize(("url", "archive"), [
    ("https://github.com/example/.github/tree/feature%2Fui",
     "https://codeload.github.com/example/.github/zip/feature/ui"),
    ("https://github.com/example/demo/releases/tag/v1",
     "https://codeload.github.com/example/demo/zip/refs/tags/v1"),
    ("https://github.com/example/demo/commit/abcd123",
     "https://codeload.github.com/example/demo/zip/abcd123"),
    ("https://gitlab.com/group/subgroup/demo/-/tree/feature/ui?ref_type=heads",
     "https://gitlab.com/api/v4/projects/group%2Fsubgroup%2Fdemo/repository/archive.zip?sha=feature%2Fui&ref_type=heads"),
    ("https://gitlab.com/group/demo/-/releases/v1",
     "https://gitlab.com/api/v4/projects/group%2Fdemo/repository/archive.zip?sha=v1&ref_type=tags"),
    ("https://gitlab.com/api/v4/projects/123/repository/archive.zip?sha=main",
     "https://gitlab.com/api/v4/projects/123/repository/archive.zip?sha=main"),
    ("https://archive.example/demo.tar.gz?signature=one%2Btwo",
     "https://archive.example/demo.tar.gz?signature=one%2Btwo"),
])
def test_project_url_retains_requested_version(url, archive):
    assert source.project_url(url)[0] == archive


@pytest.mark.parametrize("suffix", ["tree/%2e%2e/main", "tree/branch%0A", "commit/branch"])
def test_project_url_rejects_invalid_refs(suffix):
    with pytest.raises(source.BuildError, match="link"):
        source.project_url(f"https://github.com/example/demo/{suffix}")


@pytest.mark.parametrize(("repo", "variable", "endpoint"), [
    ("https://github.com/example/demo/tree/feature/ui", source.GITHUB_TOKEN_ENV,
     "https://api.github.com/repos/example/demo/zipball/feature%2Fui"),
    ("https://gitlab.com/example/demo", source.GITLAB_TOKEN_ENV,
     "https://gitlab.com/api/v4/projects/example%2Fdemo/repository/archive.zip"),
    ("https://api.github.com.example/demo.zip", None, None),
])
def test_repository_credentials_stay_on_provider_archive_request(tmp_path, monkeypatch, repo, variable, endpoint):
    monkeypatch.setenv(source.GITHUB_TOKEN_ENV, "test-github-download-token")
    monkeypatch.setenv(source.GITLAB_TOKEN_ENV, "test-gitlab-download-token")
    calls = []
    archive_url, _title = source.project_url(repo)
    mirror_url = "https://archive.example/demo.zip?signature=one%2Btwo"

    class Session:
        def __init__(self, *, connector, **kwargs):
            self.connector = connector
            assert kwargs["trust_env"] is False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            await self.connector.close()

        def get(self, url, *, headers, allow_redirects):
            calls.append((str(url), dict(headers or {})))
            assert allow_redirects is False
            return Response(len(calls))

    class Response:
        content_length = 7

        def __init__(self, step):
            self.status = {1: 404, 2: 302, 3: 200}[step]
            self.headers = {"Location": mirror_url} if step == 2 else {}
            self.content = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def iter_chunked(self, _size):
            yield b"fixture"

    monkeypatch.setattr(source.aiohttp, "ClientSession", Session)
    destination = tmp_path / "archive.zip"
    if variable:
        asyncio.run(source.download_archive(archive_url, destination))
        assert destination.read_bytes() == b"fixture"
        assert calls[1][0] == endpoint
        assert calls[1][1]["Authorization"] == f"Bearer {os.environ[variable]}"
        assert calls[2] == (mirror_url, {})
    else:
        with pytest.raises(source.BuildError, match="HTTP 404"):
            asyncio.run(source.download_archive(archive_url, destination))
        assert len(calls) == 1
        assert not destination.exists()
    assert calls[0] == (archive_url, {})


def test_plan_validation_and_stack_detection(tmp_path):
    (tmp_path / "package.json").write_text('{"scripts":{"build":"vite build"},"devDependencies":{"vite":"latest"}}')
    plan = detect_plan(tmp_path)
    assert (plan.stack, plan.mode, plan.directory) == ("node", "static", "dist")
    with pytest.raises(source.BuildError, match="container image"):
        BuildPlan.parse({"stack":"python", "mode":"web", "run":["sh", "-c", "echo fixture"]}, tmp_path)
    with pytest.raises(source.BuildError, match="file name"):
        BuildPlan.parse({"stack":"python", "mode":"static", "directory":"../other"}, tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize("repair", [False, True])
async def test_planner_reuses_the_chat_models_window_and_retains_diagnostics(tmp_path, monkeypatch, repair):
    from autoyou_agents import model_config
    from shared import ollama_gateway

    for name in ("package.json", "pyproject.toml", "requirements.txt", "dockerfile"):
        (tmp_path / name).write_text("Long fixture documentation. " * 500)
    (tmp_path / "README.md").write_text(
        "# Fixture app\n\n" + "Long fixture introduction. " * 500
        + "\n\n## Running locally\n\n```sh\npython scripts/fixture.py --port 8123\n```\n",
    )
    monkeypatch.setenv("OLLAMA_MODEL", "synthetic:3b")
    monkeypatch.delenv("AUTOYOU_BUILDER_SUITE_OLLAMA_MODEL", raising=False)
    monkeypatch.delenv("AUTOYOU_AGENT_BUILDER_OLLAMA_MODEL", raising=False)
    monkeypatch.setattr(model_config, "resolve_ollama_num_ctx", lambda name: (2048, "fixture"))
    calls = []

    async def probe(_base):
        return {"models": ["synthetic:27b", "synthetic:3b"]}

    command = ["python", "scripts/fixture.py", "--port", "8123"]

    async def chat(**request):
        calls.append(request)
        if repair:
            return {"response": '{"port":8123,"run":null}'}
        return {"response": json.dumps({"stack": "python", "mode": "web", "port": 8123,
                                        "run": {"program": command[0], "args": command[1:]}})}

    monkeypatch.setattr(ollama_gateway, "probe_ollama", probe)
    monkeypatch.setattr(ollama_gateway, "call_ollama_gateway", chat)
    prior = BuildPlan("python", "web", run=command) if repair else None
    plan = await suggested_plan(tmp_path, prior, "Fixture build failed.", "Fixture repair.")
    assert plan.mode == "web" and plan.run == command and plan.port == 8123
    assert len(calls) == 1 and calls[0]["model"] == "synthetic:3b"
    assert calls[0]["options"]["num_ctx"] == 2048
    assert calls[0]["response_format"]["properties"]["port"]["type"] == "integer"
    assert ("run" in calls[0]["response_format"]["required"]) == (not repair)
    user_content = calls[0]["messages"][-1]["content"]
    assert "Fixture build failed." in user_content and "Fixture repair." in user_content
    assert "python scripts/fixture.py --port 8123" in user_content
    assert len(user_content) < 5500


def test_admin_origin_allows_only_scoped_loopback_preview_requests(tmp_path, monkeypatch):
    import server

    manager = builds.AppBuilds(tmp_path / "builds")
    job_id = "0" * 24
    manager.path(job_id).mkdir(parents=True)
    job = manager._write({"id": job_id, "created": time.time(), "phase": "ready", "port": 12345,
                          "fingerprint": "00" * 32})
    path = f"/agent/app_builder_agent/runtime/{job_id}/{manager.grant(job)}/details.html"
    absent_grant = f"/agent/app_builder_agent/runtime/{job_id}/{'z' * 32}/details.html"
    backend = website.create_app(manager)

    async def page_proxy(scope, receive, send):
        path = scope["path"].removeprefix("/agent/app_builder_agent")
        await backend({**scope, "path": path, "raw_path": path.encode("ascii")}, receive, send)

    monkeypatch.setattr(server.WEBSITE_GATEWAY, "_page_service_app", lambda: page_proxy)
    monkeypatch.setattr(server, "_has_loaded_config_session", lambda: True)
    monkeypatch.setattr(server, "_get_unlock_state", lambda: "Ready")
    monkeypatch.setattr(server.STATE, "config", {"agent_frontends": {"app_builder_agent": True}})
    monkeypatch.delenv("AUTOYOU_ADMIN_TRUST_PUBLISHED_LOOPBACK", raising=False)

    with TestClient(server.admin_app, base_url="http://127.0.0.1", client=("127.0.0.1", 52345)) as client:
        preflight = {"Origin": "null", "Access-Control-Request-Method": "POST",
                     "Access-Control-Request-Headers": "content-type"}
        preview = client.options(path, headers=preflight)
        assert preview.status_code == 204
        assert preview.headers["access-control-allow-origin"] == "*"
        assert "access-control-allow-credentials" not in preview.headers
        protected = client.options("/agent/app_builder_agent/api/builds", headers=preflight)
        assert protected.status_code == 400 and "access-control-allow-origin" not in protected.headers
        assert client.post(absent_grant, headers={"Origin": "null"}, json={}).status_code == 404
        assert client.get("/agent/app_builder_agent/api/builds").status_code == 401
        assert client.post("/agent/app_builder_agent/api/builds", headers={"Origin": "null"}, json={}).status_code == 403
        assert client.options(path, headers=OWN_REMOTE).status_code == 401

    with TestClient(server.admin_app, base_url="http://127.0.0.1", client=("172.29.0.2", 52345)) as client:
        assert client.options(path).status_code == 401
        monkeypatch.setenv("AUTOYOU_ADMIN_TRUST_PUBLISHED_LOOPBACK", "1")
        assert client.options(path).status_code == 204
        assert client.options(path, headers={"Host": "network.example.test"}).status_code == 401


def test_windows_app_finds_docker_desktop_with_a_gui_search_path(tmp_path, monkeypatch):
    from autoyou_agents.app_builder_agent import runner

    monkeypatch.setattr(runner, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    calls = []

    def find(name):
        calls.append(name)
        return None

    monkeypatch.setattr(runner.shutil, "which", find)
    desktop = tmp_path / "Docker/Docker/resources/bin/docker.exe"
    desktop.parent.mkdir(parents=True)
    desktop.touch()
    assert runner.docker_executable() == str(desktop)
    assert calls == ["docker.exe"]


def test_container_runner_refuses_a_nonisolated_preview_network(monkeypatch):
    from autoyou_agents.app_builder_agent import runner

    monkeypatch.setenv(runner.DOCKER_SOCKET_ENV, "/run/synthetic-builder.sock")
    monkeypatch.setenv(runner.PREVIEW_NETWORK_ENV, "synthetic-preview")
    monkeypatch.setenv("DOCKER_CONTEXT", "unrelated-context")
    monkeypatch.setattr(runner, "docker_executable", lambda: "synthetic-docker")
    monkeypatch.setattr(DockerRunner, "_check_socket", staticmethod(lambda _: None))

    def command(argv, **_):
        assert argv[:3] == ["synthetic-docker", "--host", "unix:///run/synthetic-builder.sock"]
        if argv[3] == "version":
            return 0, "linux 29.7.2"
        assert argv[3:5] == ["network", "inspect"]
        return 0, "bridge false nat"

    monkeypatch.setattr(runner, "run_command", command)
    with pytest.raises(runner.RuntimeUnavailable, match="isolated internal Docker bridge"):
        DockerRunner("a" * 24)


def test_management_needs_owner_and_web_session(tmp_path, monkeypatch):
    available = website.create_app(builds.AppBuilds(tmp_path / "builds"))
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    with TestClient(available) as client:
        assert client.get("/api/builds", headers=SHARED_REMOTE).status_code == 403
        assert client.get("/api/builds", headers={**OWN_REMOTE, "X-AutoYou-Remote-Access-Role":"editor"}).status_code == 403
        assert client.get("/api/builds", headers=OWN_REMOTE).json() == {"builds": []}
        assert client.post("/api/builds", headers={"Origin": "null"}, json={}).status_code == 403
        monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": False})
        assert client.get("/api/builds", headers=OWN_REMOTE).status_code == 401


def test_upload_retry_publishes_and_restart_invalidates_preview(tmp_path, monkeypatch):
    from autoyou_page_service import AutoYouPageService

    operations = []

    class Runner:
        def __init__(self, _job_id):
            pass

        def prepare(self, project, plan, _workspace, _update):
            operations.append("prepare")
            assert (project / "index.html").read_text() == "Ready"
            assert plan.mode == "static"

        def cache_build(self, _workspace):
            return None

        def launch(self, _plan, workspace):
            (workspace / "relay.pem").touch()
            return AppEndpoint(12345, "00" * 32)

        def restart(self, plan, workspace):
            operations.append("restart")
            return self.launch(plan, workspace)

        def clean(self):
            pass

        def running(self, port):
            return port == 12345

    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(builds, "DockerRunner", Runner)
    monkeypatch.setattr(builds, "verify_http", lambda *_: True)
    monkeypatch.setattr(builds, "builds_root", lambda: manager.root)
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    payload = folder_upload({"Fixture/README.md": b"Open index.html", "Fixture/index.html": b"Ready"})
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        created = client.post("/api/builds", json={"kind": "upload", "source": "Fixture", "size": len(payload)})
        assert created.status_code == 202
        assert created.json()["upload_chunk_bytes"] == 32 * 1024
        job_id = created.json()["id"]
        path = f"/api/builds/{job_id}"
        first = client.put(f"{path}/upload?offset=0", content=payload[:8])
        assert first.json() == {"uploaded": 8}
        duplicate = client.put(f"{path}/upload?offset=0", content=payload[:8])
        assert duplicate.status_code == 409 and duplicate.json()["uploaded"] == 8
        assert client.post(f"{path}/finish").status_code == 422
        assert client.put(f"{path}/upload?offset=8", content=payload[8:]).status_code == 200
        assert client.post(f"{path}/finish").status_code == 202
        job = wait_ready(client, path)
        assert job["model_calls"] == 0
        generated = manager.path(job_id) / "agent" / job["agent_name"] / "agent.py"
        compile(generated.read_text(), str(generated), "exec")
        assert builds.catalog_entries()[0]["launch_path"] == job["launch_path"]
        page = AutoYouPageService()
        monkeypatch.setattr(page, "_load_live_frontend_registry",
                            lambda: {"frontends": [{"agent_name": "app_builder_agent", "proxy_port": 12345}]})
        with TestClient(page.app, headers=OWN_REMOTE) as directory:
            owner_response = directory.get("/api/agent-directory")
            assert owner_response.headers["Cache-Control"] == "private, no-store"
            entry = next(agent for agent in owner_response.json()["agents"] if agent["agent_name"] == job["agent_name"])
            assert entry["title"] == "Fixture" and entry["launch_path"] == job["launch_path"]
            hidden = directory.get("/api/agent-directory", headers=SHARED_REMOTE)
            assert job["agent_name"] not in hidden.json()["agent_names"]
        assert client.get(f"{path}/verify").json() == {"ready": True}
        preview = client.get(f"/apps/{job_id}/")
        token = re.search(rf"/runtime/{job_id}/([^/]+)/", preview.text)[1]
        assert manager.preview_target(job_id, token)[0] == 12345
        assert client.post(f"{path}/restart").status_code == 202
        wait_ready(client, path)
        assert operations == ["prepare", "restart"]
        assert client.get(f"/runtime/{job_id}/{token}/").status_code == 404
        assert client.delete(path).json() == {"removed": True}
        assert builds.catalog_entries() == []


@pytest.mark.parametrize("invalid_first_plan", [False, True])
def test_repair_is_bounded_and_does_not_publish_a_failed_app(tmp_path, monkeypatch, invalid_first_plan):
    class FailingRunner:
        def __init__(self, _job_id):
            pass

        def prepare(self, *_):
            raise source.BuildError("The test dependency could not be installed.")

        def clean(self):
            pass

    calls = []
    searches = []

    async def suggest(_project, prior, failure, research):
        assert "dependency" in failure
        calls.append(research)
        if invalid_first_plan:
            if len(calls) == 1:
                raise InvalidModelPlan("The plan needs a numeric port.")
            assert "numeric port" in failure
        return BuildPlan("python", "static", directory=f"attempt-{len(calls)}")

    async def search(_plan, _error):
        searches.append(True)
        return "test research"

    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "index.html").write_text("Fixture")
    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(builds, "DockerRunner", FailingRunner)
    monkeypatch.setattr(builds, "builds_root", lambda: manager.root)
    monkeypatch.setattr(builds, "suggested_plan", suggest)
    monkeypatch.setattr(builds, "research_failure", search)
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    with TestClient(website.create_app(manager)) as client:
        job = client.post("/api/builds", json={"kind": "folder", "source": str(folder)}).json()
        for _ in range(100):
            job = client.get(f"/api/builds/{job['id']}").json()
            if job["phase"] == "failed":
                break
            time.sleep(0.05)
        assert job["phase"] == "failed"
        assert job["model_calls"] == 2
        assert calls == ["test research", "test research" if invalid_first_plan else ""]
        assert searches == [True]
        assert builds.catalog_entries() == []


def test_harness_plan_retries_saved_source_without_ollama(tmp_path, monkeypatch):
    class Runner:
        def __init__(self, _job_id):
            pass

        def prepare(self, project, plan, _workspace, _update):
            assert (project / "public" / "index.html").read_text() == "Fixture"
            if plan.directory != "public":
                raise source.BuildError("The supplied directory has no index.html.")

        def cache_build(self, _workspace):
            return None

        def launch(self, _plan, workspace):
            (workspace / "relay.pem").touch()
            return AppEndpoint(12345, "00" * 32)

        def running(self, port):
            return port == 12345

        def clean(self):
            pass

    async def unexpected_model(*_):
        pytest.fail("The harness supplied the plan")

    folder = tmp_path / "project"
    (folder / "public").mkdir(parents=True)
    (folder / "public" / "index.html").write_text("Fixture")
    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(builds, "DockerRunner", Runner)
    monkeypatch.setattr(builds, "suggested_plan", unexpected_model)
    monkeypatch.setattr(builds, "verify_http", lambda *_: True)
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    initial = {"stack": "python", "mode": "static", "directory": "missing"}
    source_input = {"kind": "folder", "source": str(folder)}
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        invalid = client.post("/api/builds", json={**source_input, "plan": {**initial, "workdir": "../outside"}})
        assert invalid.status_code == 422 and manager.list() == []
        created = client.post("/api/builds", json={**source_input, "plan": initial})
        assert created.status_code == 202
        path = f"/api/builds/{created.json()['id']}"
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            failed = client.get(path).json()
            if failed["phase"] == "failed":
                break
            time.sleep(0.05)
        assert failed["phase"] == "failed" and failed["model_calls"] == 0
        assert "no index.html" in failed["message"]
        folder.rename(tmp_path / "original-moved")
        revised = {"plan": {**initial, "directory": "public"}}
        assert client.post(f"{path}/restart", headers=SHARED_REMOTE, json=revised).status_code == 403
        assert client.post(f"{path}/restart", json=revised).status_code == 202
        assert wait_ready(client, path, seconds=5)["model_calls"] == 0
        assert client.get(f"{path}/verify").json() == {"ready": True}
        assert client.post(f"{path}/restart", json=revised).status_code == 422


@contextmanager
def serve(app, **options):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False, **options))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            end = time.monotonic() + 10
            while not server.started and time.monotonic() < end:
                time.sleep(0.03)
            assert server.started
            yield port
        finally:
            server.should_exit = True
            thread.join(timeout=10)


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
def test_docker_build_through_website_proxy(tmp_path, monkeypatch):
    from autoyou_page_service import AutoYouPageService
    from autoyou_agents.shared_tools import scheduler_mission_control

    manager = builds.AppBuilds(tmp_path / "app_builder")
    monkeypatch.setattr(builds, "builds_root", lambda: manager.root)
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    monkeypatch.setattr(scheduler_mission_control, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    monkeypatch.setattr(scheduler_mission_control, "_maybe_upgrade_shared_session_cookie", lambda *_: None)
    payload = folder_upload({"Example/index.html": b'<!doctype html><head></head><h1>Example</h1><img src="/logo.png">',
                             "Example/README.md": b"Serve the static site.", "Example/logo.png": b"fixture-logo"})
    with serve(website.create_app(manager)) as port:
        page = AutoYouPageService()
        frontend = {"agent_name": "app_builder_agent", "title": "App Builder", "proxy_port": port}
        monkeypatch.setattr(page, "_load_live_frontend_registry", lambda: {"frontends": [frontend]})
        with TestClient(page.app, headers=OWN_REMOTE) as client:
            assert client.get("/agent/app_builder_agent/").status_code == 200
            api = "/agent/app_builder_agent/api/builds"
            reply = client.post(api, json={"kind":"upload", "source":"Example", "size":len(payload)})
            assert reply.status_code == 202
            job_path = f"{api}/{reply.json()['id']}"
            try:
                assert client.put(f"{job_path}/upload?offset=0", content=payload).status_code == 200
                assert client.post(f"{job_path}/finish").status_code == 202
                job = wait_ready(client, job_path, seconds=180)
                assert client.get(f"{job_path}/verify").json() == {"ready": True}
                runner = DockerRunner(job["id"])
                if runner.preview_network:
                    bindings = runner.docker("inspect", "--format", "{{json .HostConfig.PortBindings}}", runner.relay)
                    assert not json.loads(bindings)
                    networks = "{{json .NetworkSettings.Networks}}"
                    assert set(json.loads(runner.docker("inspect", "--format", networks, runner.relay))) == {
                        runner.network, runner.preview_network,
                    }
                    assert set(json.loads(runner.docker("inspect", "--format", networks, runner.name))) == {runner.network}
                    assert manager.read(job["id"])["relay_host"] == runner.relay
                apps = client.get("/api/websites").json()["frontends"]
                assert any(entry.get("launch_path") == job["launch_path"] for entry in apps)
                assert not client.get("/api/websites", headers=SHARED_REMOTE).json()["frontends"]
                shell = client.get(job["launch_path"])
                preview_path = re.search(r'<iframe[^>]+src="([^"]+)"', shell.text)[1]
                preview = client.get(preview_path)
                assert preview.status_code == 200 and "<h1>Example</h1>" in preview.text
                assert "sandbox allow-scripts" in preview.headers["content-security-policy"]
                assert "allow-same-origin" not in preview.headers["content-security-policy"]
                assert client.get(preview_path + "logo.png").content == b"fixture-logo"
                assert client.get(preview_path, headers=SHARED_REMOTE).status_code == 404
            finally:
                client.delete(job_path)


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
@pytest.mark.parametrize("mode", ["cli", "web"])
def test_generated_app_interfaces_run_real_tools(tmp_path, monkeypatch, mode):
    project = tmp_path / "interface-fixture"
    project.mkdir()
    plan = {"stack": "python", "mode": mode, "run": ["python", "fixture.py"]}
    (project / "autoyou.app.json").write_text(json.dumps(plan), encoding="ascii")
    if mode == "cli":
        fixture = (
            "import argparse\n"
            "parser = argparse.ArgumentParser()\n"
            "parser.add_argument('--text', required=True)\n"
            "print(parser.parse_args().text)\n"
        )
    else:
        fixture = (
            "import os\n"
            "from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer\n"
            "class Handler(BaseHTTPRequestHandler):\n"
            "    def do_GET(self):\n"
            "        self.send_response(200)\n"
            "        self.send_header('Content-Type', 'application/json')\n"
            "        self.end_headers()\n"
            "        self.wfile.write(b'{\"status\":\"fixture ready\"}')\n"
            "ThreadingHTTPServer(('0.0.0.0', int(os.environ['PORT'])), Handler).serve_forever()\n"
        )
    (project / "fixture.py").write_text(fixture, encoding="ascii")
    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        created = client.post("/api/builds", json={"kind": "folder", "source": str(project)})
        assert created.status_code == 202
        path = f"/api/builds/{created.json()['id']}"
        try:
            job = wait_ready(client, path)
            assert job["model_calls"] == 0
            response = client.get(job["launch_path"].removeprefix("/agent/app_builder_agent"))
            if mode == "cli":
                assert 'id="run-form"' in response.text
                result = client.post(f"{path}/invoke", json={"arguments": '--text "fixture output"'})
                assert result.json() == {"output": "fixture output"}
            else:
                assert 'id="api-form"' in response.text
                preview = re.search(r'data-preview="([^"]+)"', response.text)[1].removeprefix("/agent/app_builder_agent")
                assert client.get(preview).json() == {"status": "fixture ready"}
        finally:
            client.delete(path)


LIVE_APP_FILES = {
    "README.md": b"Install with npm install and run with npm start. The browser opens a socket and an event stream.",
    "package.json": b'{"scripts":{"start":"node app.js"},"dependencies":{"ws":"8.18.3"}}',
    "app.js": b"""
const fs = require('node:fs');
const {createServer} = require('node:http');
const {WebSocketServer} = require('ws');
const starts = (fs.existsSync('starts.txt') ? Number(fs.readFileSync('starts.txt')) : 0) + 1;
fs.writeFileSync('starts.txt', String(starts));
const server = createServer((request, response) => {
  if (request.url === '/events') {
    response.writeHead(200, {'Content-Type': 'text/event-stream'});
    response.write('data: live-fixture\\n\\n');
    setTimeout(() => response.end(), 6000);
  } else if (request.url === '/state') {
    response.writeHead(200, {'Content-Type': 'application/json'});
    response.end(JSON.stringify({starts, persisted: fs.existsSync('used.txt')}));
  } else if (request.url === '/sign-in') {
    response.writeHead(204, {'Set-Cookie': 'fixture=app; Path=/; HttpOnly; Secure'});
    response.end();
  } else if (request.url === '/session') {
    response.writeHead(200, {'Content-Type': 'text/plain'});
    response.end(request.headers.cookie || 'signed-out');
  } else if (request.url === '/redirect') {
    response.writeHead(302, {'Location': 'https://' + request.headers.host + '/state'});
    response.end();
  } else {
    response.writeHead(200, {'Content-Type': 'text/html'});
    response.end('<!doctype html><head><title>Live fixture</title></head><body><div id="socket"></div><div id="events"></div>' +
      '<script>const socket=new WebSocket("/socket","fixture");' +
      'socket.onopen=()=>socket.send("from-browser");' +
      'socket.onmessage=event=>document.querySelector("#socket").textContent=event.data;' +
      'const events=new EventSource("/events");' +
      'events.onmessage=event=>{document.querySelector("#events").textContent=event.data;events.close();};' +
      '</script></body>');
  }
});
const sockets = new WebSocketServer({server, path: '/socket'});
sockets.on('connection', (socket, request) => {
  const wrongCookie = request.url.includes('signed-in=1') ? request.headers.cookie !== 'fixture=app' : Boolean(request.headers.cookie);
  if (request.headers.authorization || wrongCookie || request.headers['x-autoyou-remote-browser']) {
    socket.close(1011, 'Unexpected credential header');
    return;
  }
  socket.on('message', (message, binary) => {
    fs.writeFileSync('used.txt', 'used');
    socket.send(message, {binary});
  });
});
server.listen(Number(process.env.PORT), '0.0.0.0');
""",
}


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
def test_app_live_connections_and_restart_keep_runtime_data(tmp_path, monkeypatch):
    from autoyou_page_service import AutoYouPageService
    from autoyou_agents.shared_tools import scheduler_mission_control

    manager = builds.AppBuilds(tmp_path / "app_builder")
    monkeypatch.setattr(builds, "builds_root", lambda: manager.root)
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    monkeypatch.setattr(scheduler_mission_control, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    monkeypatch.setattr(scheduler_mission_control, "_maybe_upgrade_shared_session_cookie", lambda *_: None)
    folder = tmp_path / "live-fixture"
    folder.mkdir()
    for name, content in LIVE_APP_FILES.items():
        (folder / name).write_bytes(content)
    with serve(website.create_app(manager)) as port:
        page = AutoYouPageService()
        frontend = {"agent_name": "app_builder_agent", "proxy_port": port, "websocket_enabled": True}
        monkeypatch.setattr(page, "_load_live_frontend_registry", lambda: {"frontends": [frontend]})
        with TestClient(page.app, headers=OWN_REMOTE) as client, serve(page.app) as page_port:
            response = client.post("/agent/app_builder_agent/api/builds", json={"kind": "folder", "source": str(folder)})
            assert response.status_code == 202
            job_path = f"/agent/app_builder_agent/api/builds/{response.json()['id']}"
            try:
                job = wait_ready(client, job_path, seconds=180)
                shell = client.get(job["launch_path"])
                preview = re.search(r'<iframe[^>]+src="([^"]+)"', shell.text)[1]
                assert client.get(preview + "state").json() == {"starts": 1, "persisted": False}
                redirect = client.get(preview + "redirect", follow_redirects=False)
                assert redirect.headers["Location"] == preview + "state"
                sign_in = client.post(preview + "sign-in", headers={"Cookie": "host-session=synthetic"})
                assert sign_in.status_code == 204 and "set-cookie" not in sign_in.headers
                assert client.get(preview + "session").text == "fixture=app"
                another_preview = re.search(r'<iframe[^>]+src="([^"]+)"', client.get(job["launch_path"]).text)[1]
                assert client.get(another_preview + "session").text == "signed-out"
                runner = DockerRunner(job["id"])
                original = runner.docker("container", "inspect", "--format", "{{.Id}}", runner.name)
                with client.websocket_connect(
                    preview + "socket?signed-in=1", subprotocols=["fixture"],
                    headers={"Cookie": "example=test", "Authorization": "Bearer synthetic"},
                ) as stream:
                    assert stream.accepted_subprotocol == "fixture"
                    stream.send_text("hello")
                    assert stream.receive_text() == "hello"
                    stream.send_bytes(b"\x00\x01\xff")
                    assert stream.receive_bytes() == b"\x00\x01\xff"
                with pytest.raises(WebSocketDisconnect), client.websocket_connect(preview + "socket", headers=SHARED_REMOTE):
                    pytest.fail("A shared device opened the imported app socket")
                with pytest.raises(WebSocketDisconnect), client.websocket_connect(job["launch_path"]):
                    pytest.fail("The management route accepted a socket")
                with requests.get(f"http://127.0.0.1:{page_port}{preview}events", headers={"Accept": "text/event-stream"},
                                  timeout=(3, 3), stream=True) as events:
                    assert events.status_code == 200
                    assert next(events.iter_lines()) == b"data: live-fixture"

                assert client.post(f"{job_path}/restart").status_code == 202
                job = wait_ready(client, job_path)
                assert client.get(preview + "state").status_code == 404
                with pytest.raises(WebSocketDisconnect), client.websocket_connect(preview + "socket"):
                    pytest.fail("A grant from before restart was still accepted")
                shell = client.get(job["launch_path"])
                preview = re.search(r'<iframe[^>]+src="([^"]+)"', shell.text)[1]
                assert client.get(preview + "state").json() == {"starts": 2, "persisted": True}
                assert runner.docker("container", "inspect", "--format", "{{.Id}}", runner.name) == original

                # Force a cold recovery of this test workload. Opening the launch
                # URL should restore its npm output and verify without installing.
                assert manager.read(job["id"])["prepared_build"]
                runner.docker("stop", "--time", "2", runner.name)
                with monkeypatch.context() as cold:
                    def fail_install(*_args):
                        raise source.BuildError("Cold recovery attempted a fresh installation")

                    cold.setattr(DockerRunner, "prepare", fail_install)
                    recovering = client.get(job["launch_path"], follow_redirects=False)
                    assert recovering.status_code == 303
                    job = wait_ready(client, job_path)
                assert job["model_calls"] == 0
                assert runner.docker("container", "inspect", "--format", "{{.Id}}", runner.name) != original
                restored = client.get(job["launch_path"])
                restored_url = re.search(r'<iframe[^>]+src="([^"]+)"', restored.text)[1]
                assert client.get(restored_url + "state").json()["starts"] == 1
            finally:
                client.delete(job_path)


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_PEER") != "1", reason="requires a local WebRTC test environment")
def test_imported_app_socket_over_a_real_webrtc_datachannel(tmp_path, monkeypatch):
    from aiortc import RTCConfiguration, RTCPeerConnection
    from fastapi import FastAPI, WebSocket
    from autoyou_agents.app_builder_agent.runner import _relay_certificate
    from autoyou_agents.shared_tools.agent_directory import command_name_for_agent
    from autoyou_agents.shared_tools import scheduler_mission_control
    from autoyou_page_service import AutoYouPageService
    from shared.datachannel_manager import (DataChannelManager, MessageType, create_chat_message, create_http_request_message,
                                            create_http_ws_data_message, decode_http_ws_data_payload)
    from shared.session_execution import SessionExecutionManager
    import rest_api
    import server

    relay = FastAPI()

    @relay.websocket("/socket")
    async def echo(socket: WebSocket):
        protocols = socket.scope.get("subprotocols", [])
        await socket.accept(subprotocol="fixture" if "fixture" in protocols else None)
        data = await socket.receive_bytes()
        await socket.send_bytes(data)
        await socket.close()

    certificate_file = tmp_path / "relay.pem"
    _, key, fingerprint = _relay_certificate(certificate_file)
    key_file = tmp_path / "relay.key"
    key_file.write_text(key, encoding="ascii")
    job_id = "a" * 24
    manager = builds.AppBuilds(tmp_path / "builder")
    manager.path(job_id).mkdir(parents=True)
    agent = builds.scaffold_imported_app(job_id, "Synthetic Fixture", manager.path(job_id) / "agent")
    monkeypatch.setattr(builds, "builds_root", lambda: manager.root)
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    monkeypatch.setattr(scheduler_mission_control, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    monkeypatch.setattr(scheduler_mission_control, "_maybe_upgrade_shared_session_cookie", lambda *_: None)

    async def unexpected_model(*_args, **_kwargs):
        pytest.fail("The app picker sent a model request")

    monkeypatch.setattr(rest_api, "process_chat_message", unexpected_model)

    async def exchange(path: str):
        engine = server.WebRTCManager()
        owner = "synthetic-app-owner"
        sessions = SessionExecutionManager()
        identity = sessions.bind_transport_owner("cloud", "synthetic-device", raw_session_id=owner, pairing_mode="cloud")
        monkeypatch.setattr(server, "resolve_webrtc_chat_identity", sessions.resolve_webrtc_identity)
        monkeypatch.setattr(server, "get_session_execution_manager", lambda: sessions)
        engine.remember_device_ownership(identity, "own")
        assert engine.device_ownership_for_session(owner) == "own"
        client_peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        server_peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        client = DataChannelManager(role="client")
        host = DataChannelManager(role="server")
        engine.datachannel_managers[owner] = host
        opened = asyncio.Event()
        messages = asyncio.Queue()
        incoming = client_peer.createDataChannel("autoyou", ordered=True)

        @incoming.on("open")
        def open_client():
            client.set_datachannel(incoming)
            opened.set()

        @incoming.on("message")
        async def client_message(data):
            await client.handle_received_message(data)

        @server_peer.on("datachannel")
        def open_host(channel):
            host.set_datachannel(channel)

            @channel.on("message")
            async def host_message(data):
                await host.handle_received_message(data)

        host.register_handler(MessageType.HTTP_REQUEST, engine._handle_http_request)
        host.register_handler(MessageType.HTTP_WS_DATA, engine._handle_ws_data_from_client)
        host.register_handler(MessageType.CHAT, lambda message: engine._handle_chat_message(message, trusted_session_id=owner))
        for kind in (MessageType.CHAT, MessageType.VOICE_CALL_CONTROL, MessageType.HTTP_RESPONSE, MessageType.HTTP_WS_UPGRADE,
                     MessageType.HTTP_WS_DATA, MessageType.HTTP_WS_CLOSE):
            client.register_handler(kind, messages.put)

        def upgrade(target):
            return create_http_request_message("GET", target, {"Upgrade": "websocket", "Sec-WebSocket-Protocol": "fixture"},
                                               session_id=owner)

        async def browser_request(method, target, body=None):
            headers = {}
            if isinstance(body, bytes):
                headers["Content-Type"] = "application/octet-stream"
                encoded = base64.b64encode(body).decode("ascii")
            elif body is not None:
                headers["Content-Type"] = "application/json"
                encoded = json.dumps(body)
            else:
                encoded = ""
            request = create_http_request_message(method, target, headers, body=encoded, session_id=owner)
            if isinstance(body, bytes):
                request.payload["body_base64"] = True
            assert await client.send_message(request)
            response = await asyncio.wait_for(messages.get(), timeout=12)
            assert response.header.message_type == MessageType.HTTP_RESPONSE
            assert response.payload["request_id"] == request.header.message_id
            text = response.payload["body"]
            if response.payload.get("compressed"):
                text = gzip.decompress(base64.b64decode(text)).decode("utf-8")
            return response.payload["status_code"], text

        async def import_folder():
            base = "/agent/app_builder_agent/api/builds"
            data = folder_upload({"Remote Fixture/index.html": b"<title>Imported over the paired browser</title>",
                                  "Remote Fixture/payload.txt": b"n" * 70_000})
            code, text = await browser_request("POST", base, {"kind": "upload", "source": "Remote Fixture", "size": len(data)})
            assert code == 202, text
            created = json.loads(text)
            job_path = f"{base}/{created['id']}"
            try:
                chunk_size = created["upload_chunk_bytes"]
                assert chunk_size == 32 * 1024
                for offset in range(0, len(data), chunk_size):
                    code, text = await browser_request("PUT", f"{job_path}/upload?offset={offset}", data[offset:offset + chunk_size])
                    assert code == 200 and json.loads(text)["uploaded"] == min(len(data), offset + chunk_size), text
                assert (await browser_request("POST", f"{job_path}/finish"))[0] == 202
                deadline = time.monotonic() + 60
                while time.monotonic() < deadline:
                    code, text = await browser_request("GET", job_path)
                    assert code == 200, text
                    job = json.loads(text)
                    if job["phase"] == "ready":
                        break
                    assert job["phase"] != "failed", job["message"]
                    await asyncio.sleep(0.2)
                else:
                    pytest.fail("The paired browser's import did not become ready")
                assert job["model_calls"] == 0
                code, shell = await browser_request("GET", job["launch_path"])
                assert code == 200
                preview = re.search(r'<iframe[^>]+src="([^"]+)"', shell)[1]
                code, content = await browser_request("GET", preview)
                assert code == 200 and "Imported over the paired browser" in content
            finally:
                code, _ = await browser_request("DELETE", job_path)
                if code != 200:
                    runner = await asyncio.to_thread(DockerRunner, created["id"])
                    await asyncio.to_thread(runner.clean)

        try:
            await client_peer.setLocalDescription(await client_peer.createOffer())
            await server_peer.setRemoteDescription(client_peer.localDescription)
            await server_peer.setLocalDescription(await server_peer.createAnswer())
            await client_peer.setRemoteDescription(server_peer.localDescription)
            await asyncio.wait_for(opened.wait(), timeout=10)
            assert await client.send_message(upgrade("/agent/app_builder_agent/"))
            rejected = await asyncio.wait_for(messages.get(), timeout=10)
            assert rejected.header.message_type == MessageType.HTTP_WS_CLOSE

            assert await client.send_message(upgrade(path))
            connected = await asyncio.wait_for(messages.get(), timeout=10)
            assert connected.payload["status"] == "connected"
            assert connected.payload["subprotocol"] == "fixture"
            request_id = connected.payload["request_id"]
            payload = b"app-builder-peer\x00\xff"
            assert await client.send_message(create_http_ws_data_message(request_id, payload, session_id=owner))
            echoed = await asyncio.wait_for(messages.get(), timeout=10)
            assert decode_http_ws_data_payload(echoed.payload) == (payload, True)
            closed = await asyncio.wait_for(messages.get(), timeout=10)
            assert closed.header.message_type == MessageType.HTTP_WS_CLOSE

            if os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") == "1":
                await import_folder()

            command_name = command_name_for_agent(agent["agent_name"])
            command = create_chat_message(f"go to {command_name} agent", owner, "synthetic-device")
            assert await client.send_message(command)
            control = await asyncio.wait_for(messages.get(), timeout=10)
            assert control.header.message_type == MessageType.VOICE_CALL_CONTROL
            assert control.payload["event"] == "client_browser_control"
            assert control.payload["url"] == agent["launch_path"]
            response = await asyncio.wait_for(messages.get(), timeout=10)
            assert response.header.message_type == MessageType.CHAT
            assert response.payload["metadata"]["app_launch_path"] == agent["launch_path"]

            engine.remember_device_ownership(identity, "shared")
            command = create_chat_message(f"@{agent['agent_name']}", owner, "synthetic-device",
                                          metadata={"device_ownership": "own", "remote_access_role": "admin"})
            assert await client.send_message(command)
            response = await asyncio.wait_for(messages.get(), timeout=10)
            assert response.header.message_type == MessageType.CHAT
            assert "app_launch_path" not in response.payload["metadata"]
            assert "unavailable" in response.payload["message"]
        finally:
            await client_peer.close()
            await server_peer.close()

    with serve(relay, ssl_keyfile=str(key_file), ssl_certfile=str(certificate_file)) as port:
        job = manager._write({"id": job_id, "created": time.time(), "phase": "ready", "port": port,
                              "fingerprint": fingerprint, "agent": agent})
        path = f"/agent/app_builder_agent/runtime/{job_id}/{manager.grant(job)}/socket"
        with serve(website.create_app(manager)) as backend_port:
            page = AutoYouPageService()
            manifest = json.loads((website.FRONTEND.parent / "manifest.json").read_text(encoding="utf-8"))
            registry = {"frontends": [{**manifest, "proxy_port": backend_port}]}
            monkeypatch.setattr(page, "_load_live_frontend_registry", lambda: registry)
            with serve(page.app) as page_port:
                config = {"autoyou_page": {"port": page_port, "remote_access_role": "admin"},
                          "agent_frontends": {"app_builder_agent": True}}
                monkeypatch.setattr(server.STATE, "config", config)
                monkeypatch.setattr(server.STATE, "dynamic_agent_proxy_ports", {"app_builder_agent": backend_port})
                monkeypatch.delenv("AUTOYOU_PAGE_PORT", raising=False)
                monkeypatch.setattr(server, "load_frontend_registry", lambda: registry)
                asyncio.run(exchange(path))
