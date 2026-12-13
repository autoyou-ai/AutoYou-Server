import asyncio
import base64
from contextlib import asynccontextmanager, contextmanager
import gzip
import hashlib
from http.cookies import SimpleCookie
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import socket
import sys
import tarfile
import threading
import time
import zipfile
from types import SimpleNamespace

import pytest
import requests
import uvicorn
from fastapi.testclient import TestClient
from multidict import CIMultiDict
from starlette.websockets import WebSocketDisconnect
from yarl import URL

from autoyou_agents.app_builder_agent import (
    broker, browser_assets, builds, node_runtime, public_https, repository, runner as runtime, source,
)
from autoyou_agents.app_builder_agent.builds import research_failure
from autoyou_agents.app_builder_agent.container_plan import ContainerPlan, published_app_environment, published_app_secrets
from autoyou_agents.app_builder_agent.fastapi_project import credentials as fastapi_credentials
from autoyou_agents.app_builder_agent.php_runtime import PHP_RUN
from autoyou_agents.app_builder_agent.plan import (
    BUILD_CACHE_DIR, DOTNET_PUBLISH_DIR, MAVEN_APP, NATIVE_APP, POETRY_INSTALL, BuildPlan, InvalidModelPlan, NoSourceRepair,
    detect_plan, resolve_node_runtime, suggested_plan,
)
from autoyou_agents.app_builder_agent.project_edits import edited_files
from autoyou_agents.app_builder_agent.runner import PREVIEW_NETWORK_ENV, AppEndpoint, DockerRunner
from autoyou_agents.app_builder_agent.services import CompanionService, service_password
from autoyou_agents.app_builder_agent.vite_preview import vite_router_config
from autoyou_agents.app_builder_agent.website.backend import app as website
from shared import platform_runtime


@pytest.fixture(autouse=True)
def isolate_external_planning(monkeypatch):
    async def reject_model(_project, _prior, error="", _research=""):
        raise source.BuildError(f"Unexpected model planning in the app builder test. {error}".strip())

    async def skip_research(*_args):
        return ""

    monkeypatch.setattr(builds, "suggested_plan", reject_model)
    monkeypatch.setattr(builds, "research_failure", skip_research)


OWN_REMOTE = {"X-AutoYou-Remote-Browser": "webrtc", "X-AutoYou-Remote-Access-Role": "admin",
              "X-AutoYou-Device-Ownership": "own"}
SHARED_REMOTE = {**OWN_REMOTE, "X-AutoYou-Device-Ownership": "shared"}


def test_preview_preserves_scripts_and_rebases_unquoted_app_paths():
    document = ('<!doctype html><head><link rel=stylesheet href=/theme.css>'
                '<link rel=stylesheet href=//example.invalid/theme.css></head>'
                '<script>const pattern = /href=foo/; const text = "href=/reference";</script>'
                '<img src="/img/photo.png?size=20&amp;fit=cover">')
    preview = website._preview_html(document, "/preview/", "/")
    assert 'href="/preview/theme.css"' in preview
    assert "href=//example.invalid/theme.css" in preview
    assert 'src="/preview/img/photo.png?size=20&amp;fit=cover"' in preview
    assert 'const text = "href=/reference";' in preview


def test_preview_rebases_absolute_urls_for_the_private_upstream():
    document = (
        '<link rel="stylesheet" href="http://fixture-relay:8080/build/app.css?v=1&amp;mode=light">'
        '<form action="https://fixture-relay:8080/submit">'
        '<img src="//fixture-relay:8080/image.png">'
        '<a href="http://fixture-relay:8081/unrelated">Elsewhere</a>'
        '<a href="https://fixture-relay:8080@example.invalid/file">External</a>'
    )
    preview = website._preview_html(document, "/preview/", "/", "fixture-relay:8080")
    assert 'href="/preview/build/app.css?v=1&amp;mode=light"' in preview
    assert 'action="/preview/submit"' in preview and 'src="/preview/image.png"' in preview
    assert 'href="http://fixture-relay:8081/unrelated"' in preview
    assert 'href="https://fixture-relay:8080@example.invalid/file"' in preview


def test_preview_scopes_turbopack_bootstrap_urls():
    document = (
        r'<head><script src="/_next/static/chunks/turbopack-fixture.js"></script></head>'
        r'<script>self.__next_f.push([1,"4:I[0,[\"/_next/static/chunks/fixture.js\"],\"default\"]\n"])</script>'
        r'<script>const example = "/_next/static/chunks/reference.js";</script>'
    )
    preview = website._preview_html(document, "/preview/", "/")
    assert 'const nextChunks="/_next/";' in preview
    assert 'src="/preview/_next/static/chunks/turbopack-fixture.js"' in preview
    assert r'\"/preview/_next/static/chunks/fixture.js\"' in preview
    assert 'const example = "/_next/static/chunks/reference.js";' in preview


def test_preview_rebases_flight_assets_without_changing_length_framed_rows():
    binary = b'other data\nf:"/_next/static/chunks/literal.js"\n'
    framed = b"3:T" + format(len(binary), "x").encode("ascii") + b"," + binary
    content = (
        b'1:"/_next/static/chunks/entry.js"\n'
        b'2:I[0,["/_next/static/chunks/import.js"],"default"]\n'
        + framed
        + b'4:[["$","script",null,{"src":"/_next/static/chunks/lazy.js","label":"/_next/static/literal"}]]\n'
    )
    result = website._rewrite_next_flight(content, "/preview/")
    assert result == (
        b'1:"/preview/_next/static/chunks/entry.js"\n'
        b'2:I[0,["/preview/_next/static/chunks/import.js"],"default"]\n'
        + framed
        + b'4:[["$","script",null,{"src":"/preview/_next/static/chunks/lazy.js","label":"/_next/static/literal"}]]\n'
    )
    assert website._rewrite_next_flight(result, "/preview/") == result
    malformed = b'1:"/_next/static/chunks/entry.js"\n2:Tff,short'
    assert website._rewrite_next_flight(malformed, "/preview/") == malformed


def test_preview_redirects_next_location_writes_without_editing_literals():
    prefix = (
        b'const text = "window.location.href=literal";\n'
        b'const template = `window.location.href=text`;\n'
        b'const expression = /window.location.href=literal/;\n'
        b'// window.location.href=comment\n'
        b'object.window.location.href="/other";\n'
        b'if (window.location.href==="/already") {};\n'
    )
    direct = b'window.location.href=(useElsewhere,"/login");'
    result = website._rewrite_next_navigation(prefix + direct)
    assert result == prefix + b'window.__autoyouPreviewRedirect.href=(useElsewhere,"/login");'
    assert website._rewrite_next_navigation(result) == result


def test_source_edits_are_packaged_once_and_preserve_line_endings(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    script = project / "app.py"
    original = b'from older_library import feature\r\nprint(feature())\r\n'
    script.write_bytes(original)
    actions = [{"path": "app.py", "before": "from older_library import feature",
                "after": "from newer_library import feature\n# Updated import"}]
    plan = BuildPlan.parse({"stack": "python", "mode": "cli", "run": ["python", "app.py"], "edits": actions}, project)
    archive = tmp_path / "build.tar"
    source.project_tar(project, archive, replacements=edited_files(project, plan.edits))
    with tarfile.open(archive) as package:
        assert package.getnames().count("work/app.py") == 1
        member = package.getmember("work/app.py")
        assert member.uid == member.gid == 1000
        assert package.extractfile(member).read() == (
            b'from newer_library import feature\r\n# Updated import\r\nprint(feature())\r\n'
        )
    assert BuildPlan.parse(plan.to_dict(), project) == plan
    assert script.read_bytes() == original


@pytest.mark.parametrize("path", ["../app.py", "/app.py", ".env", ".git/config.json", "node_modules/lib/app.js"])
def test_source_edits_reject_paths_outside_project_source(tmp_path, path):
    with pytest.raises(source.BuildError):
        BuildPlan.parse({"stack": "python", "mode": "cli", "run": ["python", "app.py"],
                         "edits": [{"path": path, "before": "old", "after": "new"}]}, tmp_path)


@pytest.mark.parametrize("before", ["aba", "missing"])
def test_source_edits_require_an_unambiguous_text_match(tmp_path, before):
    script = tmp_path / "app.py"
    script.write_text("# abababa\n", encoding="ascii")
    with pytest.raises(source.BuildError, match="occur exactly once"):
        BuildPlan.parse({"stack": "python", "mode": "cli", "run": ["python", "app.py"],
                         "edits": [{"path": "app.py", "before": before, "after": "new"}]}, tmp_path)
    assert script.read_text(encoding="ascii") == "# abababa\n"


def test_source_edits_keep_used_python_imports_bound(tmp_path):
    script = tmp_path / "app.py"
    script.write_bytes(b"from older_library import display\n\ndef greet():\n    return display('fixture')\n")
    base = {"stack": "python", "mode": "web", "run": ["python", "app.py"]}
    remove = {"path": "app.py", "before": "from older_library import display\n", "after": ""}
    with pytest.raises(source.BuildError, match="still uses display"):
        BuildPlan.parse({**base, "edits": [remove]}, tmp_path)
    replace = {**remove, "after": "from newer_library import display\n"}
    plan = BuildPlan.parse({**base, "edits": [replace]}, tmp_path)
    assert b"from newer_library import display\n" in edited_files(tmp_path, plan.edits)["app.py"]


def test_docker_jobs_use_the_mounted_user_data_directory(tmp_path, monkeypatch):
    monkeypatch.setenv(PREVIEW_NETWORK_ENV, "autoyou_fixture_app_builder_preview")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "volume"))
    monkeypatch.setenv("AUTOYOU_TEST_ROOT", str(tmp_path / "test"))
    monkeypatch.delenv("AUTOYOU_RUNTIME_ROOT", raising=False)
    monkeypatch.setattr(platform_runtime, "get_platform", lambda: "linux")
    assert builds.builds_root() == tmp_path / "test" / "AutoYou" / "app_builder"
    monkeypatch.delenv("AUTOYOU_TEST_ROOT")
    assert builds.builds_root() == tmp_path / "volume" / "AutoYou" / "app_builder"


def test_readme_published_app_uses_container_port_and_private_data(tmp_path):
    (tmp_path / "README.md").write_text(
        "# Example notes\n\n## Quick start\n\n"
        "    docker run -d --name synthetic-notes \\\n"
        "      -p 8090:80 -v ~/.synthetic-notes:/var/opt/notes \\\n"
        "      -e NOTES_THEME=light ghcr.io/example/notes:stable serve\n",
        encoding="utf-8",
    )
    plan = detect_plan(tmp_path)
    assert plan and plan.stack == "container" and plan.port == 80 and not plan.auto_port
    assert plan.container == ContainerPlan("ghcr.io/example/notes:stable", ["/var/opt/notes"], {"NOTES_THEME": "light"}, command=["serve"])
    assert BuildPlan.parse(plan.to_dict(), tmp_path) == BuildPlan.parse(plan.to_dict())


def test_compose_uses_published_app_with_private_named_volumes(tmp_path):
    (tmp_path / "compose.yaml").write_text(
        """services:
  notes:
    image: example/notes:stable
    ports:
      - target: 8080
        published: 8443
    volumes:
      - journal:/var/opt/journal
      - ./data:/var/opt/notes
    environment:
      SITE_TITLE: Synthetic notes
      DEBUG: false
    user: '1200:1201'
    command: [serve, '--no-telemetry']
  demo:
    profiles: [demo]
    build: ./demo
volumes:
  journal:
""", encoding="utf-8",
    )
    plan = detect_plan(tmp_path)
    assert plan and plan.port == 8080
    assert plan.container == ContainerPlan("docker.io/example/notes:stable", ["/var/opt/journal", "/var/opt/notes"],
                                           {"SITE_TITLE": "Synthetic notes", "DEBUG": "false"}, "1200:1201", ["serve", "--no-telemetry"])
    (tmp_path / "data").mkdir()
    assert detect_plan(tmp_path) is None


PUBLISHED_COMPOSE = """
services:
  app:
    image: ghcr.io/example/notes:stable
    ports: ["9090:3000"]
    depends_on:
      db: {condition: service_healthy}
      cache: {condition: service_started}
    healthcheck:
      test: ["CMD-SHELL", "curl -fsS http://localhost:3000/api/health"]
    environment:
      DATABASE_URL: postgresql://fixture:synthetic-default@db:5432/notes?schema=public
      REDIS_URL: redis://cache:6379/2
      APP_SECRET: ${APP_SECRET:?Set a secret}
      TWO_FACTOR_ENCRYPTION_KEY: replace-me-with-a-64-character-hex-string
      LOG_LEVEL: ${LOG_LEVEL:-info}
  db:
    image: postgres:15-alpine
    volumes: ["pg-data:/var/lib/postgresql/data"]
    environment:
      POSTGRES_USER: fixture
      POSTGRES_DB: notes
      POSTGRES_PASSWORD: synthetic-default
  cache:
    image: redis:7-alpine
    volumes: ["cache-data:/data"]
volumes:
  pg-data:
  cache-data:
"""


def test_compose_published_app_manages_database_cache_and_secrets(tmp_path):
    (tmp_path / "compose.yaml").write_text(PUBLISHED_COMPOSE, encoding="utf-8")
    plan = detect_plan(tmp_path)
    assert plan and plan.stack == "container" and plan.port == 3000
    assert plan.health_path == "/api/health"
    assert plan.services == [CompanionService("postgres", "db", "15", "notes", "fixture"),
                             CompanionService("redis", "cache", "7")]
    assert plan.container.generate_secrets == ["APP_SECRET", "TWO_FACTOR_ENCRYPTION_KEY"]
    assert plan.container.environment == {
        "DATABASE_URL": "postgresql://db:5432/notes?schema=public", "REDIS_URL": "redis://cache:6379/2", "LOG_LEVEL": "info",
    }
    assert "synthetic-default" not in json.dumps(plan.to_dict())
    restored = BuildPlan.parse(plan.to_dict(), tmp_path)
    assert (restored.container, restored.services, restored.health_path) == (plan.container, plan.services, plan.health_path)
    postgres, redis = plan.services
    env = published_app_environment(plan.container.environment,
                                    {**postgres.app_environment("synthetic-db"), **redis.app_environment("synthetic-redis")})
    assert env["DATABASE_URL"] == "postgresql://fixture:synthetic-db@db:5432/notes?schema=public&sslmode=disable"
    assert env["REDIS_URL"] == "redis://:synthetic-redis@cache:6379/2"
    assert "APP_SECRET" not in env


def test_compose_published_app_reads_only_project_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_SECRET", "synthetic-host-secret")
    monkeypatch.setenv("LOG_LEVEL", "error")
    file = tmp_path / "compose.yaml"
    file.write_text(PUBLISHED_COMPOSE.replace("POSTGRES_DB: notes", "POSTGRES_DB: ${PROJECT_DB}"), encoding="utf-8")
    (tmp_path / ".env").write_text("APP_SECRET=synthetic-project-secret\nPROJECT_DB=notes\n", encoding="utf-8")
    plan = detect_plan(tmp_path)
    assert plan and plan.services[0].database == "notes"
    assert plan.container.environment["LOG_LEVEL"] == "info"
    assert plan.container.environment["APP_SECRET"] == "synthetic-project-secret"
    assert plan.container.generate_secrets == ["TWO_FACTOR_ENCRYPTION_KEY"]


@pytest.mark.parametrize(("old", "new"), [
    ("pg-data:/var/lib/postgresql/data", "/var/run/docker.sock:/var/lib/postgresql/data"),
    ("cache: {condition: service_started}", "other: {condition: service_started}"),
    ("image: redis:7-alpine", "image: example/background:stable"),
    ("db:5432/notes?schema=public", "db:5432/notes?host=example.test"),
    ("db:5432/notes?schema=public", "external.example.test:5432/notes?schema=public"),
])
def test_compose_published_app_requires_private_supported_services(tmp_path, old, new):
    (tmp_path / "compose.yaml").write_text(PUBLISHED_COMPOSE.replace(old, new), encoding="utf-8")
    assert detect_plan(tmp_path) is None


def test_published_compose_secrets_survive_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOYOU_TEST_ROOT", str(tmp_path))
    names = ["APP_SECRET", "TWO_FACTOR_ENCRYPTION_KEY"]
    with pytest.raises(source.BuildError, match="needs its original secrets"):
        published_app_secrets(tmp_path, names, restoring=True)
    secrets = published_app_secrets(tmp_path, names, restoring=False)
    assert set(secrets) == set(names)
    assert len(set(secrets.values())) == 2 and all(re.fullmatch(r"[a-f0-9]{64}", value) for value in secrets.values())
    assert published_app_secrets(tmp_path, names, restoring=True) == secrets


@pytest.mark.parametrize("arguments", [
    "--privileged -p 8000:8000 example/notes:stable",
    "-p 8000:8000 -v /var/run/docker.sock:/var/run/docker.sock example/notes:stable",
    "-p 8000:8000 -v ./data:/etc example/notes:stable",
    "-p 8000:8000 --env AUTOYOU_SECRET example/notes:stable",
    "-p 8000:8000 --user 0:0 example/notes:stable",
    "-p 8000:8000 local.example.test/team/notes:stable",
    "-p 8000:8000 -p 9000:9000 example/notes:stable",
])
def test_published_container_ignores_unsupported_docker_run_commands(tmp_path, arguments):
    (tmp_path / "README.md").write_text(f"# Example notes\n\n    docker run {arguments}\n", encoding="utf-8")
    assert detect_plan(tmp_path) is None


def test_published_image_pull_and_restore_use_anonymous_digest(monkeypatch):
    runner = object.__new__(DockerRunner)
    runner.cli = ["docker", "--context", "default"]
    runner.transport = "unix:///var/run/docker.sock"
    runner.wsl_windows_cli = False
    reference = "docker.io/example/notes:stable"
    digest = "sha256:" + "1" * 64
    pinned = "docker.io/example/notes@" + digest
    image_id = "sha256:" + "2" * 64
    calls, available = [], set()

    def pull(argv, *, timeout, env):
        assert argv[:4] == ["docker", "--host", runner.transport, "--config"]
        assert json.loads((Path(argv[4]) / "config.json").read_text()) == {"auths": {"example.invalid": {}}}
        assert argv[5:7] == ["image", "pull"] and env == {"DOCKER_AUTH_CONFIG": "{}"}
        calls.append(argv[7])
        available.add(pinned)
        return 0, f"Digest: {digest}\nStatus: Downloaded newer image"

    def inspect(kind, target, template):
        assert kind == "image" and target == pinned
        if target in available:
            return json.dumps({"id": image_id, "os": "linux", "volumes": None, "user": "1000"})

    monkeypatch.setattr(runtime, "run_command", pull)
    monkeypatch.setattr(runner, "_inspect", inspect)
    metadata, selected = runner._published_image(reference, None)
    assert selected == pinned and metadata["id"] == image_id
    cache = {"container_reference": pinned, "container_image": image_id}
    assert runner._published_image(reference, cache) == (metadata, pinned)
    assert calls == [reference]
    available.clear()
    assert runner._published_image(reference, cache) == (metadata, pinned)
    assert calls == [reference, pinned]
    with pytest.raises(source.BuildError, match="expected Linux image"):
        runner._published_image(reference, {**cache, "container_image": digest})


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
def test_published_app_restores_private_volumes_and_exact_image(tmp_path, monkeypatch):
    project = tmp_path / "published-app"
    project.mkdir()
    (project / "README.md").write_text(
        "# Synthetic server\n\n"
        "    docker run -d -p 8080:8000 -v content:/var/opt/content -v logs:/var/opt/logs "
        "python:3.12-slim-bookworm python -m http.server 8000 --bind 0.0.0.0 --directory /var/opt/content\n",
        encoding="ascii",
    )
    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        response = client.post("/api/builds", json={"kind": "folder", "source": str(project)})
        assert response.status_code == 202
        job_id = response.json()["id"]
        path = f"/api/builds/{job_id}"
        runner = DockerRunner(job_id)
        try:
            job = wait_ready(client, path, seconds=120)
            assert job["model_calls"] == 0
            cache = manager.read(job_id)["prepared_build"]
            assert cache["container_reference"].startswith("docker.io/library/python@sha256:")
            isolation = runner.docker("container", "inspect", "--format",
                                      "{{.Config.User}} {{.HostConfig.Privileged}} {{json .HostConfig.PortBindings}}", runner.name)
            owner, privileged, ports = isolation.split(maxsplit=2)
            assert owner == "1000:1000" and privileged == "false" and not json.loads(ports)
            runner.docker("exec", runner.name, "python", "-c",
                          "from pathlib import Path; Path('/var/opt/content/index.html').write_text('<h1>Synthetic saved page</h1>')")

            def check_preview():
                launch = client.get(job["launch_path"].removeprefix(website.BASE.rstrip("/")))
                preview = re.search(r'<iframe[^>]+src="([^"]+)"', launch.text)[1].removeprefix(website.BASE.rstrip("/"))
                assert "Synthetic saved page" in client.get(preview).text
                assert client.get(preview, headers=SHARED_REMOTE).status_code == 404

            check_preview()
            runner.clean()
            with monkeypatch.context() as offline:
                offline.setattr(DockerRunner, "_pull_public_image", lambda *_: pytest.fail("Restore must use the local digest"))
                assert client.post(path + "/restart").status_code == 202
                job = wait_ready(client, path)
            assert manager.read(job_id)["prepared_build"] == cache
            assert job["model_calls"] == 0 and client.get(path + "/verify").json() == {"ready": True}
            check_preview()
        finally:
            assert client.delete(path).status_code == 200
        assert runner._inspect("volume", runner.data_volume, "{{.Name}}") is None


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


def compose_frontend_files(*, strip_api=True):
    upstream = "/" if strip_api else ""
    return {
        "README.md": "# Example full-stack app\n\nStart the frontend and API with Docker Compose.\n",
        "compose.yaml": """services:
  frontend:
    build: ./frontend
    ports:
      - "8081:80"
    depends_on:
      - api
  api:
    build: ./backend
    expose:
      - "8000"
""",
        "frontend/Dockerfile": """FROM node:22-bookworm-slim AS build
WORKDIR /app
COPY package.json ./
RUN npm install
COPY . .
RUN npm run build
FROM nginx:alpine
COPY --from=build /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
""",
        "frontend/nginx.conf": f"""server {{
    listen 80;
    root /usr/share/nginx/html;
    index index.html;
    location / {{
        try_files $uri $uri/ /index.html;
    }}
    location /api/ {{
        proxy_pass http://api:8000{upstream};
        proxy_set_header Host $host;
    }}
}}
""",
        "frontend/package.json": '{"name":"compose-fixture","scripts":{"build":"node build.cjs"},"dependencies":{"is-number":"7.0.0"}}',
        "frontend/build.cjs": """const fs = require('node:fs');
if (!require('is-number')(3)) throw new Error('Frontend package missing');
fs.mkdirSync('dist/assets', {recursive: true});
fs.writeFileSync('dist/index.html', '<main>Compose frontend</main><script src="/assets/client.js"></script>');
fs.writeFileSync('dist/assets/client.js', 'fetch("/api/state").then(r => r.json()).then(x => document.body.dataset.count = x.count);');
""",
        "backend/Dockerfile": """FROM python:3.12-slim-bookworm
WORKDIR /app
COPY . .
EXPOSE 8000
CMD ["python", "server.py"]
""",
        "backend/server.py": """from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json, os
from pathlib import Path
from urllib.parse import urlsplit

state = Path(os.environ["DATA_DIR"]) / "count"

class Handler(BaseHTTPRequestHandler):
    def respond(self, *, increment=False):
        path = urlsplit(self.path).path
        if path not in {"/", "/state", "/api/", "/api/state"}:
            self.send_error(404)
            return
        count = int(state.read_text()) if state.exists() else 0
        if increment:
            count += 1
            state.write_text(str(count))
        body = json.dumps({"count": count, "path": path}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.respond()

    def do_POST(self):
        self.respond(increment=True)

ThreadingHTTPServer(("127.0.0.1", int(os.environ["PORT"])), Handler).serve_forever()
""",
    }


def write_compose_frontend(tmp_path, *, strip_api=True):
    for name, content in compose_frontend_files(strip_api=strip_api).items():
        destination = tmp_path / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(content, encoding="ascii")


@pytest.mark.parametrize("strip_api", [True, False])
def test_compose_plans_a_frontend_and_private_api(tmp_path, strip_api):
    write_compose_frontend(tmp_path, strip_api=strip_api)
    plan = detect_plan(tmp_path)
    assert (plan.stack, plan.mode, plan.workdir, plan.port) == ("python", "web", "backend", 8000)
    frontend = plan.frontend
    assert (frontend.workdir, frontend.directory, frontend.api_prefix) == ("frontend", "dist", "/api/")
    assert frontend.strip_prefix is strip_api
    assert frontend.build == ["npm", "run", "build"]
    assert BuildPlan.parse(plan.to_dict(), tmp_path).frontend == frontend


def test_compose_frontend_cannot_proxy_an_undeclared_service(tmp_path):
    write_compose_frontend(tmp_path)
    config = tmp_path / "frontend/nginx.conf"
    config.write_text(config.read_text().replace("http://api:8000/", "http://other:8000/"))
    assert detect_plan(tmp_path) is None


def test_fastapi_full_stack_plan_builds_the_selected_workspace_and_runs_setup(tmp_path):
    files = {
        "package.json": '{"workspaces":["frontend","packages/*"]}',
        "pyproject.toml": '[tool.uv.workspace]\nmembers = ["backend"]',
        "uv.lock": "version = 1",
        "bun.lock": "{}",
        "backend/pyproject.toml": ('[project]\nname = "fixture-api"\nrequires-python = ">=3.14"\n'
                                   '[tool.fastapi]\nentrypoint = "app.main:app"\n'),
        "backend/Dockerfile": "FROM oven/bun:1 AS frontend-build\nFROM python:3.14\n",
        "backend/app/main.py": 'app.frontend("/", directory=FRONTEND_DIR)',
        "backend/app/core/config.py": ("class Settings:\n    SECRET_KEY: str\n    PROJECT_NAME: str\n"
                                       "    FIRST_SUPERUSER: str\n    FIRST_SUPERUSER_PASSWORD: str\n    DATABASE_URL: str"),
        "backend/scripts/prestart.sh": "alembic upgrade head\npython app/initial_data.py\n",
        "frontend/package.json": '{"name":"fixture-web","scripts":{"build":"vite build"}}',
        "frontend/src/main.tsx": "const router = createRouter({ routeTree })",
        "frontend/vite.config.ts": 'export default defineConfig({build: {outDir: "../backend/app/frontend"}})',
        "compose.yaml": """services:
  db:
    image: postgres:18
  backend:
    build:
      context: .
      dockerfile: backend/Dockerfile
    depends_on:
      - db
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8000/api/health/"]
""",
    }
    for name, contents in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="ascii")
    plan = detect_plan(tmp_path)
    assert (plan.framework, plan.runtime_version, plan.health_path) == ("fastapi-project", "3.14", "/api/health/")
    assert plan.install == ["uv", "sync", "--locked", "--no-dev", "--package", "fixture-api"]
    assert plan.setup == [["python", "-m", "alembic", "upgrade", "head"], ["python", "-m", "app.initial_data"]]
    assert [(item.kind, item.version) for item in plan.services] == [("postgres", "18")]
    assert plan.frontend.install == ["bun", "install", "--frozen-lockfile", "--filter", "fixture-web"]
    assert plan.frontend.target_directory == "backend/app/frontend"
    assert BuildPlan.parse(plan.to_dict(), tmp_path) == plan


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
@pytest.mark.parametrize("strip_api", [True, False])
def test_compose_frontend_serves_its_api_and_restores_both_parts(tmp_path, monkeypatch, strip_api):
    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    files = compose_frontend_files(strip_api=strip_api)
    if not strip_api:
        files["frontend/Dockerfile"] = files["frontend/Dockerfile"].replace("RUN npm install", "RUN npm ci")
        files["backend/server.py"] = files["backend/server.py"].replace('"/api/"', '"/api/healthz"')
    data = folder_upload({f"Compose demo/{name}": value.encode("ascii") for name, value in files.items()})
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        created = client.post("/api/builds", json={"kind": "upload", "source": "Compose demo", "size": len(data)})
        assert created.status_code == 202, created.text
        job_id = created.json()["id"]
        status = f"/api/builds/{job_id}"
        runner = DockerRunner(job_id)

        def preview_root(launch):
            page = client.get(launch)
            assert page.status_code == 200
            return re.search(r'<iframe[^>]+src="([^"]+)"', page.text)[1].removeprefix("/agent/app_builder_agent")

        try:
            assert client.put(status + "/upload?offset=0", content=data).status_code == 200
            assert client.post(status + "/finish").status_code == 202
            job = wait_ready(client, status, seconds=220)
            assert job["model_calls"] == 0
            launch = job["launch_path"].removeprefix("/agent/app_builder_agent")
            preview = preview_root(launch)
            assert "<main>Compose frontend</main>" in client.get(preview).text
            assert "<main>Compose frontend</main>" in client.get(preview + "dashboard").text
            assert 'fetch("/api/state")' in client.get(preview + "assets/client.js").text
            expected_path = "/state" if strip_api else "/api/state"
            assert client.post(preview + "api/state").json() == {"count": 1, "path": expected_path}
            assert runner.docker("port", runner.name) == ""
            assert runner.docker("port", runner.frontend_name) == ""
            record = manager.read(job_id)
            assert record["runtime_health_path"] == ("/api/" if strip_api else "/api/healthz")
            assert record["plan"]["frontend"]["install"][:2] == ["npm", "install"]
            cache = record["prepared_build"]
            assert cache["archive"] and cache["frontend"]
            assert client.get(status + "/verify").json()["ready"] is True
            runner.docker("stop", "--time", "3", runner.name, timeout=25)

            def fail_prepare(*_args, **_kwargs):
                raise AssertionError("The saved frontend and backend should restart without a rebuild")

            monkeypatch.setattr(DockerRunner, "prepare", fail_prepare)
            assert client.get(launch, follow_redirects=False).status_code == 303
            wait_ready(client, status, seconds=95)
            restored = preview_root(launch)
            assert restored != preview
            assert "<main>Compose frontend</main>" in client.get(restored).text
            assert client.get(restored + "api/state").json() == {"count": 1, "path": expected_path}
        finally:
            runner.clean(remove_data=True)


@pytest.mark.parametrize(("requirement", "version"), [
    ("^8.2", "8.4"),
    ("~8.3.0", "8.3"),
    (">=8.2 <8.4", "8.3"),
    ("8.2.* || ^8.5", "8.5"),
    ("8.4.28", "8.4.28"),
])
def test_composer_web_plan_uses_php_constraints(tmp_path, requirement, version):
    (tmp_path / "composer.json").write_text(json.dumps({"require": {"php": requirement}}), encoding="ascii")
    (tmp_path / "public").mkdir()
    (tmp_path / "public/index.php").write_text("<?php echo 'Example';", encoding="ascii")
    plan = detect_plan(tmp_path)
    assert (plan.stack, plan.mode, plan.directory, plan.runtime_version) == ("php", "web", "public", version)
    assert plan.install[:2] == ["composer", "install"] and "--no-dev" in plan.install
    assert plan.run == list(PHP_RUN) and not plan.auto_port
    with pytest.raises(source.BuildError, match="managed Apache"):
        BuildPlan.parse({**plan.to_dict(), "run": ["apache2", "-f", "/work/apache.conf"]}, tmp_path)


def test_php_composer_bin_uses_cli_interface(tmp_path):
    (tmp_path / "composer.json").write_text('{"bin":["bin/check.php"]}', encoding="ascii")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/check.php").write_text("#!/usr/bin/env php\n<?php echo 'Example';", encoding="ascii")
    plan = detect_plan(tmp_path)
    assert (plan.stack, plan.mode, plan.run) == ("php", "cli", ["php", "bin/check.php"])
    assert BuildPlan.parse(plan.to_dict(), tmp_path).mode == "cli"


def laravel_project_files():
    return {
        "README.md": "# Synthetic site\n\nInstall with Composer and run the Laravel migrations.\n",
        "composer.json": json.dumps({
            "name": "fixture/laravel-site",
            "require": {"php": "^8.4", "laravel/framework": "^13.0"},
        }),
        "package.json": '{"scripts":{"build":"node assets.cjs"},"dependencies":{"is-number":"7.0.0"}}',
        "assets.cjs": """const fs = require('node:fs');
if (!require('is-number')(7)) throw new Error('npm dependency was not installed');
fs.mkdirSync('public/build', {recursive: true});
fs.writeFileSync('public/build/theme.css', 'main { color: seagreen; }');
""",
        "artisan": """<?php
require __DIR__.'/vendor/autoload.php';
$app = require __DIR__.'/bootstrap/app.php';
exit($app->handleCommand(new Symfony\\Component\\Console\\Input\\ArgvInput));
""",
        "bootstrap/app.php": """<?php
use Illuminate\\Foundation\\Application;
return Application::configure(basePath: dirname(__DIR__))
    ->withRouting(web: __DIR__.'/../routes/web.php', health: '/up')
    ->withMiddleware()
    ->withExceptions()
    ->create();
""",
        "config/app.php": """<?php
return ['key' => env('APP_KEY'), 'cipher' => 'AES-256-CBC', 'env' => env('APP_ENV')];
""",
        "config/session.php": "<?php return ['driver' => 'array'];",
        "database/migrations/2026_01_01_000000_create_fixture_state.php": """<?php
use Illuminate\\Database\\Migrations\\Migration;
use Illuminate\\Database\\Schema\\Blueprint;
use Illuminate\\Support\\Facades\\DB;
use Illuminate\\Support\\Facades\\Schema;
return new class extends Migration {
    public function up(): void {
        Schema::create('fixture_state', function (Blueprint $table) {
            $table->id();
            $table->text('secret')->nullable();
        });
        DB::table('fixture_state')->insert(['id' => 1]);
    }
};
""",
        "public/index.php": """<?php
require dirname(__DIR__).'/vendor/autoload.php';
$app = require dirname(__DIR__).'/bootstrap/app.php';
$app->handleRequest(Illuminate\\Http\\Request::capture());
""",
        "public/auth.json": '{"fixture":"access must be denied"}',
        "routes/web.php": """<?php
use Illuminate\\Support\\Facades\\Crypt;
use Illuminate\\Support\\Facades\\DB;
use Illuminate\\Support\\Facades\\Route;
Route::get('/', fn () => '<link rel="stylesheet" href="'.asset('build/theme.css').'"><main>Laravel fixture</main>');
Route::get('/state', function () {
    $secret = DB::table('fixture_state')->value('secret');
    return [
        'value' => $secret === null ? null : Crypt::decryptString($secret),
        'driver' => DB::connection()->getDriverName(),
        'environment' => app()->environment(),
    ];
});
Route::get('/remember', function () {
    DB::table('fixture_state')->where('id', 1)->update(['secret' => Crypt::encryptString('saved')]);
    return ['saved' => true];
});
""",
    }


def test_laravel_plan_keeps_php_server_with_frontend_assets(tmp_path):
    for name, value in laravel_project_files().items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="ascii")
    plan = detect_plan(tmp_path)
    assert plan.framework == "laravel" and "storage" in plan.data_dirs
    assert plan.health_path == "/up" and plan.php_node_assets and plan.image.endswith("-node22")
    assert plan.setup == [["php", "artisan", "migrate", "--force", "--no-interaction"]]
    signature = "base64:" + base64.b64encode(bytes(32)).decode("ascii")
    assert signature not in builds._safe_diagnostic(f"PHP error with key {signature}")


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
def test_laravel_upload_serves_php_assets_and_restores_database(tmp_path, monkeypatch):
    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    data = folder_upload({f"synthetic-laravel/{name}": value.encode("ascii") for name, value in laravel_project_files().items()})
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        created = client.post("/api/builds", json={"kind": "upload", "source": "Synthetic Laravel", "size": len(data)})
        assert created.status_code == 202, created.text
        job_id = created.json()["id"]
        status = f"/api/builds/{job_id}"
        runner = DockerRunner(job_id)

        def preview_root(launch):
            page = client.get(launch)
            assert page.status_code == 200
            return re.search(r'<iframe[^>]+src="([^"]+)"', page.text)[1].removeprefix("/agent/app_builder_agent")

        try:
            uploaded = client.put(status + "/upload?offset=0", content=data, headers={"Content-Type": "application/octet-stream"})
            assert uploaded.status_code == 200, uploaded.text
            finished = client.post(status + "/finish")
            assert finished.status_code == 202, finished.text
            job = wait_ready(client, status, seconds=560)
            assert job["model_calls"] == 0
            launch = job["launch_path"].removeprefix("/agent/app_builder_agent")
            preview = preview_root(launch)
            home = client.get(preview)
            if "<main>Laravel fixture</main>" not in home.text:
                details = runner.docker("exec", "--workdir", "/work", runner.name, "sh", "-c",
                                        "tail -c 5000 /tmp/autoyou-serve.log storage/logs/*.log")
                pytest.fail(builds._safe_diagnostic(details))
            assert home.status_code == 200 and "<main>Laravel fixture</main>" in home.text
            assert "<?php" not in home.text and "x-powered-by" not in home.headers
            assert f'href="/agent/app_builder_agent{preview}build/theme.css"' in home.text
            assert "seagreen" in client.get(preview + "build/theme.css").text
            assert client.get(preview + "auth.json").status_code == 403
            assert client.get(preview + "state").json() == {"value": None, "driver": "sqlite", "environment": "production"}
            assert client.get(preview + "remember").json() == {"saved": True}
            assert runner.docker("inspect", "--format", "{{.HostConfig.ReadonlyRootfs}} {{.Config.User}}", runner.name) == "true 1000:1000"
            assert runner.docker("port", runner.name) == ""
            prepared = manager.read(job_id)["prepared_build"]
            assert prepared
            runner.docker("stop", "--time", "3", runner.name, timeout=25)

            def fail_prepare(*_args, **_kwargs):
                raise AssertionError("The cached PHP app should restore without reinstalling dependencies")

            monkeypatch.setattr(DockerRunner, "prepare", fail_prepare)
            opened = client.get(launch, follow_redirects=False)
            assert opened.status_code == 303
            wait_ready(client, status, seconds=95)
            assert manager.read(job_id)["prepared_build"] == prepared
            assert client.get(preview_root(launch) + "state").json()["value"] == "saved"
        finally:
            runner.clean(remove_data=True)


@pytest.mark.parametrize("archive_name", ["../escape.html", "C:/escape.html", "safe/../escape.html", "safe/CON"])
def test_archive_rejects_unsafe_names(tmp_path, archive_name):
    path = tmp_path / "project.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(archive_name, "fixture")
    with pytest.raises(source.BuildError):
        source.extract_archive(path, tmp_path / "source")
    assert not (tmp_path / "escape.html").exists()


def test_archive_reports_when_the_download_is_not_an_archive(tmp_path):
    path = tmp_path / "download.bin"
    path.write_text("<!doctype html><h1>Sign in to download</h1>", encoding="utf-8")
    with pytest.raises(source.BuildError, match="Use a readable ZIP or TAR file"):
        source.extract_archive(path, tmp_path / "source")


@pytest.mark.parametrize("archive_type", ["zip", "tar"])
@pytest.mark.parametrize("target", ["../../.venv/cache/skill", "../../../.venv/cache/skill"])
def test_archive_ignores_generated_skill_links_inside_the_workspace(tmp_path, archive_type, target):
    path = tmp_path / f"project.{archive_type}"
    name = "project/.agents/skills/fixture"
    if archive_type == "zip":
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("project/README.md", "fixture")
            link = zipfile.ZipInfo(name)
            link.create_system = 3
            link.external_attr = 0o120777 << 16
            archive.writestr(link, target)
    else:
        with tarfile.open(path, "w") as archive:
            file = tarfile.TarInfo("project/README.md")
            file.size = 7
            archive.addfile(file, io.BytesIO(b"fixture"))
            link = tarfile.TarInfo(name)
            link.type = tarfile.SYMTYPE
            link.linkname = target
            archive.addfile(link)
    folder = tmp_path / "source"
    if target.startswith("../../../"):
        with pytest.raises(source.BuildError, match="link"):
            source.extract_archive(path, folder)
    else:
        source.extract_archive(path, folder)
        assert (folder / "project/README.md").read_text(encoding="ascii") == "fixture"
        assert not (folder / name).exists()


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
            await public_https.PublicResolver().resolve("repo.example", 443)

    asyncio.run(check())


@pytest.mark.asyncio
async def test_browser_assets_preserve_integrity_and_relative_stylesheet_dependencies(tmp_path, monkeypatch):
    js = "https://cdn.jsdelivr.net/npm/example@1.2.3/app.js"
    htmx_entry = "https://unpkg.com/htmx.org@1.9.5"
    htmx_script = htmx_entry + "/dist/htmx.min.js"
    css = "https://maxcdn.bootstrapcdn.com/bootstrap/3.3.4/css/bootstrap.min.css"
    font = "https://maxcdn.bootstrapcdn.com/bootstrap/3.3.4/fonts/fixture.woff2"
    extra = "https://code.jquery.com/jquery-3.7.1.min.js"
    css_bytes = b'@font-face { font-family: fixture; src: url("../fonts/fixture.woff2") }'
    assets = {js: b"window.fixture = true;", css: css_bytes, font: b"fixture font", extra: b"window.extra = true;",
              htmx_script: b"window.fixtureHtmx = true;"}
    calls = []

    async def download(_session, asset):
        calls.append(asset.url)
        return assets[asset.url]

    monkeypatch.setattr(browser_assets, "_download_asset", download)
    project = tmp_path / "source"
    project.mkdir()
    (project / "view.tmpl").write_text(f'<script src="{extra}"></script>', encoding="utf-8")
    document = (f'<link rel="stylesheet" href="{css}">\n'
                f'<ScRiPt\n SRC={js[6:]} integrity="sha256-fixture" crossorigin="anonymous"></ScRiPt>\n'
                f'<script src="{htmx_entry}" integrity="sha384-fixture" crossorigin="anonymous"></script>\n'
                f'<script>const markup = \'<script src="{js}">\';</script>\n'
                '<script src="https://unknown.example/app.js"></script>\n'
                '<a href="https://cdn.jsdelivr.net/npm/example@1.2.3/not-a-dependency.js">Link</a>')
    async def read_entry(_entry_url, _fingerprint):
        return document

    monkeypatch.setattr(browser_assets, "_read_entry_document", read_entry)
    (tmp_path / "relay.pem").write_text("fixture", encoding="utf-8")
    folder = tmp_path / browser_assets.ASSET_DIRECTORY
    folder.mkdir()
    (folder / "prepared").touch()
    await browser_assets.prepare_browser_assets(tmp_path, project, "https://127.0.0.1:12345/", "00" * 32)
    assert sorted(calls) == sorted(assets)
    prefix = "/app/preview/"
    rewritten = browser_assets.rewrite_browser_assets(document, prefix, folder)
    root = prefix + browser_assets.ASSET_ROUTE
    assert f'href="{root}/{css[8:]}"' in rewritten
    assert f'SRC="{root}/{js[8:]}" integrity="sha256-fixture" crossorigin="anonymous"' in rewritten
    assert f'src="{root}/{htmx_script[8:]}" integrity="sha384-fixture" crossorigin="anonymous"' in rewritten
    assert f'<script>const markup = \'<script src="{js}">\';</script>' in rewritten
    assert 'src="https://unknown.example/app.js"' in rewritten
    assert 'href="https://cdn.jsdelivr.net/npm/example@1.2.3/not-a-dependency.js"' in rewritten
    assert browser_assets.parse_asset(css).cached_file(folder).read_bytes() == css_bytes
    assert browser_assets.parse_asset(font).cached_file(folder).read_bytes() == assets[font]
    calls.clear()
    await browser_assets.prepare_browser_assets(tmp_path, project, "https://127.0.0.1:12345/", "00" * 32)
    assert calls == []


@pytest.mark.parametrize("address", [
    "http://cdn.jsdelivr.net/npm/app/app.js", "https://127.0.0.1/npm/app/app.js",
    "https://cdn.jsdelivr.net.example/npm/app/app.js", "https://cdn.jsdelivr.net@other.example/npm/app/app.js",
    "https://cdn.jsdelivr.net/npm/../app.js", "https://cdn.jsdelivr.net/npm/%2e%2e/app.js",
    "https://cdn.jsdelivr.net/npm/app.js?token=fixture", "https://cdn.jsdelivr.net/npm/app.js#fixture",
    "https://malsup.github.io/other.js", "https://cdn.jsdelivr.net/npm/app/index.html",
    "https://unpkg.com/htmx.org@latest", "https://unpkg.com/htmx.org@1.9.5?target=fixture",
    "https://unpkg.com/other@1.9.5",
])
def test_browser_asset_download_scope(address):
    assert browser_assets.parse_asset(address) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("location", "allowed"), [
    ("/docsify@5.1.0/lib/docsify.min.js", True),
    ("https://cdn.jsdelivr.net/npm/docsify@5.1.0/lib/docsify.min.js", False),
    ("/docsify@5.1.0/lib/themes/vue.css", False),
])
async def test_browser_assets_cache_versioned_cdn_redirects(tmp_path, monkeypatch, location, allowed):
    asset = "https://unpkg.com/docsify/lib/docsify.min.js"
    document = '<script src="//unpkg.com/docsify/lib/docsify.min.js"></script>'
    workspace = tmp_path / "workspace"
    project = tmp_path / "project"
    workspace.mkdir()
    project.mkdir()
    requests = []
    payload = b"window.fixtureReady = true;"

    @asynccontextmanager
    async def https(**_options):
        @asynccontextmanager
        async def get(url):
            requests.append(url)

            async def chunks(_size):
                yield payload

            if url == asset:
                yield public_https.Response(302, {"Location": location}, None, chunks)
            else:
                yield public_https.Response(200, {"Content-Type": "text/javascript"}, len(payload), chunks)

        yield get

    monkeypatch.setattr(browser_assets, "open_public_https", https)
    await browser_assets.prepare_browser_assets(workspace, project, entry_html=document)
    cache = workspace / browser_assets.ASSET_DIRECTORY
    rewritten = browser_assets.rewrite_browser_assets(document, "/preview/", cache)
    if allowed:
        assert requests == [asset, "https://unpkg.com" + location]
        assert browser_assets.parse_asset(asset).available_file(cache).read_bytes() == payload
        assert rewritten == '<script src="/preview/__autoyou_assets/unpkg.com/docsify/lib/docsify.min.js"></script>'
    else:
        assert requests == [asset]
        assert rewritten == document


@pytest.mark.parametrize(("url", "archive"), [
    ("https://github.com/example/.github/tree/feature%2Fui",
     "https://codeload.github.com/example/.github/zip/feature/ui"),
    ("https://github.com/example/demo/releases/tag/v1",
     "https://codeload.github.com/example/demo/zip/refs/tags/v1"),
    ("https://github.com/example/demo/commit/abcd123",
     "https://codeload.github.com/example/demo/zip/abcd123"),
    ("https://github.com/example/demo/archive/refs/heads/main.tar.gz",
     "https://codeload.github.com/example/demo/zip/refs/heads/main"),
    ("https://github.com/example/demo/archive/refs/tags/release%2Fui.zip",
     "https://codeload.github.com/example/demo/zip/refs/tags/release/ui"),
    ("https://api.github.com/repos/example/demo/tarball/feature%2Fui",
     "https://codeload.github.com/example/demo/zip/feature/ui"),
    ("https://api.github.com/repos/example/demo/zipball",
     "https://codeload.github.com/example/demo/zip/HEAD"),
    ("https://gitlab.com/group/subgroup/demo/-/tree/feature/ui?ref_type=heads",
     "https://gitlab.com/api/v4/projects/group%2Fsubgroup%2Fdemo/repository/archive.zip?sha=feature%2Fui&ref_type=heads"),
    ("https://gitlab.com/group/demo/-/releases/v1",
     "https://gitlab.com/api/v4/projects/group%2Fdemo/repository/archive.zip?sha=v1&ref_type=tags"),
    ("https://gitlab.com/group/demo/-/releases/feature%2Fdownloads%2Fv1",
     "https://gitlab.com/api/v4/projects/group%2Fdemo/repository/archive.zip?sha=feature%2Fdownloads%2Fv1&ref_type=tags"),
    ("https://gitlab.com/group/subgroup/demo/-/archive/release%2Fui/demo-release-ui.tar.bz2?ref_type=tags",
     "https://gitlab.com/api/v4/projects/group%2Fsubgroup%2Fdemo/repository/archive.zip?sha=release%2Fui&ref_type=tags"),
    ("https://gitlab.com/api/v4/projects/123/repository/archive.zip?sha=main",
     "https://gitlab.com/api/v4/projects/123/repository/archive.zip?sha=main"),
    ("https://archive.example/demo.tar.gz?signature=one%2Btwo",
     "https://archive.example/demo.tar.gz?signature=one%2Btwo"),
])
def test_project_url_retains_requested_version(url, archive):
    assert source.project_url(url)[0] == archive


@pytest.mark.parametrize(("url", "title"), [
    ("https://codeload.github.com/example/demo/zip/main", source.DEFAULT_PROJECT_TITLE),
    ("https://github.com/example/demo/archive/refs/heads/main.zip?signature=one%2Btwo", "main"),
    ("https://gitlab.com/group/demo/-/archive/main/demo-main.zip?signature=one%2Btwo", "demo-main"),
    ("https://gitlab.com/group/demo/-/releases/v1/downloads/bundle.zip", "bundle"),
    ("https://gitlab.com/group/demo/-/releases/permalink/latest/downloads/bundle", source.DEFAULT_PROJECT_TITLE),
])
def test_direct_archive_links_are_preserved(url, title):
    assert source.project_url(url) == (url, title)


@pytest.mark.parametrize("suffix", ["tree/%2e%2e/main", "tree/branch%0A", "commit/branch", "archive/refs/heads/%2e%2e/main.zip"])
def test_project_url_rejects_invalid_refs(suffix):
    with pytest.raises(source.BuildError, match="link"):
        source.project_url(f"https://github.com/example/demo/{suffix}")


def test_project_archive_candidates_keep_gitlab_ref_type_and_encoded_slashes():
    url = "https://gitlab.com/example/site/-/tree/release%2Fui/examples/Static%20Site?ref_type=tags"
    locations, title = source.project_archives(url)
    prefix = "https://gitlab.com/api/v4/projects/example%2Fsite/repository/archive.zip?sha="
    assert title == "site"
    assert locations == (
        (prefix + "release%2Fui%2Fexamples&ref_type=tags", "Static Site"),
        (prefix + "release%2Fui&ref_type=tags", "examples/Static Site"),
    )


@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize(("repo", "variable", "endpoint"), [
    ("https://github.com/example/demo/tree/feature/ui", source.GITHUB_TOKEN_ENV,
     "https://api.github.com/repos/example/demo/zipball/feature%2Fui"),
    ("https://gitlab.com/example/demo", source.GITLAB_TOKEN_ENV,
     "https://gitlab.com/api/v4/projects/example%2Fdemo/repository/archive.zip"),
    ("https://api.github.com.example/demo.zip", None, None),
])
def test_repository_credentials_stay_on_provider_archive_request(tmp_path, monkeypatch, repo, variable, endpoint, fallback):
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
            assert allow_redirects is False
            if fallback:
                assert not calls
                raise source.aiohttp.ClientConnectorError(None, OSError("Synthetic connection failure"))
            calls.append((str(url), dict(headers or {})))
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

    @asynccontextmanager
    async def curl_get(executable, url, headers, **_kwargs):
        assert executable == "fixture-curl.exe"
        calls.append((str(url), dict(headers or {})))
        response = Response(len(calls))
        yield public_https.Response(response.status, response.headers, response.content_length, response.iter_chunked)

    monkeypatch.setattr(source.aiohttp, "ClientSession", Session)
    monkeypatch.setattr(public_https, "_windows_curl", lambda: "fixture-curl.exe" if fallback else None)
    monkeypatch.setattr(public_https, "_curl_request", curl_get)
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


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [None, '{"operation":"download"}'])
async def test_windows_curl_pins_the_public_route_and_streams_the_binary_response(tmp_path, monkeypatch, data):
    original = asyncio.create_subprocess_exec
    input_file = tmp_path / "curl-input.txt"
    target = "https://archive.example/fixture.zip?signature=test%2Bvalue"
    payload = b"PK\x00\xfffixture"
    token = "test-private-token"
    monkeypatch.setenv(source.GITHUB_TOKEN_ENV, token)

    async def resolve(_self, host, port):
        assert (host, port) == ("archive.example", 443)
        return [{"host": "93.184.216.34"}, {"host": "2606:4700::1111"}]

    async def start(executable, *args, **kwargs):
        assert executable == "fixture-curl.exe"
        assert args[:3] == ("-q", "--config", "-")
        assert args[args.index("--connect-to") + 1] == "::autoyou-download.invalid:443"
        assert args[args.index("--resolve") + 1] == "autoyou-download.invalid:443:93.184.216.34,[2606:4700::1111]"
        assert args[args.index("--noproxy") + 1] == "*"
        assert "--path-as-is" in args
        assert "--location" not in args and all(token not in arg and target not in arg for arg in args)
        assert source.GITHUB_TOKEN_ENV not in kwargs["env"]
        wire = (b"HTTP/1.1 103 Early Hints\r\n\r\nHTTP/1.1 200 OK\r\nContent-Type: application/zip\r\n"
                + f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii") + payload)
        code = "import sys; from pathlib import Path; Path(sys.argv[1]).write_bytes(sys.stdin.buffer.read()); sys.stdout.buffer.write(bytes.fromhex(sys.argv[2]))"
        return await original(sys.executable, "-c", code, str(input_file), wire.hex(), **kwargs)

    monkeypatch.setattr(public_https.PublicResolver, "resolve", resolve)
    monkeypatch.setattr(public_https.asyncio, "create_subprocess_exec", start)
    async with public_https._curl_request(
        "fixture-curl.exe", URL(target, encoded=True), {"Authorization": f"Bearer {token}"},
        max_bytes=1024, seconds=5, data=data,
    ) as response:
        assert response.status == 200 and response.content_type == "application/zip"
        assert response.content_length == len(payload)
        assert b"".join([chunk async for chunk in response.chunks(4)]) == payload
    config = [f'url = "{target}"', f'header = "Authorization: Bearer {token}"']
    if data is not None:
        config.append(r'data-binary = "{\"operation\":\"download\"}"')
    assert input_file.read_text(encoding="ascii").splitlines() == config


@pytest.mark.asyncio
@pytest.mark.parametrize("wire", [b"", b"HTTP/1.1 200 OK\r\n\r\npartial"])
async def test_windows_curl_surfaces_a_size_limit(wire):
    stdout = asyncio.StreamReader()
    stdout.feed_data(wire)
    stdout.feed_eof()

    async def wait():
        return 63

    with pytest.raises(public_https.DownloadLimitError):
        response = await public_https._read_curl_response(SimpleNamespace(stdout=stdout, wait=wait))
        async for _ in response.chunks(16):
            pass


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    source.aiohttp.ClientSSLError(None, OSError("Synthetic TLS failure")),
    source.aiohttp.ClientConnectorError(None, public_https.PublicAddressError("Synthetic private address")),
    source.aiohttp.ClientConnectorError(None, PermissionError("Synthetic permission denial")),
])
async def test_windows_https_does_not_retry_certificate_or_policy_failures(monkeypatch, error):
    def reject(_session, *_args, **_kwargs):
        raise error

    def unexpected(*_args, **_kwargs):
        pytest.fail("Windows curl must only retry a connection failure")

    monkeypatch.setattr(public_https, "_windows_curl", lambda: "fixture-curl.exe")
    monkeypatch.setattr(public_https, "_curl_request", unexpected)
    monkeypatch.setattr(source.aiohttp.ClientSession, "get", reject)
    async with public_https.open_public_https(max_bytes=1024, seconds=5) as get:
        with pytest.raises(source.aiohttp.ClientConnectorError):
            async with get("https://archive.example/fixture.zip"):
                pytest.fail("The invalid connection must fail")


def test_plan_validation_and_stack_detection(tmp_path):
    (tmp_path / "package.json").write_text('{"scripts":{"build":"vite build"},"devDependencies":{"vite":"latest"}}')
    plan = detect_plan(tmp_path)
    assert (plan.stack, plan.mode, plan.directory) == ("node", "static", "dist")
    with pytest.raises(source.BuildError, match="container image"):
        BuildPlan.parse({"stack":"python", "mode":"web", "run":["sh", "-c", "echo fixture"]}, tmp_path)
    with pytest.raises(source.BuildError, match="file name"):
        BuildPlan.parse({"stack":"python", "mode":"static", "directory":"../other"}, tmp_path)


def test_dockerfile_only_project_uses_its_declared_start_and_port(tmp_path):
    (tmp_path / "worker").mkdir()
    (tmp_path / "requirements.txt").write_text("flask\n", encoding="ascii")
    (tmp_path / "Dockerfile").write_text(
        """FROM python:3.13-slim
WORKDIR /usr/src/app
ENV PORT=8111 PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY worker ./worker
EXPOSE 8111/tcp
ENTRYPOINT ["python", "-m"]
CMD ["worker"]
""",
        encoding="ascii",
    )

    plan = detect_plan(tmp_path)
    assert (plan.stack, plan.mode, plan.runtime_version, plan.port) == ("python", "web", "3.13", 8111)
    assert plan.install == ["python", "-m", "pip", "install", "--no-cache-dir", "-r", "requirements.txt"]
    assert plan.run == ["python", "-m", "worker"]
    assert plan.environment == {"PYTHONDONTWRITEBYTECODE": "1"}
    assert plan.auto_port


@pytest.mark.parametrize(("packages", "native"), [
    ("gcc pkg-config libpq-dev", True),
    ("gcc ffmpeg", False),
    ("gcc && echo fixture", False),
])
def test_dockerfile_native_packages_preserve_the_recognized_framework(tmp_path, packages, native):
    (tmp_path / "app.py").write_text("from flask import Flask\napp = Flask(__name__)\n", encoding="ascii")
    (tmp_path / "requirements.txt").write_text("Flask\npsycopg2\n", encoding="ascii")
    (tmp_path / "Dockerfile").write_text(f'''FROM python:3.13-slim-bookworm
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends {packages} && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY . .
RUN pip install -r requirements.txt
EXPOSE 8000
CMD ["gunicorn", "app:app"]
''', encoding="ascii")

    plan = detect_plan(tmp_path)
    assert plan.native_toolchain is native
    assert plan.image == ("python:3.13-bookworm" if native else "python:3.12-slim-bookworm")
    assert plan.run[:3] == ["python", "-m", "flask"]
    assert BuildPlan.parse(plan.to_dict(), tmp_path).image == plan.image


def test_native_toolchain_diagnostic_can_precede_the_displayed_error_tail(monkeypatch):
    output = "Error: pg_config executable not found.\n" + "Build output.\n" * 200
    engine = object.__new__(DockerRunner)
    engine.cli = ["docker"]
    monkeypatch.setattr(runtime, "run_command", lambda *_args, **_options: (1, output))

    with pytest.raises(runtime.DockerCommandError) as failure:
        engine.docker("exec", "fixture", "python", "-m", "pip", "install", "-r", "requirements.txt")
    assert len(str(failure.value)) == 2000
    assert not builds.NATIVE_TOOLCHAIN_ERROR.search(str(failure.value))
    assert builds.NATIVE_TOOLCHAIN_ERROR.search(failure.value.output)


def test_compose_selects_a_nested_dockerfile_and_a_private_dependency(tmp_path):
    backend = tmp_path / "backend"
    recipe = backend / "deploy"
    recipe.mkdir(parents=True)
    (backend / "package.json").write_text("{}", encoding="ascii")
    (recipe / "Dockerfile").write_text(
        """FROM node:22-bookworm-slim
WORKDIR /app
ENV NODE_ENV=production
COPY package*.json ./
RUN npm ci
COPY . .
RUN npm run build
EXPOSE 8000
CMD ["node", "index.js"]
""",
        encoding="ascii",
    )
    (tmp_path / "compose.yaml").write_text(
        """services:
  web:
    build:
      context: backend
      dockerfile: deploy/Dockerfile
    ports: ["80:7100/tcp"]
    depends_on: [cache]
    environment:
      REDIS_URL: ${REDIS_URL:-redis://:synthetic-project-password@cache:6379/3}
    entrypoint: ["node"]
    command: ["api/server.js"]
  cache:
    image: redis:7-alpine
""",
        encoding="ascii",
    )

    plan = detect_plan(tmp_path)
    assert (plan.stack, plan.workdir, plan.port, plan.runtime_version) == ("node", "backend", 7100, "22")
    assert plan.install == ["npm", "ci"]
    assert plan.build == ["npm", "run", "build"]
    assert plan.run == ["node", "api/server.js"]
    assert plan.environment == {"NODE_ENV": "production"}
    assert plan.services == [CompanionService("redis", "cache", "7", connection_url="redis://cache:6379/3")]
    assert "synthetic-project-password" not in json.dumps(plan.to_dict())
    restored = BuildPlan.parse(plan.to_dict(), tmp_path)
    assert restored.services[0].app_environment("synthetic-runtime-password")["REDIS_URL"] == (
        "redis://:synthetic-runtime-password@cache:6379/3"
    )


STATIC_DOCKER_RECIPE = """FROM node:22-bookworm-slim AS compile-site
WORKDIR /app
COPY package*.json ./
RUN npm ci
COPY . .
RUN npm run build
FROM nginx:1.28-alpine
COPY --from=compile-site /app/dist/public/ /usr/share/nginx/html/
EXPOSE 80/tcp
"""


@pytest.mark.parametrize("compose", [False, True])
def test_multistage_docker_recipe_selects_the_published_site(tmp_path, compose):
    project = tmp_path / "frontend" if compose else tmp_path
    project.mkdir(exist_ok=True)
    package = '{"scripts":{"build":"node build.js","start":"node dev.js"}}'
    (tmp_path / "package.json").write_text(package, encoding="ascii")
    (project / "package.json").write_text(package, encoding="ascii")
    recipe = STATIC_DOCKER_RECIPE
    if compose:
        recipe = recipe.replace("--from=compile-site", "--from=0")
        (tmp_path / "compose.yaml").write_text(
            'services:\n  frontend:\n    build: frontend\n    ports: ["8080:80"]\n', encoding="ascii",
        )
    (project / "Dockerfile").write_text(recipe, encoding="ascii")

    plan = detect_plan(tmp_path)
    assert (plan.stack, plan.mode, plan.directory, plan.runtime_version) == ("node", "static", "dist/public", "22")
    assert plan.workdir == ("frontend" if compose else ".")
    assert plan.install == ["npm", "ci"]
    assert plan.build == ["npm", "run", "build"]
    assert plan.run == []


@pytest.mark.parametrize("recipe", [
    STATIC_DOCKER_RECIPE.replace("--from=compile-site", "--from=unrelated"),
    STATIC_DOCKER_RECIPE.replace("/app/dist/public/", "/app/../private/"),
    STATIC_DOCKER_RECIPE + "COPY nginx.conf /etc/nginx/conf.d/default.conf\n",
    STATIC_DOCKER_RECIPE + 'ENTRYPOINT ["/usr/local/bin/custom-server"]\n',
])
def test_multistage_docker_recipe_defers_untranslated_runtime_settings(tmp_path, recipe):
    (tmp_path / "package.json").write_text('{"scripts":{"build":"node build.js"}}', encoding="ascii")
    (tmp_path / "Dockerfile").write_text(recipe, encoding="ascii")

    assert detect_plan(tmp_path) is None


@pytest.mark.parametrize("extra_instruction", [
    "RUN apt-get install -y --allow-unauthenticated libpq-dev",
    "RUN pip install flask && echo unexpected",
    "FROM python:3.13-slim",
    "COPY --from=builder /app ./",
    "COPY ../../source .",
    "COPY app .",
    "ENV DOCKER_HOST=tcp://docker.example:2375",
    'CMD ["sh", "-c", "python -m app"]',
])
def test_unsupported_docker_recipe_leaves_inference_to_the_existing_planners(tmp_path, extra_instruction):
    (tmp_path / "app").mkdir()
    (tmp_path / "Dockerfile").write_text(
        'FROM python:3.12-slim\nWORKDIR /app\nCOPY . .\nEXPOSE 8000\nCMD ["python", "-m", "app"]\n'
        + extra_instruction + "\n",
        encoding="ascii",
    )
    assert detect_plan(tmp_path) is None


@pytest.mark.parametrize("extra_field", [
    "privileged: true",
    "volumes: [/var/run/docker.sock:/var/run/docker.sock]",
    "network_mode: host",
    "depends_on: [external_service]",
])
def test_compose_recipe_rejects_runtime_requirements_it_cannot_preserve(tmp_path, extra_field):
    (tmp_path / "Dockerfile").write_text(
        'FROM python:3.12-slim\nWORKDIR /app\nCOPY . .\nEXPOSE 8000\nCMD ["python", "-m", "app"]\n',
        encoding="ascii",
    )
    (tmp_path / "compose.yaml").write_text(f"services:\n  web:\n    build: .\n    {extra_field}\n", encoding="ascii")
    assert detect_plan(tmp_path) is None


def test_build_plan_rejects_unapproved_environment_values():
    with pytest.raises(source.BuildError, match="unsupported app environment"):
        BuildPlan.parse({"stack": "node", "mode": "web", "run": ["node", "app.js"],
                         "environment": {"DOCKER_HOST": "tcp://docker.example:2375"}})


@pytest.mark.parametrize("url", [
    "redis://outside.example.test:6379/2", "redis://cache:7000/2", "redis://cache:6379/16",
    "postgresql://database/fixture_db?hostaddr=192.0.2.1",
])
def test_managed_service_plan_requires_a_local_connection_url(url):
    kind, name = ("redis", "cache") if url.startswith("redis:") else ("postgres", "database")
    with pytest.raises(source.BuildError, match="declared database or Redis service"):
        BuildPlan.parse({"stack": "node", "mode": "web", "run": ["node", "app.js"], "services": [
            {"kind": kind, "name": name, "database": "fixture_db" if kind == "postgres" else "autoyou",
             "connection_url": url},
        ]})


def test_python_plan_accepts_a_named_asgi_app_and_its_custom_schema_path(tmp_path):
    (tmp_path / "main.py").write_text(
        "from fastapi import FastAPI\napi: FastAPI = FastAPI(openapi_url='/schema/v1.json')\n", encoding="ascii",
    )
    plan = detect_plan(tmp_path)
    assert plan.run[:4] == ["python", "-m", "uvicorn", "main:api"]
    assert plan.openapi_path == "/schema/v1.json"
    assert BuildPlan.parse(plan.to_dict(), tmp_path).openapi_path == plan.openapi_path
    with pytest.raises(source.BuildError, match="local OpenAPI path"):
        BuildPlan.parse({**plan.to_dict(), "openapi_path": "https://example.test/schema.json"})


def test_python_plan_uses_the_documented_uvicorn_app_and_runtime(tmp_path):
    package = tmp_path / "src" / "example"
    package.mkdir(parents=True)
    (package / "server.py").write_text(
        "from fastapi import FastAPI\napp = FastAPI()\napi = FastAPI(openapi_url='/schema/v1.json')\n", encoding="ascii",
    )
    (tmp_path / "README.md").write_text(
        "# Run locally\n\n"
        "    python -m uvicorn example.server:api --app-dir src --host 127.0.0.1 --port=9000 --reload\n\n"
        "Or use \x60uv run uvicorn --app-dir=src example.server:api\x60.\n",
        encoding="ascii",
    )
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "example"\nrequires-python = ">=3.13.2,<3.14"\nversion = "1.0"\n', encoding="ascii",
    )

    plan = BuildPlan.parse(detect_plan(tmp_path).to_dict(), tmp_path)
    assert (plan.mode, plan.runtime_version, plan.port, plan.openapi_path) == ("web", "3.13", 8000, "/schema/v1.json")
    assert plan.install == ["python", "-m", "pip", "install", "."]
    assert plan.run == ["python", "-m", "uvicorn", "example.server:api", "--host", "0.0.0.0",
                        "--port", "8000", "--app-dir", "src"]


def test_python_plan_reads_the_fastapi_entrypoint_in_a_config_only_project(tmp_path):
    app = tmp_path / "root_package"
    app.mkdir()
    (app / "server.py").write_text("from fastapi import FastAPI\napi = FastAPI()\n", encoding="ascii")
    (tmp_path / "pyproject.toml").write_text('[tool.fastapi]\nentrypoint = "root_package.server:api"\n', encoding="ascii")
    (tmp_path / "README.md").write_text("Run \x60uvicorn missing.server:app\x60.\n", encoding="ascii")
    plan = detect_plan(tmp_path)
    assert plan.run[:4] == ["python", "-m", "uvicorn", "root_package.server:api"]
    assert plan.install == ["python", "-m", "pip", "install", "uvicorn", "fastapi"]


@pytest.mark.parametrize("directory_separator", [" && ", "\n    "])
def test_python_plan_preserves_the_documented_directory_and_factory(tmp_path, directory_separator):
    backend = tmp_path / "backend"
    backend.mkdir()
    (backend / "service.py").write_text("def create_app():\n    pass\n", encoding="ascii")
    (backend / "requirements.txt").write_text("uvicorn\n", encoding="ascii")
    (backend / ".python-version").write_text("3.11.14\n", encoding="ascii")
    (tmp_path / "README.md").write_text(
        f"    cd backend{directory_separator}poetry run uvicorn service:create_app --factory --lifespan off\n",
        encoding="ascii",
    )
    plan = BuildPlan.parse(detect_plan(tmp_path).to_dict(), tmp_path)
    assert (plan.workdir, plan.install_workdir, plan.runtime_version) == ("backend", "", "3.11")
    assert plan.install == ["python", "-m", "pip", "install", "-r", "requirements.txt"]
    assert plan.run == ["python", "-m", "uvicorn", "service:create_app", "--host", "0.0.0.0",
                        "--port", "8000", "--factory", "--lifespan", "off"]


@pytest.mark.parametrize(("constraint", "version"), [("^3.13", "3.13"), ("~3.11", "3.11"), (">=3.14 <4", "3.14")])
def test_python_plan_uses_poetry_for_a_documented_service(tmp_path, constraint, version):
    backend = tmp_path / "backend"
    backend.mkdir()
    (backend / "pyproject.toml").write_text(
        '[tool.poetry]\npackage-mode = false\n[tool.poetry.dependencies]\n'
        f'python = "{constraint}"\nuvicorn = "^0.56.0"\n', encoding="ascii",
    )
    (backend / "poetry.lock").write_text("[metadata]\n", encoding="ascii")
    (backend / "service.py").write_text("async def app(scope, receive, send):\n    pass\n", encoding="ascii")
    (tmp_path / "README.md").write_text("    cd backend\n    poetry run uvicorn service:app\n", encoding="ascii")

    plan = BuildPlan.parse(detect_plan(tmp_path).to_dict(), tmp_path)
    assert plan.uses_poetry and tuple(plan.install) == POETRY_INSTALL
    assert (plan.workdir, plan.runtime_version) == ("backend", version)
    assert plan.run[:4] == ["python", "-m", "uvicorn", "service:app"]
    with pytest.raises(source.BuildError, match="install from poetry.lock"):
        BuildPlan.parse({**plan.to_dict(), "run": ["poetry", "run", "uvicorn", "service:app"]}, tmp_path)
    (backend / "poetry.lock").unlink()
    with pytest.raises(source.BuildError, match="requires poetry.lock"):
        BuildPlan.parse(plan.to_dict(), tmp_path)


def test_poetry_console_project_uses_its_installed_script(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.poetry]\nname = "locked-tool"\nversion = "0.1.0"\n'
        '[tool.poetry.scripts]\nlocked-tool = "tool:main"\n',
        encoding="ascii",
    )
    (tmp_path / "poetry.lock").write_text("[metadata]\n", encoding="ascii")
    plan = BuildPlan.parse(detect_plan(tmp_path).to_dict(), tmp_path)
    assert plan.uses_poetry and plan.mode == "cli"
    assert plan.run == ["python", "/work/.venv/bin/locked-tool"]


def test_documented_fastapi_file_takes_precedence_over_a_poetry_script(tmp_path):
    package = tmp_path / "src" / "example"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="ascii")
    (package / "service.py").write_text(
        'from fastapi import FastAPI\napp = FastAPI(openapi_url="/schema.json")\n', encoding="ascii",
    )
    (tmp_path / "pyproject.toml").write_text(
        '[tool.poetry]\nname = "example"\n[tool.poetry.scripts]\napi-start = "example.scripts:start"\n',
        encoding="ascii",
    )
    (tmp_path / "poetry.lock").write_text("[metadata]\n", encoding="ascii")
    (tmp_path / "README.md").write_text("    poetry run fastapi dev src/example/service.py\n", encoding="ascii")

    plan = BuildPlan.parse(detect_plan(tmp_path).to_dict(), tmp_path)
    assert plan.uses_poetry and plan.mode == "web" and plan.openapi_path == "/schema.json"
    assert plan.run == ["python", "-m", "uvicorn", "example.service:app", "--host", "0.0.0.0",
                        "--port", "8000", "--app-dir", "src"]


def test_streamlit_plan_uses_the_documented_directory_and_root_dependencies(tmp_path):
    project = tmp_path / "Dashboards"
    project.mkdir()
    (project / "Daily Report.py").write_text("import streamlit as st\n", encoding="ascii")
    (tmp_path / "requirements.txt").write_text("streamlit\n", encoding="ascii")
    (tmp_path / ".python-version").write_text("3.12\n", encoding="ascii")
    (tmp_path / "README.md").write_text(
        '    cd Dashboards && python -m streamlit run "Daily Report.py" --server.port 8501 -- --label "Daily Sales"\n',
        encoding="ascii",
    )

    plan = BuildPlan.parse(detect_plan(tmp_path).to_dict(), tmp_path)
    assert (plan.mode, plan.framework, plan.workdir, plan.install_workdir) == ("web", "streamlit", "Dashboards", ".")
    assert plan.uses_python_environment and plan.runtime_version == "3.12"
    assert plan.install == ["python", "-m", "pip", "install", "-r", "requirements.txt"]
    assert plan.run[:5] == ["python", "-m", "streamlit", "run", "./Daily Report.py"]
    assert "--server.port=8000" in plan.run and plan.health_path == "/_stcore/health"
    assert plan.run[-3:] == ["--", "--label", "Daily Sales"]


def test_streamlit_plan_uses_the_conventional_entrypoint_and_declared_lock(tmp_path):
    (tmp_path / "streamlit_app.py").write_text("from streamlit import title\n", encoding="ascii")
    (tmp_path / "app.py").write_text('import streamlit as st\nst.title("Other app")\n', encoding="ascii")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "dashboard"\nrequires-python = "==3.12.*"\n',
                                             encoding="ascii")
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="ascii")

    plan = BuildPlan.parse(detect_plan(tmp_path).to_dict(), tmp_path)
    assert plan.uses_uv and plan.uses_python_environment and plan.framework == "streamlit"
    assert plan.run[4] == "./streamlit_app.py"


@pytest.mark.parametrize("instructions", [
    "streamlit run one.py\nstreamlit run two.py\n",
    "streamlit run ../one.py\n",
    "streamlit run one.py && echo extra\n",
    "streamlit run https://github.com/example/project/blob/main/one.py\n",
])
def test_streamlit_plan_skips_ambiguous_or_nonlocal_commands(tmp_path, instructions):
    for name in ("one.py", "two.py"):
        (tmp_path / name).write_text("import streamlit as st\n", encoding="ascii")
    (tmp_path / "README.md").write_text(instructions, encoding="ascii")
    assert detect_plan(tmp_path) is None


@pytest.mark.parametrize("commands", [
    "uvicorn a:app\nuvicorn b:app\n",
    "uvicorn a:app --app-dir ../other\n",
    "uvicorn a:app --app-dir /\n",
    "cd ../other && uvicorn a:app\n",
    "uvicorn a:app && echo additional-command\n",
    "uvicorn a:app --env-file project.env\n",
    "uvicorn missing:a\n",
])
def test_python_plan_skips_ambiguous_or_unsupported_readme_commands(tmp_path, commands):
    for name in ("a.py", "b.py"):
        (tmp_path / name).write_text("from fastapi import FastAPI\napp = FastAPI()\n", encoding="ascii")
    (tmp_path / "README.md").write_text(commands, encoding="ascii")
    assert detect_plan(tmp_path) is None


@pytest.mark.parametrize(("start", "expected_mode"), [("node server.js", "web"), ("vite preview", "static")])
def test_vite_build_uses_the_projects_production_server_when_present(tmp_path, start, expected_mode):
    (tmp_path / "package.json").write_text(json.dumps({
        "scripts": {"build": "vite build", "start": start}, "devDependencies": {"vite": "latest"},
    }), encoding="ascii")
    plan = detect_plan(tmp_path)
    assert plan.mode == expected_mode
    if expected_mode == "web":
        assert plan.build == ["npm", "run", "build"]
        assert plan.run == ["npm", "start"] and plan.auto_port
    else:
        assert plan.build == ["npm", "run", "build", "--", "--base", "./"]
        assert plan.directory == "dist" and not plan.auto_port


@pytest.mark.parametrize(("manager", "script", "config_path", "config", "directory"), [
    ("npm", "vite build", "vite.config.ts", "base: '/published/', build: {outDir: './release/site'}", "release/site"),
    ("pnpm", "tsc -b && vite build site --outDir=../release --base=/published/", "site/vite.config.mjs",
     "build: {outDir: 'ignored'}", "release"),
    ("npm", "vite build -c config/site.mjs --mode production", "config/site.mjs",
     "root: 'site', build: {outDir: '../release/site'}", "release/site"),
])
def test_vite_static_plan_preserves_the_build_directory_and_scopes_assets(tmp_path, manager, script, config_path,
                                                                    config, directory):
    (tmp_path / "package.json").write_text(json.dumps({
        "packageManager": "pnpm@10.33.0" if manager == "pnpm" else "npm@10.8.2",
        "scripts": {"build": script}, "devDependencies": {"vite": "7.2.2"},
    }), encoding="ascii")
    settings = tmp_path / config_path
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(f"export default {{{config}}};\n", encoding="ascii")
    plan = detect_plan(tmp_path)
    assert plan is not None and (plan.stack, plan.mode, plan.directory) == ("node", "static", directory)
    separator = ["--"] if manager == "npm" else []
    assert plan.build == [manager, "run", "build", *separator, "--base", "./"]


@pytest.mark.parametrize(("script", "version"), [
    ("vite build --ssr entry.ts", "7.2.2"),
    ("vite build --outDir ../../other", "7.2.2"),
    ("vite build && npm run finish", "7.2.2"),
    ("vite build --base=/", "^2.9.18"),
])
def test_vite_keeps_its_original_command_when_the_build_cannot_accept_the_base(tmp_path, script, version):
    (tmp_path / "package.json").write_text(json.dumps({
        "scripts": {"build": script}, "devDependencies": {"vite": version},
    }), encoding="ascii")
    plan = detect_plan(tmp_path)
    assert plan is not None and plan.directory == "dist"
    assert plan.build == ["npm", "run", "build"]


@pytest.mark.parametrize(("script", "router", "version", "enabled"), [
    ("tsc -b && vite build site --config config/site.mjs", "react-router-dom", "^6.30.1", True),
    ("vite build site --config config/site.mjs", "react-router", "^7.9.6", True),
    ("vite build site --config config/site.mjs", "vue-router", "~4.5.1", True),
    ("vite build site --config config/site.mjs", "react-router", "^6.30.1", False),
    ("vite build --ssr server.ts", "react-router-dom", "^6.30.1", False),
    ("vite build && node finish.js", "vue-router", "^4.5.1", False),
    ("vite build site --config ../outside.mjs", "vue-router", "^4.5.1", False),
])
def test_vite_router_config_is_limited_to_recognized_browser_builds(tmp_path, script, router, version, enabled):
    manifest = {"scripts": {"build": script}, "dependencies": {router: version}, "devDependencies": {"vite": "7.2.2"}}
    argv = ["npm", "run", "build", "--", "--base", "./", "--configLoader", "native"]
    config = vite_router_config(tmp_path, argv, "npm", json.dumps(manifest).encode("ascii"))
    if enabled:
        assert config is not None
        settings = json.loads(re.search(r"const settings = (.+);", config)[1])
        assert settings == {"routers": [router], "root": "site", "file": "config/site.mjs", "loader": "native"}
    else:
        assert config is None


def test_vite_router_config_accepts_the_current_directory_with_a_supported_config_api(tmp_path):
    manifest = {"scripts": {"build": "vite build ./"}, "dependencies": {"vue-router": "^4.5.1"}}
    argv = ["npm", "run", "build", "--", "--base", "./"]
    for version in ("4.0.0", "5.0.0"):
        manifest["devDependencies"] = {"vite": version}
        config = vite_router_config(tmp_path, argv, "npm", json.dumps(manifest).encode("ascii"))
        assert bool(config) == (version == "5.0.0")


@pytest.mark.parametrize("start", ["", "astro dev", "astro preview --host 0.0.0.0"])
def test_astro_static_build_uses_the_published_site(tmp_path, start):
    scripts = {"dev": "astro dev", "build": "astro check && astro build", "preview": "astro preview"}
    if start:
        scripts["start"] = start
    (tmp_path / "package.json").write_text(json.dumps({
        "scripts": scripts, "dependencies": {"astro": "^5.5.2"},
    }), encoding="ascii")
    (tmp_path / "astro.config.mjs").write_text(
        "import { defineConfig } from 'astro/config';\n"
        "export default defineConfig({output: 'static', outDir: './release/site', base: '/docs'});\n",
        encoding="ascii",
    )
    plan = detect_plan(tmp_path)
    assert plan is not None and (plan.stack, plan.mode, plan.directory) == ("node", "static", "release/site")
    assert plan.build == ["npm", "run", "build", "--", "--base", "/"]
    assert not plan.run and not plan.auto_port


def test_astro_uses_the_standalone_node_bundle_for_server_output(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({
        "scripts": {"build": "astro build", "preview": "astro preview"},
        "dependencies": {"astro": "^5.5.2", "@astrojs/node": "^9.2.1"},
    }), encoding="ascii")
    (tmp_path / "astro.config.mjs").write_text(
        "import { defineConfig } from 'astro/config';\n"
        "import nodeAdapter from '@astrojs/node';\n"
        "export default defineConfig({output: 'server', adapter: nodeAdapter({mode: 'standalone'}), "
        "outDir: 'site', build: {serverEntry: 'start.mjs'}});\n",
        encoding="ascii",
    )
    plan = detect_plan(tmp_path)
    assert plan is not None and (plan.stack, plan.mode) == ("node", "web")
    assert plan.run == ["node", "./site/server/start.mjs"] and plan.auto_port
    assert plan.build == ["npm", "run", "build"]


@pytest.mark.parametrize("start", ["", "node server.mjs"])
def test_astro_middleware_uses_an_explicit_server_when_provided(tmp_path, start):
    (tmp_path / "package.json").write_text(json.dumps({
        "scripts": {"build": "astro build", **({"start": start} if start else {})},
        "dependencies": {"astro": "^5.5.2", "@astrojs/node": "^9.2.1", "vite": "^6.0.0"},
    }), encoding="ascii")
    (tmp_path / "astro.config.mjs").write_text(
        "import node from '@astrojs/node';\n"
        "export default {output: 'server', adapter: node({mode: 'middleware'})};\n",
        encoding="ascii",
    )
    plan = detect_plan(tmp_path)
    if start:
        assert plan is not None and plan.mode == "web" and plan.run == ["npm", "start"]
    else:
        assert plan is None


def test_project_listener_addresses_are_limited_to_the_app_interface_and_loopback():
    sockets = "\n".join([
        "0B00007F:9000",                          # Docker DNS
        "0100007F:1000", "00000000:1000",         # Prefer IPv4 over a loopback bridge
        "0100007F:1001",                          # IPv4 localhost
        "00000000000000000000000001000000:1002",  # IPv6 localhost
        "040014AC:1003",                          # The IPv4 app interface
        "050014AC:1004",                          # A different address
        "0000000000000000FFFF0000040014AC:1005",  # IPv4-mapped socket on the app interface
        "00000000:00FF",                          # Unsupported privileged port
    ])
    assert runtime._project_listeners(sockets, "172.20.0.4") == {
        4096: "", 4097: "127.0.0.1", 4098: "::1", 4099: "", 4101: "",
    }


@pytest.mark.parametrize(("config", "directory"), [
    ("pages:\n  script: echo Publishing\n  artifacts:\n    paths: [public]\n", "public"),
    ("deploy:\n  script: echo Publishing\n  pages: true\n", "public"),
    ("deploy:\n  script: [echo Publishing]\n  pages:\n    publish: site\n", "site"),
    ("pages:\n  script: echo Publishing\n  pages: false\n", None),
    ("pages:\n  script: npm run build\n", None),
    ("deploy:\n  script: echo Publishing\n  pages:\n    publish: ../public\n", None),
])
def test_gitlab_pages_recognizes_prebuilt_site_directories(tmp_path, config, directory):
    for name in ("public", "site"):
        files = tmp_path / name
        files.mkdir()
        (files / "index.html").write_text("<h1>Fixture Pages site</h1>")
    (tmp_path / ".gitlab-ci.yml").write_text(config)
    plan = detect_plan(tmp_path)
    if directory:
        assert plan and plan.mode == "static" and plan.directory == directory
    else:
        assert plan is None


@pytest.mark.parametrize(("auto_port", "ports", "preferred_appears", "expected"), [
    (True, "00000000:0BB8", False, (3000, "")),
    (True, "00000000:0BB8", True, (8000, "127.0.0.1")),
    (True, "00000000:0BB8\n00000000:2300", False, None),
    (False, "00000000:0BB8", False, None),
])
def test_listener_discovery_prefers_the_declared_port_and_requires_one_alternative(
    monkeypatch, auto_port, ports, preferred_appears, expected,
):
    elapsed = 0.0

    def sleep(seconds):
        nonlocal elapsed
        elapsed += seconds

    def sockets(*_args, **_kwargs):
        if preferred_appears and elapsed >= 2:
            return ports + "\n0100007F:1F40"
        return ports

    engine = object.__new__(DockerRunner)
    engine.name = "fixture-workload"
    monkeypatch.setattr(engine, "_network_ip", lambda *_: "172.20.0.4")
    monkeypatch.setattr(engine, "_exec", sockets)
    monkeypatch.setattr(engine, "_serve_failure", lambda _plan, _port, hint: source.BuildError(hint))
    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=sleep))
    plan = BuildPlan("node", "web", run=["npm", "start"], auto_port=auto_port)
    if expected:
        assert engine._wait_for_listener(plan, 9) == expected
    else:
        with pytest.raises(source.BuildError, match="opened TCP ports 3000"):
            engine._wait_for_listener(plan, 9)


@pytest.mark.parametrize(("pin", "locks", "manager", "install"), [
    ("pnpm@12.26.0", {"package-lock.json": "{}", "pnpm-lock.yaml": "lockfileVersion: '9.0'\n"},
     "pnpm@12.26.0", ["pnpm", "install", "--frozen-lockfile"]),
    (None, {"pnpm-lock.yaml": "lockfileVersion: '6.0'\n"}, "pnpm@8.15.9", ["pnpm", "install", "--frozen-lockfile"]),
    (None, {"yarn.lock": "# yarn lockfile v1\n"}, "yarn@1.22.22", ["yarn", "install", "--frozen-lockfile", "--non-interactive"]),
    ("yarn@4.18.0", {"yarn.lock": "__metadata:\n  version: 8\n"}, "yarn@4.18.0", ["yarn", "install", "--immutable"]),
])
def test_node_plan_uses_the_declared_tool_and_its_lockfile(tmp_path, pin, locks, manager, install):
    package = {"scripts": {"start": "node app.js"}, "engines": {"node": "26.x"}}
    if pin:
        package["packageManager"] = pin
    (tmp_path / "package.json").write_text(json.dumps(package), encoding="ascii")
    for name, contents in locks.items():
        (tmp_path / name).write_text(contents, encoding="ascii")
    plan = detect_plan(tmp_path)
    assert plan.package_manager == manager and plan.install == install
    assert plan.run == [manager.partition("@")[0], "run", "start"]
    assert plan.runtime_version == "26"
    assert BuildPlan.parse(plan.to_dict(), tmp_path).to_dict() == plan.to_dict()


@pytest.mark.parametrize(("requirement", "version"), [
    (">=24 <26", "24"),
    ("^20.19.0 || >= 24.2.0 < 26", "24"),
    ("23.0.0 - 25.0.0", "24"),
    (">22 <26", "24"),
    ("<=22", "22"),
    ("20.x || 26.X", "26"),
    ("^24.4.0-rc.1", "24"),
    ("24.4.2", "24.4.2"),
    ("latest", ""),
])
def test_node_plan_selects_a_supported_engine(tmp_path, requirement, version):
    package = {"scripts": {"start": "node app.js"}, "engines": {"node": requirement}}
    (tmp_path / "package.json").write_text(json.dumps(package), encoding="ascii")
    plan = detect_plan(tmp_path)
    assert plan.runtime_version == version
    assert BuildPlan.parse(plan.to_dict(), tmp_path).image == f"node:{version or '22'}-bookworm-slim"


def test_node_workspace_uses_both_engine_declarations_and_honors_an_exact_pin(tmp_path):
    workspace = {"private": True, "workspaces": ["apps/*"], "engines": {"node": ">=22 <26"}}
    app = {"scripts": {"start": "node app.js"}, "engines": {"node": "^26 || >=24.3.0 <25"}}
    (tmp_path / "package.json").write_text(json.dumps(workspace), encoding="ascii")
    directory = tmp_path / "apps" / "site"
    directory.mkdir(parents=True)
    (directory / "package.json").write_text(json.dumps(app), encoding="ascii")
    (tmp_path / ".nvmrc").write_text("v22.8.1\n", encoding="ascii")
    plan = detect_plan(tmp_path, workspace_member="apps/site")
    assert plan.workdir == "apps/site" and plan.install_workdir == "."
    assert plan.runtime_version == "24"
    (directory / ".node-version").write_text("v24.4.2\n", encoding="ascii")
    plan = detect_plan(tmp_path, workspace_member="apps/site")
    assert BuildPlan.parse(plan.to_dict(), tmp_path).runtime_version == "24.4.2"


@pytest.mark.asyncio
@pytest.mark.parametrize(("requirement", "expected", "lookups"), [
    ("~24.7.0", "24.7.3", 1),
    ("24.7.1 - 24.7.2", "24.7.2", 1),
    (">=24.0.0 <25", "24", 0),
    ("24.7.2", "24.7.2", 0),
])
async def test_node_plan_resolves_a_narrow_range_to_a_published_stable_patch(tmp_path, monkeypatch,
                                                                      requirement, expected, lookups):
    package = {"scripts": {"start": "node app.js"}, "engines": {"node": requirement}}
    (tmp_path / "package.json").write_text(json.dumps(package), encoding="ascii")
    versions = ["v24.7.4-rc.1", "v24.8.0", "v22.7.5", "v24.7.2", "v24.7.3"]
    body = json.dumps([{"version": version} for version in versions]).encode("ascii")
    calls = []

    @asynccontextmanager
    async def https(**_options):
        @asynccontextmanager
        async def get(url):
            assert url == "https://nodejs.org/dist/index.json"
            calls.append(url)

            async def chunks(_size):
                yield body

            yield public_https.Response(200, {}, len(body), chunks)

        yield get

    monkeypatch.setattr(node_runtime, "open_public_https", https)
    plan = await resolve_node_runtime(tmp_path, detect_plan(tmp_path))
    assert len(calls) == lookups
    assert plan.runtime_version == expected
    assert BuildPlan.parse(plan.to_dict(), tmp_path).image == f"node:{expected}-bookworm-slim"


def test_node_workspace_discovery_requires_one_runnable_package(tmp_path):
    (tmp_path / "package.json").write_text('{"packageManager": "pnpm@10.33.0", "private": true}', encoding="ascii")
    config = tmp_path / "pnpm-workspace.yaml"
    config.write_text("packages:\n- apps/*\n- '!apps/internal'\n", encoding="ascii")
    for name in ("website", "internal"):
        app = tmp_path / "apps" / name
        app.mkdir(parents=True)
        (app / "package.json").write_text('{"scripts":{"start":"node app.js"}}', encoding="ascii")
    plan = detect_plan(tmp_path)
    assert plan.workdir == "apps/website" and plan.install_workdir == "."
    config.write_text("packages:\n- apps/*\n", encoding="ascii")
    assert detect_plan(tmp_path) is None


@pytest.mark.parametrize("declaration,entry,manager", [
    ("cli.mjs", "cli.mjs", ""),
    ({"fixture-command": "cli.mjs", "alias": "./cli.mjs"}, "cli.mjs", "yarn@4.18.0"),
    ({"fixture-command": "cli.mjs", "other-command": "other.mjs"}, "cli.mjs", "pnpm@10.33.0"),
    ({"fixture-command": "bin/fixture command"}, "bin/fixture command", ""),
])
def test_node_console_uses_the_declared_javascript_command(tmp_path, declaration, entry, manager):
    manifest = {"name": "@autoyou-fixture/fixture-command", "bin": declaration}
    if manager:
        manifest["packageManager"] = manager
    (tmp_path / "package.json").write_text(json.dumps(manifest), encoding="ascii")
    file = tmp_path / entry
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text('#!/usr/bin/env node\nconsole.log("fixture command");\n', encoding="ascii")

    plan = detect_plan(tmp_path)
    assert plan.mode == "cli"
    prefix = ["yarn", "node"] if manager.startswith("yarn@") else ["node"]
    assert plan.run == [*prefix, "./" + entry]
    assert BuildPlan.parse(plan.to_dict(), tmp_path).package_manager == manager


@pytest.mark.parametrize("declaration", [
    {"one": "one.mjs", "two": "two.mjs"}, "../cli.mjs", "C:/cli.mjs", "missing.mjs",
    "\ud800.mjs", "shell.js", "extensionless",
])
def test_node_console_skips_ambiguous_invalid_or_non_node_commands(tmp_path, declaration):
    manifest = {"name": "fixture-command", "bin": declaration}
    (tmp_path / "package.json").write_text(json.dumps(manifest), encoding="ascii")
    (tmp_path / "shell.js").write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
    (tmp_path / "extensionless").write_text("exit 0\n", encoding="ascii")
    for name in ("one.mjs", "two.mjs"):
        (tmp_path / name).write_text('console.log("fixture command");\n', encoding="ascii")

    assert detect_plan(tmp_path) is None


def test_node_console_fallback_preserves_web_plans_and_explicit_workspace_selection(tmp_path):
    (tmp_path / "package.json").write_text('{"private":true,"workspaces":["apps/*"]}', encoding="ascii")
    tool = tmp_path / "apps" / "tool"
    tool.mkdir(parents=True)
    (tool / "package.json").write_text('{"bin":"dist/cli.mjs","scripts":{"build":"node build.mjs"}}', encoding="ascii")
    assert detect_plan(tmp_path).mode == "cli"

    for name in ("portal", "second"):
        site = tmp_path / "apps" / name
        site.mkdir()
        (site / "package.json").write_text('{"scripts":{"start":"node server.js"}}', encoding="ascii")
        if name == "portal":
            assert detect_plan(tmp_path).mode == "web"
    assert detect_plan(tmp_path) is None

    plan = detect_plan(tmp_path, workspace_member="apps/tool")
    assert plan.mode == "cli" and plan.run == ["node", "./dist/cli.mjs"]
    assert plan.workdir == "apps/tool" and plan.install_workdir == "."
    (tool / "README.md").write_text("## Start the web server\n", encoding="ascii")
    assert detect_plan(tmp_path, workspace_member="apps/tool") is None


@pytest.mark.parametrize("pin", ["", "pnpm@latest", "pnpm@https://example.test/tool.tgz", "yarn@4.18.0", "pnpm@10.33.0+sha224.1"])
def test_node_plan_requires_a_matching_exact_tool_version(pin):
    with pytest.raises(source.BuildError, match="package.manager"):
        BuildPlan.parse({"stack": "node", "mode": "web", "run": ["pnpm", "run", "start"], "package_manager": pin})


@pytest.mark.parametrize("instructions", [
    "## Setup\n\nRun `npm run db:migrate` before starting the app.\n\n### Reset\n\nnpm run db:reset\n",
    "## Setup\r\n\r\nnpm run db:migrate\r\n",
])
def test_node_plan_runs_a_documented_migration_outside_its_startup_hooks(tmp_path, instructions):
    package = tmp_path / "package.json"
    scripts = {"start": "node server.js", "build": "node build.js", "db:migrate": "node migrate.js",
               "db:reset": "node reset.js"}
    package.write_text(json.dumps({"scripts": scripts}), encoding="ascii")
    (tmp_path / "README.md").write_bytes(instructions.encode("ascii"))
    plan = detect_plan(tmp_path)
    assert plan.setup == [["npm", "run", "db:migrate"]]
    assert plan.build == ["npm", "run", "build"]
    assert BuildPlan.parse(plan.to_dict(), tmp_path).setup == plan.setup
    scripts["prestart"] = "npm run db:migrate"
    package.write_text(json.dumps({"scripts": scripts}), encoding="ascii")
    assert detect_plan(tmp_path).setup == []


def test_django_plan_applies_migrations_and_detects_a_documented_render_launch(tmp_path):
    (tmp_path / "manage.py").write_text(
        "import sys\nfrom django.core.management import execute_from_command_line\nexecute_from_command_line(sys.argv)\n",
        encoding="ascii",
    )
    (tmp_path / "requirements.txt").write_text("Django\n", encoding="ascii")
    plan = detect_plan(tmp_path)
    assert plan.framework == "django"
    assert plan.setup == [["python", "manage.py", "migrate", "--noinput"]]
    assert plan.run == ["python", "manage.py", "runserver", "0.0.0.0:8000", "--noreload"]
    (tmp_path / "sample").mkdir()
    (tmp_path / "sample/asgi.py").touch()
    (tmp_path / "render.yaml").write_text(
        "services:\n- type: web\n"
        "  startCommand: python -m gunicorn sample.asgi:application -k uvicorn.workers.UvicornWorker\n",
        encoding="ascii",
    )
    plan = detect_plan(tmp_path)
    assert plan.framework == "django-render"
    assert plan.setup == [["python", "manage.py", "collectstatic", "--noinput"], ["python", "manage.py", "migrate", "--noinput"]]
    assert plan.run[:4] == ["python", "-m", "gunicorn", "sample.asgi:application"]


def test_python_console_plan_uses_the_installed_entry_point(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "fixture-project"\nversion = "1.0"\n'
        '[project.scripts]\nfixture-command = "fixture.cli:main"\n',
        encoding="ascii",
    )
    (tmp_path / ".python-version").write_text("3.13\n", encoding="ascii")

    plan = BuildPlan.parse(detect_plan(tmp_path).to_dict(), tmp_path)
    assert (plan.stack, plan.mode, plan.runtime_version) == ("python", "cli", "3.13")
    assert plan.install == ["python", "-m", "pip", "install", "."]
    assert plan.run == ["python", "/tmp/.local/bin/fixture-command"]

    (tmp_path / "README.md").write_text("## Start\nThe web app runs on port 8000.\n", encoding="ascii")
    assert detect_plan(tmp_path) is None
    (tmp_path / "index.html").write_text("<h1>Existing website</h1>", encoding="ascii")
    assert detect_plan(tmp_path).mode == "static"


def test_uv_workspace_keeps_the_workspace_for_a_linked_or_documented_app(tmp_path):
    (tmp_path / "uv.lock").touch()
    (tmp_path / "pyproject.toml").write_text(
        '[tool.uv.workspace]\nmembers = ["apps/*"]\nexclude = ["apps/ignored"]\n', encoding="ascii",
    )
    for name in ("site", "ignored"):
        directory = tmp_path / "apps" / name
        directory.mkdir(parents=True)
        (directory / "pyproject.toml").write_text(
            f'[project]\nname = "fixture-{name}"\nversion = "1.0"\nrequires-python = "==3.13.*"\n', encoding="ascii",
        )
        (directory / "app.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n", encoding="ascii")

    assert detect_plan(tmp_path, workspace_member="apps/ignored") is None
    automatic = detect_plan(tmp_path)
    linked = detect_plan(tmp_path, workspace_member="apps/site")
    (tmp_path / "README.md").write_text("`cd apps/site && uv run --locked python -m uvicorn app:app`", encoding="ascii")
    documented = detect_plan(tmp_path)
    for candidate in (automatic, linked, documented):
        plan = BuildPlan.parse(candidate.to_dict(), tmp_path)
        assert plan.workdir == "apps/site" and plan.install_workdir == "."
        assert plan.install == ["uv", "sync", "--locked", "--no-dev", "--package", "fixture-site"]
        assert plan.runtime_version == "3.13"


def test_uv_plan_accepts_only_a_local_locked_sync_and_runs_python(tmp_path):
    plan = {"stack": "python", "mode": "web", "install": ["uv", "sync", "--locked", "--no-dev"],
            "run": ["python", "-m", "uvicorn", "app:app"]}
    with pytest.raises(source.BuildError, match="requires uv.lock and pyproject.toml"):
        BuildPlan.parse(plan, tmp_path)
    for name in ("uv.lock", "pyproject.toml"):
        (tmp_path / name).touch()
    assert BuildPlan.parse(plan, tmp_path).uses_uv
    with pytest.raises(source.BuildError, match="Use uv sync"):
        BuildPlan.parse({**plan, "run": ["uv", "run", "uvicorn", "app:app"]}, tmp_path)
    with pytest.raises(source.BuildError, match="Use uv sync"):
        BuildPlan.parse({**plan, "install": [*plan["install"], "--project", "../another"]}, tmp_path)


@pytest.mark.parametrize("scripts", [
    'fixture-command = "fixture:main"\nother-command = "fixture:other"\n',
    '"../fixture-command" = "fixture:main"\n',
    'fixture-command = "fixture"\n',
])
def test_python_console_plan_skips_ambiguous_or_invalid_entry_points(tmp_path, scripts):
    (tmp_path / "pyproject.toml").write_text("[project.scripts]\n" + scripts, encoding="ascii")
    assert detect_plan(tmp_path) is None


@pytest.mark.parametrize("setup", ["python init.py", [[]], [["sh", "-c", "echo fixture"]], [["python", "init.py"]] * 5])
def test_plan_rejects_unsupported_setup_steps(setup):
    with pytest.raises(source.BuildError, match="setup|tools"):
        BuildPlan.parse({"stack": "python", "mode": "web", "run": ["python", "app.py"], "setup": setup})


@pytest.mark.parametrize("data_dirs", [["../data"], ["/data"], ["state/subfolder"], ["DATA", "data"], ["--option"]])
def test_build_plan_rejects_data_directories_outside_the_working_directory(data_dirs):
    with pytest.raises(source.BuildError, match="Persistent data directories"):
        BuildPlan.parse({"stack": "python", "mode": "web", "run": ["python", "app.py"], "data_dirs": data_dirs})


def test_plan_detects_only_referenced_managed_compose_services(tmp_path):
    (tmp_path / "package.json").write_text('{"scripts":{"start":"node app.js"}}', encoding="ascii")
    (tmp_path / "compose.yaml").write_text("""
services:
  web:
    build: .
    depends_on:
      database:
        condition: service_healthy
      cache:
        condition: service_started
  database:
    image: docker.io/library/postgres:16-bookworm
    environment:
      POSTGRES_DB: fixture_db
      POSTGRES_USER: ${LOCAL_DB_USER:-fixture_user}
      POSTGRES_PASSWORD: ignored-fixture-password
    ports:
      - "15432:5432"
    volumes:
      - type: bind
        source: /fixture
        target: /data
  cache:
    image: redis:7-alpine
  unused:
    image: postgres:18-bookworm
""", encoding="ascii")
    plan = detect_plan(tmp_path)
    assert plan.services == [CompanionService("postgres", "database", "16", "fixture_db", "fixture_user"),
                             CompanionService("redis", "cache", "7")]
    assert "ignored-fixture-password" not in json.dumps(plan.to_dict())
    assert BuildPlan.parse(plan.to_dict(), tmp_path).services == plan.services
    (tmp_path / "autoyou.app.json").write_text(json.dumps({
        "stack": "node", "mode": "web", "run": ["npm", "start"], "services": [],
    }), encoding="ascii")
    assert detect_plan(tmp_path).services == []


def test_plan_detects_the_postgres_reference_in_a_render_blueprint(tmp_path):
    (tmp_path / "package.json").write_text('{"scripts":{"start":"node app.js"}}', encoding="ascii")
    (tmp_path / "render.yaml").write_text("""
databases:
  - name: reference-db
    databaseName: fixture_db
    user: fixture_user
    postgresMajorVersion: 17
  - name: unused-db
services:
  - type: web
    envVars:
      - key: DATABASE_URL
        fromDatabase:
          name: reference-db
          property: connectionString
""", encoding="ascii")
    assert detect_plan(tmp_path).services == [CompanionService("postgres", "reference-db", "17",
                                                              "fixture_db", "fixture_user")]


@pytest.mark.parametrize(("image", "kind", "version", "prefix"), [
    ("index.docker.io/library/mysql:8", "mysql", "8.4", "MYSQL"),
    ("mysql:8.0.45-oraclelinux9", "mysql", "8.0", "MYSQL"),
    ("mariadb:10", "mariadb", "10.11", "MYSQL"),
    ("docker.io/library/mariadb:11.4.10-ubi9", "mariadb", "11.4", "MARIADB"),
    ("mariadb:latest", "mariadb", "11.8", "MARIADB"),
])
def test_plan_discovers_mysql_family_images_and_accounts(tmp_path, image, kind, version, prefix):
    (tmp_path / "package.json").write_text('{"scripts":{"start":"node app.cjs"}}', encoding="ascii")
    (tmp_path / "compose.yaml").write_text(f"""
services:
  web:
    build: .
    depends_on: [database, cache]
  database:
    image: {image}
    environment:
      - {prefix}_USER=fixture_user
      - {prefix}_DATABASE=fixture_db
      - {prefix}_PASSWORD=ignored-fixture-password
  cache:
    image: redis:7-alpine
""", encoding="ascii")
    plan = detect_plan(tmp_path)
    database = CompanionService(kind, "database", version, "fixture_db", "fixture_user")
    assert plan.services == [database, CompanionService("redis", "cache", "7")]
    assert "ignored-fixture-password" not in json.dumps(plan.to_dict())
    assert database.image == f"{kind}:{version}"
    assert BuildPlan.parse(plan.to_dict(), tmp_path).services == plan.services


@pytest.mark.parametrize("scheme", ["mysql", "mysql+pymysql", "mariadb"])
def test_app_builder_strips_credentials_from_mysql_family_diagnostics(scheme):
    text = builds._safe_diagnostic(f"Connect to {scheme}://fixture:synthetic-password@database:3306/fixture_db?token=example")
    assert text == f"Connect to {scheme}://database/fixture_db"


@pytest.mark.parametrize("services", [
    [{"kind": "postgres", "version": "image/from-repo"}],
    [{"kind": "postgres", "name": "localhost"}],
    [{"kind": "postgres", "user": "autoyou_admin"}],
    [{"kind": "postgres", "name": "data"}, {"kind": "redis", "name": "data"}],
    [{"kind": "postgres"}, {"kind": "postgres", "name": "second"}],
    [{"kind": "redis", "ports": ["6379:6379"]}],
    [{"kind": "mysql", "version": "5.7"}],
    [{"kind": "mysql", "user": "root"}],
    [{"kind": "mysql", "user": "a" * 33}],
    [{"kind": "mariadb", "user": "healthcheck"}],
    [{"kind": "mariadb", "database": "mysql"}],
    [{"kind": "mysql"}, {"kind": "postgres"}],
    [{"kind": "mysql", "name": "database"}, {"kind": "redis", "name": "mysql"}],
])
def test_plan_rejects_unmanaged_service_settings(services):
    with pytest.raises(source.BuildError):
        BuildPlan.parse({"stack": "node", "mode": "web", "run": ["npm", "start"], "services": services})


def test_saved_service_credentials_reopen_only_the_same_database(tmp_path):
    postgres = CompanionService.parse({"kind": "postgres", "database": "fixture_db"})
    with pytest.raises(source.BuildError, match="original postgres credentials"):
        service_password(postgres, tmp_path, existing_data=True)
    password = service_password(postgres, tmp_path, existing_data=False)
    assert service_password(postgres, tmp_path, existing_data=True) == password
    cache = CompanionService.parse({"kind": "redis"})
    assert service_password(cache, tmp_path, existing_data=False) != password
    upgraded = CompanionService.parse({"kind": "postgres", "version": "18", "database": "fixture_db"})
    with pytest.raises(source.BuildError, match="different major version"):
        service_password(upgraded, tmp_path, existing_data=True)
    assert password not in builds._safe_diagnostic(f"database error: {postgres.app_environment(password)['DATABASE_URL']}")
    assert password not in builds._safe_diagnostic(f"local credentials: {password}")


def test_native_plan_selects_a_single_executable_and_does_not_run_a_compiler_at_launch(tmp_path):
    (tmp_path / "go.mod").write_text("module example.test/fixture\n\ngo 1.26.1\n", encoding="ascii")
    for name in ("one", "two"):
        entry = tmp_path / "cmd" / name / "main.go"
        entry.parent.mkdir(parents=True)
        entry.write_text("package main\nfunc main() {}\n", encoding="ascii")
    assert detect_plan(tmp_path) is None
    entry.unlink()
    plan = detect_plan(tmp_path)
    assert (plan.stack, plan.mode, plan.image, plan.run) == ("go", "cli", "golang:1.26-bookworm", [NATIVE_APP])
    assert plan.build == ["go", "build", "-mod=mod", "-o", NATIVE_APP, "./cmd/one"]
    assert BuildPlan.parse(plan.to_dict(), tmp_path) == plan
    with pytest.raises(source.BuildError, match="run the compiled app"):
        BuildPlan.parse({**plan.to_dict(), "run": ["go", "run", "./cmd/one"]}, tmp_path)
    (tmp_path / "vendor").mkdir()
    (tmp_path / "vendor" / "modules.txt").touch()
    assert detect_plan(tmp_path).build[2] == "-mod=vendor"

    (tmp_path / "go.mod").unlink()
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "demo"\ndefault-run = "site"\n'
                                        '[[bin]]\nname = "site"\npath = "src/server.rs"\n'
                                        '[[bin]]\nname = "other"\npath = "src/other.rs"\n', encoding="ascii")
    (tmp_path / "rust-toolchain.toml").write_text('[toolchain]\nchannel = "1.99.0"\n', encoding="ascii")
    (tmp_path / "Cargo.lock").touch()
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "server.rs").write_text('fn main() { let _ = TcpListener::bind("0.0.0.0:8103"); }', encoding="ascii")
    plan = detect_plan(tmp_path)
    assert (plan.stack, plan.mode, plan.port, plan.image) == ("rust", "web", 8103, "rust:1.99.1-slim-bookworm")
    assert plan.build == ["cargo", "build", "--bin", "site", "--locked"]
    assert BuildPlan.parse(plan.to_dict(), tmp_path) == plan
    with pytest.raises(source.BuildError, match="single native debug executable"):
        BuildPlan.parse({**plan.to_dict(), "build": ["cargo", "build", "--bin", "../site"]}, tmp_path)


def test_go_registry_redirect_requires_the_official_archive_bucket():
    scope = {"__name__": "app_builder_broker_test"}
    exec(broker.BROKER, scope)
    target = scope["go_download_target"]
    assert target("https://proxy.golang.org/example.test/module/@v/v1.0.0.zip").hostname == "proxy.golang.org"
    assert target("https://storage.googleapis.com/proxy-golang-org-prod/archive.zip?test=signed").query == "test=signed"
    for url in (
        "http://proxy.golang.org/module.zip",
        "https://proxy.golang.org@127.0.0.1/module.zip",
        "https://storage.googleapis.com/unrelated-bucket/module.zip",
        "https://storage.googleapis.com/proxy-golang-org-prod/%2e%2e/unrelated-bucket/module.zip",
    ):
        with pytest.raises(ValueError):
            target(url)


@pytest.mark.parametrize("url", ["https://proxy.example.test:8443", "http://fixture:synthetic@proxy.example.test:8080",
                                 "http://proxy.example.test:0", "http://proxy.example.test/other"])
def test_registry_proxy_rejects_unsupported_settings(url):
    with pytest.raises(ValueError, match="HTTP CONNECT") as error:
        broker.registry_proxy_environment(url, "")
    assert url not in str(error.value)


def test_build_relay_receives_server_proxy_without_passing_docker_proxy_settings_to_apps(monkeypatch):
    monkeypatch.setenv("https_proxy", "http://proxy.example.test:3128")
    monkeypatch.setenv("no_proxy", "pypi.org")
    runner = object.__new__(DockerRunner)
    runner.name = runner.relay = "relay-fixture"
    runner.network = "fixture-net"
    commands = []

    def docker(*arguments, **options):
        commands.append((arguments, options))

    monkeypatch.setattr(runner, "docker", docker)
    monkeypatch.setattr(runner, "_network_ip", lambda _: "192.0.2.10")
    runner._relay(BuildPlan("node", "web", run=["node", "app.js"]), building=True)
    arguments, options = commands[0]
    assert options["env"] == {"REGISTRY_PROXY_HOST": "proxy.example.test", "REGISTRY_PROXY_PORT": "3128",
                              "REGISTRY_NO_PROXY": "pypi.org"}
    assert "REGISTRY_PROXY_HOST" in arguments and "proxy.example.test" not in arguments
    for variable in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "FTP_PROXY"):
        assert variable + "=" in runtime.CONTAINER_LIMITS and variable.lower() + "=" in runtime.CONTAINER_LIMITS
    assert "REGISTRY_PROXY_HOST" not in runtime.CONTAINER_LIMITS


def test_registry_proxy_opens_an_http_connect_tunnel_to_the_pinned_address():
    scope = {"__name__": "app_builder_broker_test"}
    exec(broker.BROKER, scope)
    requests_seen = []
    with socket.socket() as proxy:
        proxy.bind(("127.0.0.1", 0))
        proxy.listen()
        proxy.settimeout(2)
        scope.update(PROXY_HOST="127.0.0.1", PROXY_PORT=proxy.getsockname()[1], PROXY_EXCLUSIONS={"no": "pypi.org"})
        assert scope["use_registry_proxy"]("pypi.org") is False
        assert scope["use_registry_proxy"]("registry.npmjs.org") is True

        def simulator():
            peer, _ = proxy.accept()
            with peer, peer.makefile("rb") as stream:
                peer.settimeout(2)
                requests_seen.append(stream.readline().split()[:2])
                while stream.readline().strip():
                    pass
                peer.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                requests_seen.append(stream.read(4))
                peer.sendall(b"data")

        thread = threading.Thread(target=simulator, daemon=True)
        thread.start()
        with scope["open_registry_tunnel"]("93.184.216.34", 2) as upstream, upstream.makefile("rb") as stream:
            upstream.sendall(b"test")
            assert stream.read(4) == b"data"
        thread.join(timeout=2)
    assert requests_seen == [[b"CONNECT", b"93.184.216.34:443"], b"test"]


@pytest.mark.parametrize("configured_proxy", [False, True])
@pytest.mark.asyncio
async def test_registry_relay_reports_connection_failure_without_using_private_dns_answers(tmp_path, monkeypatch,
                                                                                            configured_proxy):
    scope = {"__name__": "app_builder_broker_test"}
    exec(broker.BROKER, scope)
    if configured_proxy:
        scope.update(PROXY_HOST="proxy.example.test", PROXY_EXCLUSIONS={})
    receipt = tmp_path / "registry-failures"
    scope["REGISTRY_FAILURES_PATH"] = str(receipt)
    attempts = []

    async def resolve(host, port, **_kwargs):
        attempts.append((host, port))
        if host == "pypi.org":
            raise socket.gaierror("Fixture resolver is unavailable")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    async def drain():
        pass

    async def connect(*_args):
        pytest.fail("No connection is allowed to a private address or unlisted host")

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    monkeypatch.setattr(asyncio, "open_connection", connect)
    scope["open_registry_tunnel"] = lambda *_args: pytest.fail("No tunnel is allowed to a private address or unlisted host")
    for host, status in (("pypi.org", 503), ("files.pythonhosted.org", 503), ("example.test", 403)):
        reader = asyncio.StreamReader()
        reader.feed_data(f"CONNECT {host}:443 HTTP/1.1\r\n\r\n".encode("ascii"))
        responses = []
        await scope["egress"](reader, SimpleNamespace(write=responses.append, drain=drain))
        assert responses[0].startswith(f"HTTP/1.1 {status} ".encode("ascii"))
        if status == 503:
            assert broker.REGISTRY_UNAVAILABLE.encode("ascii") in responses[0]
    assert attempts == [("pypi.org", 443), ("files.pythonhosted.org", 443)]
    assert receipt.read_text(encoding="ascii").splitlines() == ["files.pythonhosted.org", "pypi.org"]
    scope["record_registry_connection"]("pypi.org", True)
    assert receipt.read_text(encoding="ascii") == "files.pythonhosted.org"


@pytest.mark.asyncio
@pytest.mark.parametrize("reachable", [False, True], ids=["all-addresses-unreachable", "last-address-reachable"])
async def test_registry_relay_shares_one_connect_budget_across_dns_answers(tmp_path, monkeypatch, reachable):
    scope = {"__name__": "app_builder_broker_test"}
    exec(broker.BROKER, scope)
    receipt = tmp_path / "registry-failures"
    scope["REGISTRY_FAILURES_PATH"] = str(receipt)
    elapsed = 0.0
    scope["time"] = SimpleNamespace(monotonic=lambda: elapsed)
    # These are resolver fixtures. The connection function below never opens a socket.
    candidates = [f"93.184.216.{34 + index}" for index in range(12)]
    attempts = []
    relayed = []

    async def resolve(_host, port, **_kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))
                for address in ["127.0.0.1", candidates[0], *candidates]]

    async def connect(host, address, timeout):
        nonlocal elapsed
        assert host == "registry.npmjs.org"
        attempts.append(address)
        if reachable and address == candidates[-1]:
            return "fixture-reader", "fixture-writer"
        elapsed += timeout
        raise TimeoutError

    async def bridge(_reader, _writer, stream, destination):
        relayed.append((stream, destination))

    async def drain():
        pass

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    scope.update(registry_upstream=connect, bridge=bridge)
    reader = asyncio.StreamReader()
    reader.feed_data(b"CONNECT registry.npmjs.org:443 HTTP/1.1\r\n\r\n")
    responses = []
    await scope["egress"](reader, SimpleNamespace(write=responses.append, drain=drain))

    assert attempts == candidates
    assert elapsed <= scope["REGISTRY_CONNECT_BUDGET"]
    if reachable:
        assert responses[0].startswith(b"HTTP/1.1 200 ")
        assert relayed == [("fixture-reader", "fixture-writer")]
        assert not receipt.exists()
    else:
        assert responses[0].startswith(b"HTTP/1.1 503 ")
        assert receipt.read_text(encoding="ascii") == "registry.npmjs.org"


@pytest.mark.parametrize("failures", ["pypi.org", ""], ids=["registry-unreachable", "dependency-not-found"])
def test_package_registry_proxy_checks_its_own_status_after_command_failure(monkeypatch, failures):
    runner = object.__new__(runtime.DockerRunner)
    runner.relay = "relay-fixture"
    attempts = []
    plan = BuildPlan("python", "web", run=["python", "app.py"])

    def relay(selected, *, building):
        assert selected is plan and building is True

    def docker(*arguments, timeout):
        attempts.append(arguments)
        assert timeout == 5
        return failures

    monkeypatch.setattr(runner, "_relay", relay)
    monkeypatch.setattr(runner, "_network_ip", lambda _name: "192.0.2.10")
    monkeypatch.setattr(runner, "docker", docker)
    missing = runtime.DockerCommandError("exec", 1, "No matching distribution found for fixture==1.0")
    with pytest.raises(source.BuildError) as result:
        with runner._package_registry_proxy(plan) as address:
            assert address == "192.0.2.10"
            raise missing
    assert attempts == [("exec", "relay-fixture", "cat", broker.REGISTRY_FAILURES_PATH)]
    if failures:
        assert broker.REGISTRY_UNAVAILABLE in str(result.value)
        assert result.value.__cause__ is missing
    else:
        assert result.value is missing


def test_dotnet_plan_reads_shared_frameworks_and_prefers_the_documented_web_project(tmp_path):
    (tmp_path / "Directory.Build.props").write_text(
        "<Project><PropertyGroup><TargetFrameworks>net10.0;net11.0</TargetFrameworks></PropertyGroup></Project>",
        encoding="ascii",
    )
    (tmp_path / "global.json").write_text('{"sdk":{"version":"10.0.101"}}', encoding="ascii")
    (tmp_path / "README.md").write_text(
        '## Quick start\n\n```sh\ndotnet run --project "src/Fixture Web/Api.csproj"\n```\n', encoding="ascii"
    )
    documented = tmp_path / "src" / "Fixture Web"
    documented.mkdir(parents=True)
    (documented / "Api.csproj").write_text(
        '<Project Sdk="Microsoft.NET.Sdk.Web"><PropertyGroup>'
        '<AssemblyName>Fixture.Api</AssemblyName></PropertyGroup></Project>', encoding="ascii",
    )
    (tmp_path / "Other.csproj").write_text('<Project Sdk="Microsoft.NET.Sdk.Web" />', encoding="ascii")

    plan = detect_plan(tmp_path)
    assert (plan.stack, plan.mode, plan.workdir, plan.image) == (
        "dotnet", "web", "src/Fixture Web", "mcr.microsoft.com/dotnet/sdk:10.0.101",
    )
    assert plan.install[:4] == ["dotnet", "restore", "./Api.csproj", "-p:TargetFramework=net10.0"]
    assert plan.build[:4] == ["dotnet", "publish", "./Api.csproj", "--no-restore"]
    assert plan.run == ["dotnet", f"{DOTNET_PUBLISH_DIR}/Fixture.Api.dll"]
    assert plan.auto_port and BuildPlan.parse(plan.to_dict(), tmp_path) == plan
    (tmp_path / "README.md").unlink()
    assert detect_plan(tmp_path) is None


@pytest.mark.parametrize(("framework", "output_type", "is_test", "mode"), [
    ("net11.0", "Exe", "false", "cli"),
    ("net11.0", "Exe", "true", None),
    ("net10.0", "Library", "false", None),
    ("net10.0-windows", "Exe", "false", None),
])
def test_dotnet_detector_selects_a_portable_application(tmp_path, framework, output_type, is_test, mode):
    (tmp_path / "Fixture.csproj").write_text(
        f'<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>{framework}</TargetFramework>'
        f'<OutputType>{output_type}</OutputType><IsTestProject>{is_test}</IsTestProject></PropertyGroup></Project>',
        encoding="ascii",
    )
    plan = detect_plan(tmp_path)
    if mode is None:
        assert plan is None
    else:
        assert plan.mode == mode and plan.image == "mcr.microsoft.com/dotnet/sdk:11.0"
        assert plan.run == ["dotnet", f"{DOTNET_PUBLISH_DIR}/Fixture.dll"]


def maven_reactor_files():
    project = """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>"""
    parent = """<parent>
    <groupId>example.fixture</groupId><artifactId>reactor</artifactId><version>1.0.0</version>
    <relativePath>{}</relativePath>
  </parent>"""
    return {
        "pom.xml": f"""{project}
  <parent>
    <groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId>
    <version>3.5.7</version><relativePath/>
  </parent>
  <groupId>example.fixture</groupId><artifactId>reactor</artifactId><version>1.0.0</version>
  <packaging>pom</packaging>
  <properties><java.version>21</java.version></properties>
  <modules><module>shared</module><module>apps/web</module></modules>
</project>""",
        "shared/pom.xml": f"""{project}
  {parent.format('../pom.xml')}
  <artifactId>shared</artifactId>
</project>""",
        "apps/web/pom.xml": f"""{project}
  {parent.format('../../pom.xml')}
  <artifactId>web</artifactId>
  <dependencies>
    <dependency><groupId>example.fixture</groupId><artifactId>shared</artifactId><version>1.0.0</version></dependency>
    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId></dependency>
  </dependencies>
  <build>
    <finalName>custom-name</finalName>
    <plugins>
      <plugin>
        <artifactId>maven-jar-plugin</artifactId>
        <configuration><archive><manifest><mainClass>example.fixture.App</mainClass></manifest></archive></configuration>
      </plugin>
      <plugin>
        <groupId>org.springframework.boot</groupId><artifactId>spring-boot-maven-plugin</artifactId>
        <configuration><classifier>boot</classifier></configuration>
      </plugin>
    </plugins>
  </build>
</project>""",
        "shared/src/main/java/example/fixture/Message.java": """package example.fixture;

public class Message {
  public static String text() { return "Spring Boot fixture"; }
}
""",
        "apps/web/src/main/java/example/fixture/App.java": '''package example.fixture;

import java.util.Map;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

@SpringBootApplication
@RestController
public class App {
  public static void main(String[] args) { SpringApplication.run(App.class, args); }

  @GetMapping("/message")
  public Map<String, String> message() { return Map.of("message", Message.text()); }

  @GetMapping(value = "/v3/api-docs", produces = "application/json")
  public String schema() {
    return """
      {"openapi":"3.0.3","info":{"title":"Fixture API","version":"1.0"},
       "paths":{"/message":{"get":{"responses":{"200":{"description":"OK"}}}}}}
      """;
  }
}
''',
    }


def test_maven_reactor_prefers_the_documented_runnable_module(tmp_path):
    files = maven_reactor_files()
    files["pom.xml"] = files["pom.xml"].replace("</modules>", "<module>apps/other</module></modules>")
    files["apps/other/pom.xml"] = files["apps/web/pom.xml"].replace("<artifactId>web<", "<artifactId>other<")
    for name, contents in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="ascii")
    assert detect_plan(tmp_path) is None
    assert detect_plan(tmp_path, workspace_member="apps/other").workdir == "apps/other"
    (tmp_path / "README.md").write_text("## Run\n\n`./mvnw --projects :web --also-make package`\n", encoding="ascii")

    plan = detect_plan(tmp_path)
    assert (plan.stack, plan.mode, plan.workdir, plan.image) == (
        "java", "web", "apps/web", "maven:3-eclipse-temurin-21-noble",
    )
    assert plan.build[4:] == ["--file", "/work/pom.xml", "--projects", "./apps/web", "--also-make", "clean", "package"]
    assert plan.run == ["java", "-jar", MAVEN_APP] and plan.auto_port
    assert BuildPlan.parse(plan.to_dict(), tmp_path) == plan


def test_maven_cli_requires_an_executable_jar_declaration(tmp_path):
    pom = tmp_path / "pom.xml"
    properties = "<properties><jdk>25</jdk><maven.compiler.release>${jdk}</maven.compiler.release></properties>"
    pom.write_text(f"<project>{properties}</project>", encoding="ascii")
    assert detect_plan(tmp_path) is None
    pom.write_text(f"""<project>{properties}
      <build><plugins><plugin><artifactId>maven-jar-plugin</artifactId>
      <configuration><archive><manifest><mainClass>example.fixture.Main</mainClass></manifest></archive></configuration>
      </plugin></plugins></build></project>""", encoding="ascii")

    plan = detect_plan(tmp_path)
    assert plan.mode == "cli" and plan.image == "maven:3-eclipse-temurin-25-noble"
    assert plan.run == ["java", "-jar", MAVEN_APP] and not plan.auto_port
    with pytest.raises(source.BuildError, match="required to select"):
        BuildPlan.parse({**plan.to_dict(), "build": []}, tmp_path)


def test_missing_wsl_docker_integration_reports_how_to_enable_the_engine(monkeypatch):
    from autoyou_agents.app_builder_agent import runner

    monkeypatch.setattr(runner, "docker_executable", lambda: "/usr/bin/docker")
    monkeypatch.setattr(runner, "run_command", lambda *args, **kwargs: (1, "Activate the WSL integration in Docker Desktop settings."))
    monkeypatch.delenv(runner.DOCKER_SOCKET_ENV, raising=False)
    monkeypatch.delenv(runner.PREVIEW_NETWORK_ENV, raising=False)
    with pytest.raises(runner.RuntimeUnavailable, match="WSL integration for this distro"):
        DockerRunner("1" * 24)


def test_wsl_resolves_the_linux_cli_behind_the_windows_shim(monkeypatch):
    from autoyou_agents.app_builder_agent import runner

    monkeypatch.setattr(runner, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setenv("WSL_DISTRO_NAME", "Fixture")
    desktop_shim = "/mnt/c/Program Files/Docker/Docker/resources/bin/docker"
    commands = {("docker", None): desktop_shim, ("docker.exe", None): desktop_shim + ".exe",
                ("docker", os.defpath): "/usr/bin/docker"}
    monkeypatch.setattr(runner.shutil, "which", lambda name, *, path=None: commands[(name, path)])
    assert runner.docker_executable() == "/usr/bin/docker"


@pytest.mark.parametrize("native_cli", [None, "/usr/bin/docker"])
@pytest.mark.parametrize("cold", [False, True])
def test_wsl_uses_windows_docker_when_its_default_socket_is_missing(tmp_path, monkeypatch, native_cli, cold):
    from autoyou_agents.app_builder_agent import runner

    monkeypatch.setattr(runner, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setenv("WSL_DISTRO_NAME", "Fixture")
    for name in ("DOCKER_HOST", "DOCKER_CONTEXT", runner.DOCKER_SOCKET_ENV, runner.PREVIEW_NETWORK_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(runner, "docker_executable", lambda: native_cli)
    monkeypatch.setattr(runner, "Path", lambda _: tmp_path / "missing.sock")
    windows_cli = "/mnt/c/Program Files/Docker/Docker/resources/bin/docker.exe"
    monkeypatch.setattr(runner.shutil, "which", lambda name: windows_cli if name == "docker.exe" else None)
    starts = []

    def command(argv, **_):
        executable, *arguments = argv
        if executable == native_cli:
            if arguments == ["context", "show"]:
                return 0, "default"
            assert arguments[:3] == ["context", "inspect", "default"]
            return 0, "unix:///var/run/docker.sock"
        assert executable == windows_cli
        if arguments == ["context", "show"]:
            return 0, "desktop-linux"
        if arguments[:3] == ["context", "inspect", "desktop-linux"]:
            return 0, "npipe:////./pipe/dockerDesktopLinuxEngine"
        if arguments == ["desktop", "status", "--format", "json"]:
            return 1, "Could not retrieve status. Is Docker Desktop running?"
        if arguments == ["desktop", "start", "--detach"]:
            starts.append(executable)
            return 0, ""
        assert arguments[:3] == ["--context", "desktop-linux", "version"]
        if cold and not starts:
            return 1, "Docker Engine is unreachable."
        return 0, "linux 29.7.2"

    monkeypatch.setattr(runner, "run_command", command)
    monkeypatch.delenv("AUTOYOU_TEST_ROOT", raising=False)
    engine = DockerRunner("1" * 24, start_engine=True)
    assert engine.wsl_windows_cli
    assert engine.cli == [windows_cli, "--context", "desktop-linux"]
    assert starts == ([windows_cli] if cold else [])


@pytest.mark.parametrize(("platform", "transport", "state", "start_engine", "ready"), [
    ("win32", "npipe:////./pipe/dockerDesktopLinuxEngine", "stopped", True, True),
    ("win32", "npipe:////./pipe/dockerDesktopLinuxEngine", "stopped", False, False),
    ("darwin", "unix:///var/run/docker.sock", "starting", True, True),
    ("linux", "unix:///home/fixture/.docker/desktop/docker.sock", "stopped", True, False),
    ("linux", "unix:///run/user/1000/docker.sock", None, True, False),
    ("wsl", "unix:///mnt/wsl/docker-desktop/shared-sockets/guest-services/docker.sock", "stopped", True, True),
])
def test_desktop_start_waits_for_the_selected_engine(monkeypatch, platform, transport, state, start_engine, ready):
    class FixturePath(PurePosixPath):
        @classmethod
        def home(cls):
            return cls("/home/fixture")

        def resolve(self):
            if platform == "darwin" and self == PurePosixPath("/var/run/docker.sock"):
                return self.home() / ".docker/run/docker.sock"
            return self

    monkeypatch.setattr(runtime, "sys", SimpleNamespace(platform="linux" if platform == "wsl" else platform))
    monkeypatch.setattr(runtime, "Path", FixturePath)
    for name in ("DOCKER_HOST", "DOCKER_CONTEXT", "WSL_DISTRO_NAME", runtime.DOCKER_SOCKET_ENV,
                 runtime.PREVIEW_NETWORK_ENV):
        monkeypatch.delenv(name, raising=False)
    if platform == "wsl":
        monkeypatch.setenv("WSL_DISTRO_NAME", "Fixture")
        monkeypatch.setattr(runtime.shutil, "which", lambda name: name if name == "docker.exe" else None)
    docker = "docker.exe" if platform == "win32" else "docker"
    launcher = "docker.exe" if platform == "wsl" else docker
    monkeypatch.setattr(runtime, "docker_executable", lambda: docker)
    selected = [docker, "--host", transport]
    monkeypatch.setenv("DOCKER_HOST", transport)
    now = 0

    def advance(delay):
        nonlocal now
        now += delay

    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: now, sleep=advance))
    probes = []
    desktop_calls = []

    def command(argv, *, timeout):
        if argv[:3] == selected:
            assert argv[3:5] == ["version", "--format"]
            assert 0 < timeout <= 15
            probes.append(now)
            return (0, "linux 29.7.2") if ready and now >= 1 else (1, "Engine unavailable")
        assert argv[:2] == [launcher, "desktop"]
        desktop_calls.append(argv[2:])
        if argv[2:] == ["status", "--format", "json"]:
            return 0, json.dumps({"Status": state})
        assert argv[2:] == ["start", "--detach"]
        return 0, ""

    monkeypatch.setattr(runtime, "run_command", command)
    monkeypatch.delenv("AUTOYOU_TEST_ROOT", raising=False)
    if ready:
        assert DockerRunner("1" * 24, start_engine=start_engine).cli == selected
        assert probes == [0, 0, 1]
    else:
        waits = start_engine and state is not None
        error = "did not become ready" if waits else "Docker is unavailable"
        with pytest.raises(runtime.RuntimeUnavailable, match=error):
            DockerRunner("1" * 24, start_engine=start_engine)
        assert now == (runtime.DESKTOP_STARTUP_TIMEOUT if waits else 0)
    expected = [["status", "--format", "json"]] if start_engine and state is not None else []
    if expected and state == "stopped":
        expected.append(["start", "--detach"])
    assert desktop_calls == expected


def test_isolated_package_does_not_start_docker_desktop(tmp_path, monkeypatch):
    host = "npipe:////./pipe/dockerDesktopLinuxEngine"
    monkeypatch.setenv("AUTOYOU_TEST_ROOT", str(tmp_path))
    for name in ("DOCKER_CONTEXT", "WSL_DISTRO_NAME", runtime.DOCKER_SOCKET_ENV, runtime.PREVIEW_NETWORK_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DOCKER_HOST", host)
    monkeypatch.setattr(runtime, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(runtime, "docker_executable", lambda: "docker.exe")

    def command(argv, **_):
        assert argv[:4] == ["docker.exe", "--host", host, "version"]
        return 1, "Engine unavailable"

    monkeypatch.setattr(runtime, "run_command", command)
    with pytest.raises(runtime.RuntimeUnavailable, match="Docker is unavailable"):
        DockerRunner("1" * 24, start_engine=True)


@pytest.mark.parametrize("configured_host", [None, "unix:///run/user/1000/docker.sock"])
def test_wsl_preserves_its_existing_docker_engine(monkeypatch, configured_host):
    from autoyou_agents.app_builder_agent import runner

    monkeypatch.setattr(runner, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setenv("WSL_DISTRO_NAME", "Fixture")
    for name in ("DOCKER_HOST", "DOCKER_CONTEXT", runner.DOCKER_SOCKET_ENV, runner.PREVIEW_NETWORK_ENV):
        monkeypatch.delenv(name, raising=False)
    if configured_host:
        monkeypatch.setenv("DOCKER_HOST", configured_host)
    monkeypatch.setattr(runner, "docker_executable", lambda: "/usr/bin/docker")
    monkeypatch.setattr(runner, "Path", lambda _: SimpleNamespace(is_socket=lambda: True))
    monkeypatch.setattr(runner.shutil, "which", lambda _: pytest.fail("Native Docker is available"))
    options = ["--host", configured_host] if configured_host else ["--context", "default"]

    def command(argv, **_):
        assert argv[0] == "/usr/bin/docker"
        if argv[1:] == ["context", "show"]:
            return 0, "default"
        if argv[1:4] == ["context", "inspect", "default"]:
            return 0, "unix:///var/run/docker.sock"
        assert argv[1:4] == [*options, "version"]
        return 0, "linux 29.7.2"

    monkeypatch.setattr(runner, "run_command", command)
    engine = DockerRunner("1" * 24)
    assert not engine.wsl_windows_cli
    assert engine.cli == ["/usr/bin/docker", *options]


@pytest.mark.asyncio
@pytest.mark.parametrize("repair", [False, True])
async def test_planner_reuses_the_chat_models_window_and_retains_diagnostics(tmp_path, monkeypatch, repair):
    from autoyou_agents import model_config
    from shared import ollama_gateway

    for name in ("package.json", "pyproject.toml", "requirements.txt", "dockerfile"):
        (tmp_path / name).write_text("Long fixture documentation. " * 500)
    (tmp_path / "README.md").write_text(
        "# Fixture app\n\n" + "Long fixture introduction. " * 500
        + "\n\n## Setup\n\n```sh\npython scripts/initialize.py --label 'fixture ready'\n```"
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
    setup_command = ["python", "scripts/initialize.py", "--label", "fixture ready"]
    setup_step = {"program": setup_command[0], "args": setup_command[1:]}

    async def chat(**request):
        calls.append(request)
        if repair:
            return {"response": json.dumps({"port": 8123, "setup": [setup_step], "run": None})}
        return {"response": json.dumps({"stack": "python", "mode": "web", "port": 8123,
                                        "run": {"program": command[0], "args": command[1:]},
                                        "setup": [setup_step]})}

    monkeypatch.setattr(ollama_gateway, "probe_ollama", probe)
    monkeypatch.setattr(ollama_gateway, "call_ollama_gateway", chat)
    prior = BuildPlan("python", "web", run=command) if repair else None
    plan = await suggested_plan(tmp_path, prior, "Fixture initialization was skipped.", "Fixture repair.")
    assert plan.mode == "web" and plan.run == command and plan.port == 8123
    assert plan.setup == [setup_command]
    assert len(calls) == 1 and calls[0]["model"] == "synthetic:3b"
    assert calls[0]["options"]["num_ctx"] == 2048
    assert calls[0]["response_format"]["properties"]["port"]["type"] == "integer"
    assert ("run" in calls[0]["response_format"]["required"]) == (not repair)
    assert ("setup" in calls[0]["response_format"]["required"]) == (not repair)
    user_content = calls[0]["messages"][-1]["content"]
    assert "Fixture initialization was skipped." in user_content and "Fixture repair." in user_content
    assert "python scripts/initialize.py --label 'fixture ready'" in user_content
    assert "python scripts/fixture.py --port 8123" in user_content
    assert len(user_content) < 5500


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["valid", "wrong_member", "mislabeled_runtime", "workspace_relative_script", "app_relative_script"])
async def test_model_plans_the_linked_workspace_app_from_its_own_readme(tmp_path, monkeypatch, case):
    from autoyou_agents import model_config
    from shared import ollama_gateway

    selected = tmp_path / "apps/site"
    sibling = tmp_path / "apps/other"
    for member in (selected, sibling):
        member.mkdir(parents=True)
        (member / "package.json").write_text('{"name":"' + member.name + '"}', encoding="ascii")
    (tmp_path / "package.json").write_text('{"private":true,"packageManager":"pnpm@10.33.0"}', encoding="ascii")
    (tmp_path / ".node-version").write_text("24.13.0\n", encoding="ascii")
    (tmp_path / "pnpm-workspace.yaml").write_text('packages: ["apps/*"]\n', encoding="ascii")
    (tmp_path / "pnpm-lock.yaml").write_text('lockfileVersion: "9.0"\n', encoding="ascii")
    (tmp_path / "README.md").write_text("## Start\nRun `pnpm run start-other`.\n", encoding="ascii")
    (selected / "README.md").write_text("## Start\nRun `pnpm run serve-local` to start the HTTP server.\n", encoding="ascii")
    script = "apps/site/server.cjs"
    if case in {"workspace_relative_script", "app_relative_script"}:
        (tmp_path / script).touch()
    if case == "app_relative_script":
        (selected / script).parent.mkdir(parents=True)
        (selected / script).touch()

    async def probe(_base):
        return {"models": ["synthetic:3b"]}

    async def chat(**request):
        notes = request["messages"][-1]["content"]
        assert "apps/site" in notes and "pnpm run serve-local" in notes
        assert "pnpm run start-other" not in notes
        payload = {"stack": "node", "mode": "web", "port": 8000,
                   "run": {"program": "pnpm", "args": ["run", "serve-local"]}, "install": None}
        if case == "wrong_member":
            payload["workdir"] = "apps/other"
        if case == "mislabeled_runtime":
            payload.update(stack="python", mode="cli", runtime_version="3.12")
        if case in {"workspace_relative_script", "app_relative_script"}:
            payload["run"] = {"program": "node", "args": [script, "--quiet"]}
        return {"response": json.dumps(payload)}

    monkeypatch.setattr(model_config, "resolve_ollama_num_ctx", lambda _: (2048, "fixture"))
    monkeypatch.setattr(ollama_gateway, "probe_ollama", probe)
    monkeypatch.setattr(ollama_gateway, "call_ollama_gateway", chat)
    if case == "wrong_member":
        with pytest.raises(InvalidModelPlan, match="selected workspace app"):
            await suggested_plan(tmp_path, None, workspace_member="apps/site")
    else:
        plan = await suggested_plan(tmp_path, None, workspace_member="apps/site")
        assert plan.stack == "node" and plan.mode == "web"
        assert plan.workdir == "apps/site" and plan.install_workdir == "."
        assert plan.package_manager == "pnpm@10.33.0" and plan.install == ["pnpm", "install", "--frozen-lockfile"]
        if case == "workspace_relative_script":
            assert plan.run == ["node", "server.cjs", "--quiet"]
        elif case == "app_relative_script":
            assert plan.run == ["node", script, "--quiet"]
        else:
            assert plan.run == ["pnpm", "run", "serve-local"]
        assert plan.auto_port and plan.runtime_version == "24.13.0"


@pytest.mark.asyncio
@pytest.mark.parametrize("pin", ["", "npm@10.8.2", "pnpm@10.33.0"])
async def test_runtime_repair_preserves_the_existing_package_manager_pin(tmp_path, monkeypatch, pin):
    from autoyou_agents import model_config
    from shared import ollama_gateway

    manager = pin.partition("@")[0] or "npm"
    run = [manager, "run", "start"]
    prior = BuildPlan("node", "web", run=run, package_manager=pin)
    monkeypatch.setattr(model_config, "resolve_ollama_num_ctx", lambda name: (4096, "fixture"))

    async def probe(_base):
        return {"models": ["synthetic:1b"]}

    async def chat(**_request):
        return {"response": json.dumps({"runtime_version": "26", "package_manager": manager})}

    monkeypatch.setattr(ollama_gateway, "probe_ollama", probe)
    monkeypatch.setattr(ollama_gateway, "call_ollama_gateway", chat)
    plan = await suggested_plan(tmp_path, prior, "Unsupported engine. This project requires Node.js 26.")
    assert plan.runtime_version == "26"
    assert plan.run == run and plan.package_manager == pin


@pytest.mark.asyncio
async def test_ollama_repair_gets_traceback_context_and_keeps_prior_edits(tmp_path, monkeypatch):
    from autoyou_agents import model_config
    from shared import ollama_gateway

    script = tmp_path / "app.py"
    script.write_bytes(b"from older_library import old_api\nold_api()\n")
    first = {"path": "app.py", "before": "older_library", "after": "newer_library"}
    second = {"path": "app.py", "before": "import old_api", "after": "import new_api as old_api"}
    prior = BuildPlan.parse({"stack": "python", "mode": "web", "run": ["python", "app.py"], "edits": [first]}, tmp_path)
    monkeypatch.setattr(model_config, "resolve_ollama_num_ctx", lambda name: (4096, "fixture"))

    async def probe(_base):
        return {"models": ["synthetic:3b"]}

    async def chat(**request):
        user_content = request["messages"][-1]["content"]
        assert "Build diagnostics" in user_content and '"path": "app.py"' in user_content
        assert "from newer_library import old_api" in user_content
        assert set(request["response_format"]["properties"]) == {"edits"}
        return {"response": json.dumps({"edits": [second]})}

    monkeypatch.setattr(ollama_gateway, "probe_ollama", probe)
    monkeypatch.setattr(ollama_gateway, "call_ollama_gateway", chat)
    repaired = await suggested_plan(tmp_path, prior, 'File "/work/app.py", line 1\nImportError: old_api')
    assert repaired.run == prior.run and len(repaired.edits) == 2
    assert edited_files(tmp_path, repaired.edits)["app.py"] == b"from newer_library import new_api as old_api\nold_api()\n"
    assert script.read_bytes() == b"from older_library import old_api\nold_api()\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("instructions", "model_mode", "schema_hint", "expected_mode", "expected_schema"),
    [
        ("The HTTP application listens on port 8000 and publishes /openapi.json.",
         "cli", "/openapi.json", "web", "/openapi.json"),
        ("The HTTP application listens on 0.0.0.0 and reads the PORT environment variable.",
         "cli", "", "web", ""),
        ("## Start the web server\n\nThe homepage is at / and the readiness endpoint is /healthz.",
         "cli", "", "web", ""),
        ("Start the HTTP server with the following command from the project directory.\n\n"
         "    python launch.py\n\nThe application listens on port 8000.",
         "cli", "", "web", ""),
        ("1. Run the local web application using this command.\n\n    python launch.py",
         "cli", "", "web", ""),
        ("To start the HTTP server, run:\n\n```bash\npython launch.py\n```",
         "cli", "", "web", ""),
        ("Start the HTTP server before running this command-line client.",
         "cli", "", "cli", ""),
        ("This command downloads a copy of /openapi.json and exits.",
         "cli", "/openapi.json", "cli", ""),
        ("The HTTP application listens on port 8000.",
         "web", "https://example.test/openapi.json", "web", ""),
    ],
)
async def test_model_schema_hints_do_not_block_a_verified_launch_plan(
    tmp_path, monkeypatch, instructions, model_mode, schema_hint, expected_mode, expected_schema,
):
    from autoyou_agents import model_config
    from shared import ollama_gateway

    (tmp_path / "README.md").write_text(f"# Fixture app\n\n## Run\n\n`python launch.py`\n\n{instructions}\n")
    monkeypatch.setattr(model_config, "resolve_ollama_num_ctx", lambda name: (4096, "fixture"))

    async def probe(_base):
        return {"models": ["synthetic:1b"]}

    async def chat(**_request):
        return {"response": json.dumps({
            "stack": "python", "mode": model_mode, "port": 8000,
            "run": {"program": "python", "args": ["launch.py"]}, "openapi_path": schema_hint,
        })}

    monkeypatch.setattr(ollama_gateway, "probe_ollama", probe)
    monkeypatch.setattr(ollama_gateway, "call_ollama_gateway", chat)
    plan = await suggested_plan(tmp_path, None)
    assert plan.mode == expected_mode and plan.openapi_path == expected_schema
    assert plan.run == ["python", "launch.py"]
    assert plan.auto_port == (model_mode == "cli" and expected_mode == "web")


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
                     "Access-Control-Request-Headers": "content-type, x-requested-with"}
        preview = client.options(path, headers=preflight)
        assert preview.status_code == 204
        assert preview.headers["access-control-allow-origin"] == "*"
        accepted = {name.strip().lower() for name in preview.headers["access-control-allow-headers"].split(",")}
        assert {"content-type", "x-requested-with"}.issubset(accepted)
        assert not {"cookie", "authorization", "origin"}.intersection(accepted)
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


def test_wsl_docker_shares_generated_service_environment_with_only_the_child(monkeypatch):
    from autoyou_agents.app_builder_agent import runner

    monkeypatch.setattr(runner, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setenv("WSL_DISTRO_NAME", "Fixture")
    monkeypatch.setenv("AUTOYOU_FIXTURE_LOCALE", "synthetic-locale")
    monkeypatch.setenv("AUTOYOU_SERVER_PASSWORD", "synthetic-admin-credential")
    inherited = "AUTOYOU_FIXTURE_LOCALE/w:POSTGRES_PASSWORD/p:AUTOYOU_SERVER_PASSWORD/w"
    monkeypatch.setenv("WSLENV", inherited)
    captured = {}

    def popen(_argv, **options):
        captured.update(options["env"])
        return SimpleNamespace(stdout=io.BytesIO(), wait=lambda **_: 0)

    monkeypatch.setattr(runner.subprocess, "Popen", popen)
    assert runner.run_command(["docker.exe", "run"], timeout=1, env={"POSTGRES_PASSWORD": "synthetic-db"}) == (0, "")
    assert captured["WSLENV"] == "AUTOYOU_FIXTURE_LOCALE/w:POSTGRES_PASSWORD/w"
    assert captured["POSTGRES_PASSWORD"] == "synthetic-db"
    assert "AUTOYOU_SERVER_PASSWORD" not in captured
    assert os.environ["WSLENV"] == inherited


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


def test_runner_refuses_to_mount_or_remove_an_unowned_or_configured_data_volume(monkeypatch):
    from autoyou_agents.app_builder_agent import runner

    engine = DockerRunner.__new__(DockerRunner)
    engine.name = "autoyou-app-" + "1" * 24
    engine.data_volume = f"{engine.name}-data"
    engine.cli = ["synthetic-docker"]
    volume = {"Name": engine.data_volume, "Driver": "local", "Scope": "local", "Options": None, "Labels": {}}
    commands = []

    def docker(*command):
        commands.append(command[:2])
        if command[:2] == ("volume", "create"):
            return engine.data_volume
        assert command[:2] == ("volume", "inspect")
        return json.dumps(volume)

    monkeypatch.setattr(engine, "docker", docker)
    monkeypatch.setattr(runner, "run_command", lambda command, **_: (0, docker(*command[1:])))
    with pytest.raises(runner.RuntimeUnavailable, match="ownership"):
        engine._data_mount_options("trusted-image")
    with pytest.raises(source.BuildError, match="ownership"):
        engine._remove("volume", engine.data_volume)
    volume["Labels"] = {runner.DOCKER_LABEL: engine.name}
    volume["Options"] = {"type": "fixture"}
    with pytest.raises(runner.RuntimeUnavailable, match="ownership"):
        engine._data_mount_options("trusted-image")
    with pytest.raises(source.BuildError, match="ownership"):
        engine._remove("volume", engine.data_volume)
    assert commands == [("volume", "create"), ("volume", "inspect"), ("volume", "inspect")] * 2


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


def test_browser_asset_preview_requires_the_owner_and_current_launch_grant(tmp_path):
    manager = builds.AppBuilds(tmp_path / "builds")
    job_id = manager.create("upload", "Fixture", 64)["id"]
    ready = manager.update(job_id, phase="ready", port=12345, fingerprint="00" * 32)
    token = manager.grant(ready)
    folder = manager.path(job_id) / browser_assets.ASSET_DIRECTORY
    folder.mkdir()
    address = "cdn.jsdelivr.net/npm/example@1.2.3/app.js"
    asset = browser_assets.parse_asset("https://" + address)
    script = b"window.fixture = true;"
    asset.cached_file(folder).write_bytes(script)
    route = f"/runtime/{job_id}/{token}/{browser_assets.ASSET_ROUTE}/"
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        response = client.get(route + address)
        assert response.status_code == 200 and response.content == script
        assert response.headers["content-type"].startswith("text/javascript")
        assert response.headers["access-control-allow-origin"] == "*"
        assert response.headers["cache-control"] == "no-store"
        head = client.head(route + address)
        assert head.status_code == 200 and not head.content
        assert client.get(route + address, headers=SHARED_REMOTE).status_code == 404
        assert client.get(route + "other.example/npm/app.js").status_code == 404
        assert client.get(route + address + "?version=fixture").status_code == 404
        assert client.get(route + address + "%23fixture").status_code == 404
        assert client.post(route + address).status_code == 405
        assert client.get(route.replace(token, "invalid") + address).status_code == 404
        manager.update(job_id, phase="queued")
        assert client.get(route + address).status_code == 404


@pytest.mark.asyncio
async def test_preview_browser_cookies_respect_the_app_host_path_and_http_only():
    jar = builds.AppCookieJar("127.0.0.1")
    app = URL("https://127.0.0.1:12345")
    document = app.with_path("/dashboard/view")
    jar.update_cookies(SimpleCookie("visible=fixture; Path=/dashboard; Secure"), document)
    jar.update_cookies(SimpleCookie("hidden=fixture; Path=/; HttpOnly; Secure"), document)

    assert jar.browser_cookie("visible", document) == "fixture"
    assert jar.browser_cookie("hidden", document) == ""
    assert jar.browser_cookie("visible", app.with_path("/other")) == ""
    assert jar.browser_cookie("visible", document.with_scheme("http")) == ""
    assert jar.browser_cookie("visible", document.with_host("other.example")) == ""


def test_preview_passes_through_html_attachments_as_downloads(tmp_path, monkeypatch):
    manager = builds.AppBuilds(tmp_path / "builds")
    job_id = manager.create("upload", "Fixture", 64)["id"]
    ready = manager.update(job_id, phase="ready", port=12345, fingerprint="00" * 32)
    route = f"/runtime/{job_id}/{manager.grant(ready)}/export"
    exported = b'<html><head><title>Export</title></head><body><img src="/plot.png"></body></html>'

    @asynccontextmanager
    async def upstream(_session, _method, _target, **_options):
        async def chunks(_size):
            yield exported

        headers = CIMultiDict({"content-type": "text/html", "content-disposition": 'attachment; filename="report.html"'})
        yield SimpleNamespace(status=200, content_type="text/html", content=SimpleNamespace(iter_chunked=chunks), headers=headers)

    monkeypatch.setattr(website.aiohttp.ClientSession, "request", upstream)
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        response = client.get(route)
        assert response.status_code == 200 and response.content == exported
        assert response.headers["content-disposition"] == 'attachment; filename="report.html"'
        assert "content-disposition" in response.headers["access-control-expose-headers"].split(", ")
        assert "allow-same-origin" not in response.headers["content-security-policy"]
        assert client.get(route, headers=SHARED_REMOTE).status_code == 404


@pytest.mark.parametrize(("mode", "reported_document", "asset_directory"), [
    ("static", "/index.html", ""),
    ("static", "/guide/start%20here/index.html", "guide/start%20here/"),
    ("static", "//outside.example/other/page.html", "tickets/"),
    ("static", "/%2e%2e/index.html", "tickets/"),
    ("web", "/index.html", "tickets/"),
])
def test_preview_resolves_relative_assets_from_the_managed_document(tmp_path, monkeypatch, mode, reported_document,
                                                                    asset_directory):
    manager = builds.AppBuilds(tmp_path / "builds")
    job_id = manager.create("upload", "Fixture", 64)["id"]
    ready = manager.update(job_id, phase="ready", port=12345, fingerprint="00" * 32,
                           plan={"stack": "node", "mode": mode})
    route = f"/runtime/{job_id}/{manager.grant(ready)}/"
    prefix = website.BASE.rstrip("/") + route

    @asynccontextmanager
    async def upstream(_session, _method, _target, **_options):
        async def chunks(_size):
            yield b'<html><head><script src="./assets/entry.js"></script></head></html>'

        headers = CIMultiDict({"Content-Type": "text/html", "Content-Location": reported_document})
        yield SimpleNamespace(status=200, content_type="text/html", content=SimpleNamespace(iter_chunked=chunks), headers=headers)

    monkeypatch.setattr(website.aiohttp.ClientSession, "request", upstream)
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        page = client.get(route + "tickets/active")
        assert page.status_code == 200
        assert f'<base href="{prefix}{asset_directory}">' in page.text
        assert "content-location" not in page.headers
        assert "allow-same-origin" not in page.headers["content-security-policy"]


def test_htmx_preview_relays_fragments_events_and_app_scoped_navigation(tmp_path, monkeypatch):
    manager = builds.AppBuilds(tmp_path / "builds")
    job_id = manager.create("upload", "Fixture", 64)["id"]
    ready = manager.update(job_id, phase="ready", port=12345, fingerprint="00" * 32)
    route = f"/runtime/{job_id}/{manager.grant(ready)}/"
    prefix = website.BASE.rstrip("/") + route
    sent = []

    async def body(_size):
        yield b'<div><a href="/items">Updated</a></div>'

    @asynccontextmanager
    async def upstream(_session, method, target, *, headers, **_options):
        sent.append((method, target, headers))
        yield SimpleNamespace(status=200, content_type="text/html", content=SimpleNamespace(iter_chunked=body),
                              headers={"hx-trigger": "updated", "hx-retarget": "#items",
                                       "hx-push-url": "../items/list?view=next", "hx-replace-url": "false",
                                       "hx-location": '{"path":"/items/new%20item","target":"#items"}',
                                       "hx-redirect": "https://other.example/items", "set-cookie": "app=fixture"})

    monkeypatch.setattr(website.aiohttp.ClientSession, "request", upstream)
    request_headers = {
        "origin": "null", "hx-request": "true", "hx-target": "items",
        "hx-current-url": f"http://127.0.0.1:8067{prefix}work/edit?draft=1",
        "x-csrftoken": "app-fixture", "authorization": "Bearer host-fixture", "cookie": "host=fixture",
    }
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        preflight = client.options(route + "save", headers={"Origin": "null", "Access-Control-Request-Method": "PUT"})
        assert preflight.status_code == 204
        permitted = set(preflight.headers["access-control-allow-headers"].split(", "))
        assert {"hx-request", "hx-current-url", "hx-target", "x-csrftoken"} <= permitted
        assert {"connect-protocol-version", "connect-timeout-ms"} <= permitted
        assert not permitted & {"authorization", "cookie", "origin"}
        assert "access-control-allow-credentials" not in preflight.headers
        response = client.put(route + "save", headers=request_headers)
        assert response.text == f'<div><a href="{prefix}items">Updated</a></div>'
        assert response.headers["hx-trigger"] == "updated"
        assert response.headers["hx-retarget"] == "#items"
        assert response.headers["hx-push-url"] == prefix + "items/list?view=next"
        assert response.headers["hx-replace-url"] == "false"
        assert json.loads(response.headers["hx-location"]) == {"path": prefix + "items/new%20item", "target": "#items"}
        assert "hx-redirect" not in response.headers
        assert "set-cookie" not in response.headers
        assert "hx-trigger" in response.headers["access-control-expose-headers"].split(", ")
        assert "allow-same-origin" not in response.headers["content-security-policy"]
        assert sent == [("PUT", "https://127.0.0.1:12345/save", {
            "accept": "*/*", "hx-request": "true", "hx-target": "items", "x-csrftoken": "app-fixture",
            "hx-current-url": "https://127.0.0.1:12345/work/edit?draft=1",
        })]
        assert client.put(route + "save", headers={**request_headers, "hx-current-url": "http://host.invalid/admin"}).status_code == 200
        assert "hx-current-url" not in sent[-1][2]
        assert website.APP_AUTHORIZATION_HEADER in permitted
        scoped = {**request_headers, website.APP_AUTHORIZATION_HEADER: "Bearer app-fixture"}
        assert client.put(route + "save", headers=scoped).status_code == 200
        assert sent[-1][2]["authorization"] == "Bearer app-fixture"
        assert website.APP_AUTHORIZATION_HEADER not in sent[-1][2]
        assert client.put(route + "save", headers={**request_headers, **SHARED_REMOTE}).status_code == 404
        page = client.get(route)
        assert f'<base href="{prefix}">' in page.text
        assert "hx-trigger" not in page.headers


def test_preview_rebases_credentialed_absolute_rpc_requests(tmp_path, monkeypatch):
    from fastapi import FastAPI

    playwright_api = pytest.importorskip("playwright.sync_api")
    manager = builds.AppBuilds(tmp_path / "builds")
    job_id = manager.create("upload", "Fixture", 64)["id"]
    ready = manager.update(job_id, phase="ready", port=12345, fingerprint="00" * 32)
    token = manager.grant(ready)
    forwarded = []
    document = b"""<!doctype html><head><title>Fixture</title></head><div id="result"></div><script>
    const redirect = new URLSearchParams({redirect: location.pathname + "notes?show=recent#test"}).get("redirect");
    const url = location.origin + "/rpc";
    const headers = {"connect-protocol-version": "1", "content-type": "application/json"};
    fetch(new Request(url, {method: "POST", credentials: "include", headers, body: "{}"}))
      .then(reply => reply.text()).then(first => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST", url);
        xhr.withCredentials = true;
        for (const [name, value] of Object.entries(headers)) xhr.setRequestHeader(name, value);
        xhr.onload = () => result.textContent = first + " " + xhr.responseText + " " + redirect;
        xhr.onerror = () => result.textContent = "XHR failed";
        xhr.send("{}");
      }).catch(error => result.textContent = error.message);
    </script>"""

    @asynccontextmanager
    async def upstream(_session, method, target, *, headers, **_options):
        async def chunks(_size):
            yield document if method == "GET" else b"saved"

        if method == "POST":
            forwarded.append((target, headers))
        media = "text/html" if method == "GET" else "text/plain"
        yield SimpleNamespace(status=200, content_type=media, content=SimpleNamespace(iter_chunked=chunks),
                              headers={"content-type": media})

    monkeypatch.setattr(website.aiohttp.ClientSession, "request", upstream)
    mounted = FastAPI()
    mounted.mount(website.BASE.rstrip("/"), website.create_app(manager))
    with playwright_api.sync_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            pytest.skip("requires the optional Playwright Chromium browser")
        with serve(mounted) as port, playwright.chromium.launch() as browser:
            browser_page = browser.new_page()
            browser_page.goto(f"http://127.0.0.1:{port}{website.BASE}runtime/{job_id}/{token}/")
            playwright_api.expect(browser_page.locator("#result")).to_have_text("saved saved /notes?show=recent#test")
    assert len(forwarded) == 2
    assert all(target == "https://127.0.0.1:12345/rpc" for target, _ in forwarded)
    assert all(headers["connect-protocol-version"] == "1" and "cookie" not in headers for _, headers in forwarded)


@pytest.mark.parametrize("native_picker", [False, True], ids=["browser-folder", "ios-files-picker"])
def test_paired_browser_resumes_folder_upload_after_reopening(tmp_path, monkeypatch, native_picker):
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse

    from autoyou_agents.shared_tools import scheduler_mission_control

    playwright_api = pytest.importorskip("playwright.sync_api")
    project = tmp_path / "Fixture"
    (project / "data").mkdir(parents=True)
    (project / "index.html").write_text("<!doctype html><h1>Project recovered</h1>", encoding="utf-8")
    contents = hashlib.shake_256(b"app-builder-transfer-fixture").digest(96 * 1024)
    (project / "data" / "sample.bin").write_bytes(contents)
    manager = builds.AppBuilds(tmp_path / "builds")

    def authenticated(*_args):
        return {"authenticated": True}

    monkeypatch.setattr(website, "_describe_chat_auth_state", authenticated)
    monkeypatch.setattr(scheduler_mission_control, "_describe_chat_auth_state", authenticated)
    mounted = FastAPI()
    mounted.mount(website.BASE.rstrip("/"), website.create_app(manager))
    interrupted_link = threading.Event()
    interrupted_link.set()

    @mounted.middleware("http")
    async def interrupt_upload(request: Request, call_next):
        if (interrupted_link.is_set() and request.method == "PUT" and request.url.path.endswith("/upload")
                and request.query_params.get("offset") != "0"):
            return JSONResponse({"detail": "Connection interrupted."}, status_code=503)
        return await call_next(request)

    with playwright_api.sync_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            pytest.skip("requires the optional Playwright Chromium browser")
        with serve(mounted) as port, playwright.chromium.launch() as browser:
            context = browser.new_context(extra_http_headers=OWN_REMOTE)
            url = f"http://127.0.0.1:{port}{website.BASE}"
            checkpoint = source.REMOTE_UPLOAD_CHUNK_BYTES
            if native_picker:
                archive = io.BytesIO()
                with zipfile.ZipFile(archive, "w") as package:
                    for file in project.rglob("*"):
                        if file.is_file():
                            package.write(file, file.relative_to(tmp_path).as_posix())
                encoded = json.dumps(base64.b64encode(archive.getvalue()).decode("ascii"))
                context.add_init_script(f"""
                    const fixture = atob({encoded});
                    const handle = "a".repeat(32);
                    window.projectFolderCalls = [];
                    window.webkit = {{messageHandlers: {{autoyouAppBuilderFolder: {{postMessage: async (request) => {{
                        window.projectFolderCalls.push(request);
                        if (request.op === "pick") {{
                            return window.cancelProjectFolder ? null : {{handle, size: fixture.length, name: "Fixture.zip"}};
                        }}
                        if (request.handle !== handle) throw new Error("Unexpected folder handle");
                        if (request.op === "read") return btoa(fixture.slice(request.offset, request.offset + request.length));
                        if (request.op === "release") return true;
                        throw new Error("Unexpected folder operation");
                    }}}}}}}};
                """)
            first = context.new_page()
            first.goto(url)
            if native_picker:
                first.evaluate("document.querySelector('#choose-folder').click()")
                assert first.evaluate("window.projectFolderCalls") == []
                first.evaluate("window.cancelProjectFolder = true")
                first.get_by_role("button", name="Choose folder").click()
                playwright_api.expect(first.get_by_role("button", name="Choose folder")).to_be_enabled()
                assert manager.list() == []
                first.evaluate("window.cancelProjectFolder = false")
            with first.expect_response(f"**/upload?offset={checkpoint}") as unavailable:
                if native_picker:
                    first.get_by_role("button", name="Choose folder").click()
                else:
                    first.locator("#folder-input").set_input_files(str(project))
            assert unavailable.value.status == 503
            interrupted, = manager.list()
            assert interrupted["phase"] == "uploading" and interrupted["uploaded"] == checkpoint
            if not native_picker:
                first.evaluate("""uploadCache(({source, ...saved}) => ({...saved, blob: source}))""")
            first.close()

            def different_computer(route):
                response = route.fetch()
                data = response.json()
                for build in data["builds"]:
                    build["upload_receipt"] = "0" * 64
                route.fulfill(response=response, json=data)

            other = context.new_page()
            wrong_computer_requests = []

            def record_writes(request):
                if request.method in {"POST", "PUT"}:
                    wrong_computer_requests.append(request.method)

            other.on("request", record_writes)
            other.route("**/api/builds?capabilities=true", different_computer)
            other.goto(url)
            other.wait_for_load_state("networkidle")
            with other.expect_response("**/api/builds?capabilities=true"):
                pass
            assert wrong_computer_requests == []
            if native_picker:
                assert other.evaluate("window.projectFolderCalls") == []
            assert manager.list()[0]["uploaded"] == checkpoint
            other.close()

            interrupted_link.clear()
            resumed = context.new_page()
            with resumed.expect_response(f"**/upload?offset={checkpoint}") as next_chunk:
                resumed.goto(url)
            assert next_chunk.value.status == 200
            assert next_chunk.value.json() == {"uploaded": checkpoint * 2}
            playwright_api.expect(resumed.get_by_role("link", name="Open app")).to_be_visible()
            playwright_api.expect(resumed.locator("#notice")).to_have_text("Project submitted. Track it in Your builds.")
            assert resumed.evaluate("uploadCache()") is None
            if native_picker:
                calls = resumed.evaluate("window.projectFolderCalls")
                reads = [call for call in calls if call["op"] == "read"]
                assert reads[0]["offset"] == checkpoint
                assert all(0 < call["length"] <= checkpoint for call in reads)
                assert [call["op"] for call in calls] == ["read"] * len(reads) + ["release"]
            resumed.get_by_role("link", name="Open app").click()
            playwright_api.expect(resumed.frame_locator("iframe").get_by_role("heading", name="Project recovered")).to_be_visible()

    job, = manager.list()
    assert job["id"] == interrupted["id"] and job["model_calls"] == 0
    assert (manager.path(job["id"]) / "source/Fixture/data/sample.bin").read_bytes() == contents


def test_removing_a_partial_upload_blocks_resume_and_finish(tmp_path, monkeypatch):
    manager = builds.AppBuilds(tmp_path / "builds")
    job_id = manager.create("upload", "Fixture", 1)["id"]
    manager.upload(job_id, 0, b"x")
    start_removal = threading.Event()
    finish_removal = threading.Event()
    remove_tree = manager._remove_tree

    def wait_to_remove(path):
        start_removal.set()
        assert finish_removal.wait(timeout=5)
        remove_tree(path)

    monkeypatch.setattr(manager, "_remove_tree", wait_to_remove)

    async def remove_while_reconnecting():
        removal = asyncio.create_task(manager.remove(job_id))
        try:
            assert await asyncio.to_thread(start_removal.wait, 5)
            with pytest.raises(source.BuildError, match="being removed"):
                manager.upload(job_id, 0, b"x")
            with pytest.raises(source.BuildError, match="being removed"):
                manager.finish_upload(job_id)
        finally:
            finish_removal.set()
            await removal

    asyncio.run(remove_while_reconnecting())
    assert manager.list() == []


def test_browser_storage_is_bounded_and_scoped_to_one_launch(tmp_path):
    manager = builds.AppBuilds(tmp_path / "builds")
    job_id = manager.create("upload", "Fixture", 64)["id"]
    ready = manager.update(job_id, phase="ready", port=12345, fingerprint="00" * 32)
    first, second = manager.grant(ready), manager.grant(ready)
    route = f"/runtime/{job_id}/{first}/{website.PREVIEW_STORAGE_ROUTE}"
    value = {"localStorage": {"app": "fixture"}, "sessionStorage": {"mode": "test"}}
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        assert client.post(route, json=value).status_code == 204
        assert client.post(route, headers=SHARED_REMOTE, json=value).status_code == 404
        assert client.post(route, json={"localStorage": {"app": 5}}).status_code == 400
        assert client.post(route, json={"localStorage": {"app": "z" * website.PREVIEW_STORAGE_LIMIT}}).status_code == 413
        assert manager.preview_session(first).storage == value
        assert manager.preview_session(second).storage == {}
        manager.update(job_id, phase="queued")
        assert client.post(route, json=value).status_code == 404


def test_initial_login_is_available_to_the_owner_of_a_ready_fastapi_app(tmp_path, monkeypatch):
    manager = builds.AppBuilds(tmp_path / "builds")
    job_id = manager.create("upload", "Fixture", 64)["id"]
    generated = fastapi_credentials(manager.path(job_id), create=True)
    path = "/api/builds/" + job_id
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        assert client.post(path + "/initial-login").status_code == 404
        manager.update(job_id, phase="ready", plan={"framework": "fastapi-project", "mode": "web"},
                       agent={"launch_path": website.BASE + f"apps/{job_id}/", "agent_name": "fixture_app"})
        assert client.post(path + "/initial-login", headers=SHARED_REMOTE).status_code == 403
        response = client.post(path + "/initial-login")
        assert response.status_code == 200
        assert response.json() == {"email": "owner@example.com", "password": generated["password"]}
        assert response.headers["cache-control"] == "no-store"
        assert generated["password"] not in client.get(path).text
        assert generated["signing_key"] not in response.text


@pytest.mark.parametrize("recover_from_snapshot", [False, True], ids=["warm-restart", "snapshot-restore"])
def test_upload_retry_publishes_and_restart_invalidates_preview(tmp_path, monkeypatch, recover_from_snapshot):
    from autoyou_page_service import AutoYouPageService

    operations = []
    engine_checks = []
    snapshot = {"archive": "prepared-0123456789abcdef.tar.gz"}

    class Runner:
        def __init__(self, _job_id, *, start_engine=False):
            engine_checks.append(start_engine)

        def prepare(self, project, plan, _workspace, _update):
            operations.append("prepare")
            assert (project / "index.html").read_text() == "Ready"
            assert plan.mode == "static"

        def cache_build(self, _workspace):
            return snapshot.copy()

        def launch(self, _plan, workspace):
            (workspace / "relay.pem").touch()
            return AppEndpoint(12345, "00" * 32)

        def restart(self, plan, workspace):
            operations.append("restart")
            if recover_from_snapshot:
                raise source.BuildError("The running fixture lost one of its startup files.")
            return self.launch(plan, workspace)

        def restore(self, plan, workspace, cache):
            operations.append("restore")
            assert cache == snapshot
            return self.launch(plan, workspace)

        def clean(self, *, remove_data=False):
            pass

        def running(self, port, *, service_kinds=()):
            return port == 12345

    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(builds, "DockerRunner", Runner)
    monkeypatch.setattr(builds, "verify_http", lambda *_: True)
    monkeypatch.setattr(builds, "builds_root", lambda: manager.root)
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    payload = folder_upload({
        "Fixture/README.md": b"Open index.html",
        "Fixture/index.html": b"Ready",
        "Fixture/autoyou.app.json": b'{"stack":"python","mode":"static","install":["python","--version"]}',
    })
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        upload = {"kind": "upload", "source": "Fixture", "size": len(payload), "upload_key": "b" * 32}
        capabilities = "/api/builds?capabilities=true"
        assert client.get(capabilities).json()["idempotent_uploads"] is True
        assert client.get(capabilities).json()["upload_chunk_bytes"] == source.REMOTE_UPLOAD_CHUNK_BYTES
        assert client.post("/api/builds", json={**upload, "upload_key": "../invalid"}).status_code == 422
        created = client.post("/api/builds", json=upload)
        assert created.status_code == 202
        assert created.json()["upload_chunk_bytes"] == 32 * 1024
        assert "upload_key" not in created.json()
        receipt = created.json()["upload_receipt"]
        assert re.fullmatch("[0-9a-f]{64}", receipt)
        cached_job, = client.get(capabilities).json()["builds"]
        assert cached_job["upload_receipt"] == receipt and "upload_key" not in cached_job
        assert "upload_receipt" not in client.get("/api/builds").json()["builds"][0]
        assert client.get(capabilities, headers=SHARED_REMOTE).status_code == 403
        job_id = created.json()["id"]
        path = f"/api/builds/{job_id}"
        first = client.put(f"{path}/upload?offset=0", content=payload[:8])
        assert first.json() == {"uploaded": 8}
        repeated_start = client.post("/api/builds", json=upload)
        assert repeated_start.status_code == 202
        assert repeated_start.json()["id"] == job_id and repeated_start.json()["uploaded"] == 8
        assert client.post("/api/builds", json={**upload, "size": len(payload) - 1}).status_code == 422
        duplicate = client.put(f"{path}/upload?offset=0", content=payload[:8])
        assert duplicate.status_code == 409 and duplicate.json()["uploaded"] == 8
        assert client.post(f"{path}/finish").status_code == 422
        assert client.put(f"{path}/upload?offset=8", content=payload[8:]).status_code == 200
        assert client.post(f"{path}/finish").status_code == 202
        job = wait_ready(client, path)
        assert client.post(f"{path}/finish").json()["id"] == job_id
        assert "upload_receipt" not in client.get(capabilities).json()["builds"][0]
        assert len(client.get("/api/builds").json()["builds"]) == 1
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
        assert operations == (["prepare", "restart", "restore"] if recover_from_snapshot else ["prepare", "restart"])
        assert client.get(f"/runtime/{job_id}/{token}/").status_code == 404
        assert client.delete(path).json() == {"removed": True}
        assert builds.catalog_entries() == []
        assert engine_checks.count(True) == 2
        assert False in engine_checks


def test_harness_archive_resume_checks_the_bytes_and_keeps_the_initial_plan(tmp_path, monkeypatch):
    archive = io.BytesIO()
    content = hashlib.shake_256(b"harness transfer fixture").digest(70 * 1024)
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("Harness Fixture/README.md", "Serve the files in the public directory.")
        package.writestr("Harness Fixture/public/index.html", "<!doctype html><main>Harness fixture</main>")
        package.writestr("Harness Fixture/public/sample.bin", content)
    data = archive.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    plan = {"stack": "python", "mode": "static", "directory": "public"}
    upload = {"kind": "archive", "source": "Harness Fixture.zip", "size": len(data),
              "upload_key": "a" * 32, "sha256": digest, "plan": plan}
    api = "/api/builds"
    capabilities = api + "?capabilities=true"
    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    monkeypatch.setattr(builds, "DockerRunner", lambda *_args, **_kwargs: pytest.fail("The static site started Docker"))
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        assert client.get(capabilities).json()["upload_sha256"] is True
        assert client.post(api, json={**upload, "sha256": "invalid"}).status_code == 422
        assert client.post(api, json=upload, headers=SHARED_REMOTE).status_code == 403
        response = client.post(api, json=upload)
        assert response.status_code == 202
        created = response.json()
        assert created["sha256"] == digest
        job_id = created["id"]
        path = f"{api}/{job_id}"
        chunk_size = created["upload_chunk_bytes"]
        assert chunk_size == source.REMOTE_UPLOAD_CHUNK_BYTES
        assert client.post(api, json={**upload, "sha256": "0" * 64}).status_code == 422
        assert client.post(api, json={**upload, "plan": {**plan, "directory": "."}}).status_code == 422

        def transfer(payload, start=0):
            for offset in range(start, len(payload), chunk_size):
                reply = client.put(f"{path}/upload?offset={offset}", content=payload[offset:offset + chunk_size])
                assert reply.status_code == 200
                assert reply.json() == {"uploaded": min(len(payload), offset + chunk_size)}

        assert client.put(path + "/upload?offset=0", content=data[:chunk_size]).status_code == 200
        resumed, = client.get(capabilities).json()["builds"]
        assert resumed["upload_receipt"] == created["upload_receipt"]
        assert resumed["sha256"] == digest and resumed["uploaded"] == chunk_size
        replay = client.post(api, json=upload).json()
        assert replay["id"] == job_id and replay["uploaded"] == chunk_size
        duplicate = client.put(path + "/upload?offset=0", content=data[:chunk_size])
        assert duplicate.status_code == 409 and duplicate.json()["uploaded"] == chunk_size

        transfer(data[:-1] + bytes([data[-1] ^ 1]), start=chunk_size)
        failed = client.post(path + "/finish")
        assert failed.status_code == 422 and "SHA-256" in failed.json()["detail"]
        record = client.get(path).json()
        assert record["phase"] == "uploading" and record["uploaded"] == 0
        assert not (manager.path(job_id) / "upload.bin").exists()
        assert not (manager.path(job_id) / "snapshot.complete").exists()

        transfer(data)
        assert client.post(path + "/finish").status_code == 202
        job = wait_ready(client, path)
        assert job["model_calls"] == 0 and client.get(path + "/verify").json() == {"ready": True}
        assert client.post(api, json=upload).json()["id"] == job_id
        assert client.post(api, json={**upload, "plan": {**plan, "directory": "."}}).status_code == 422
        shell = client.get(job["launch_path"].removeprefix("/agent/app_builder_agent")).text
        preview = re.search(r'<iframe[^>]+src="([^"]+)"', shell)[1].removeprefix("/agent/app_builder_agent")
        assert "Harness fixture" in client.get(preview).text
        assert client.get(preview + "sample.bin").content == content


@pytest.mark.parametrize("ambiguous", [False, True])
def test_locally_planned_static_site_does_not_start_docker(tmp_path, monkeypatch, ambiguous):
    from shared import ollama_gateway

    calls = []

    async def probe(_base):
        return {"models": ["synthetic:4b"]}

    async def chat(**request):
        calls.append(request)
        payload = {
            "stack": "python", "mode": "static", "port": 8000,
            "run": {"program": "python", "args": ["-m", "http.server", "8000"]},
        }
        if len(calls) == 2:
            assert "Available directories" in request["messages"][-1]["content"]
            payload["directory"] = "exported/site"
        return {"response": json.dumps(payload)}

    source_dir = tmp_path / "project"
    site = source_dir / "exported" / "site"
    site.mkdir(parents=True)
    (source_dir / "README.md").write_text("# Fixture\n\n## Run\n\nServe exported/site as a static website.\n")
    (site / "index.html").write_text("<!doctype html><main>Saved static export</main>")
    if ambiguous:
        documentation = source_dir / "docs"
        documentation.mkdir()
        (documentation / "index.html").write_text("<!doctype html><main>Separate documentation</main>")
    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(ollama_gateway, "probe_ollama", probe)
    monkeypatch.setattr(ollama_gateway, "call_ollama_gateway", chat)
    monkeypatch.setattr(builds, "suggested_plan", suggested_plan)
    monkeypatch.setattr(builds, "DockerRunner", lambda *_args, **_kwargs: pytest.fail("The static site started Docker"))
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})

    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        reply = client.post("/api/builds", json={"kind": "folder", "source": str(source_dir)})
        assert reply.status_code == 202
        job_id = reply.json()["id"]
        path = f"/api/builds/{job_id}"
        job = wait_ready(client, path)
        assert job["mode"] == "static" and job["model_calls"] == (2 if ambiguous else 1)
        assert manager.read(job_id)["plan"]["run"] == []
        assert client.get(path + "/verify").json() == {"ready": True}
        shell = client.get(f"/apps/{job_id}/")
        token = re.search(rf"/runtime/{job_id}/([^/]+)/", shell.text)[1]
        assert "Saved static export" in client.get(f"/runtime/{job_id}/{token}/").text
        assert client.post(path + "/restart").status_code == 202
        assert wait_ready(client, path)["model_calls"] == 0


def test_saved_static_site_uses_the_protected_preview_without_docker(tmp_path, monkeypatch):
    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(builds, "DockerRunner", lambda *_args, **_kwargs: pytest.fail("The static site started Docker"))
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    payload = folder_upload({
        "Fixture/README.md": b"Open index.html.",
        "Fixture/index.html": b'<!doctype html><head><link rel="stylesheet" href="/style.css"></head><main>Static app</main>',
        "Fixture/style.css": b".fixture { background-image: url('/image.png'); }",
        "Fixture/image.png": b"fixture-image",
        "Fixture/docs/index.html": b'<!doctype html><head></head><main>Documentation</main>',
        "Fixture/.env": b"EXAMPLE_VALUE=synthetic-only",
    })
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        reply = client.post("/api/builds", json={"kind": "upload", "source": "Fixture", "size": len(payload)})
        assert reply.status_code == 202
        job_id = reply.json()["id"]
        path = f"/api/builds/{job_id}"
        assert client.put(path + "/upload?offset=0", content=payload).status_code == 200
        assert client.post(path + "/finish").status_code == 202
        job = wait_ready(client, path)
        assert job["model_calls"] == 0 and job["mode"] == "static"
        assert manager.read(job_id).get("port") is None
        assert client.get(path + "/verify").json() == {"ready": True}
        shell = client.get(f"/apps/{job_id}/")
        full_preview = re.search(r'<iframe[^>]+src="([^"]+)"', shell.text)[1]
        preview = full_preview.removeprefix("/agent/app_builder_agent")
        page = client.get(preview)
        assert page.status_code == 200 and "Static app" in page.text
        assert f'href="{full_preview}style.css"' in page.text
        assert "allow-same-origin" not in page.headers["content-security-policy"]
        assert client.head(preview).content == b""
        assert client.head(preview).headers["content-length"] == str(len(page.content))
        assert f"url('{full_preview}image.png')" in client.get(preview + "style.css").text
        partial = client.get(preview + "image.png", headers={"Range": "bytes=0-6"})
        assert partial.status_code == 206 and partial.content == b"fixture"
        assert partial.headers["content-range"] == "bytes 0-6/13"
        assert client.post(preview + "image.png").status_code == 405
        assert client.options(preview).headers["access-control-allow-methods"] == "GET, HEAD, OPTIONS"
        docs = client.get(preview + "docs?q=fixture", follow_redirects=False)
        assert docs.status_code == 307
        assert docs.headers["location"] == full_preview + "docs/?q=fixture"
        assert f'<base href="{full_preview}docs/">' in client.get(preview + "docs/").text
        history = client.get(preview + "route/example", headers={"Accept": "text/html"})
        assert f'<base href="{full_preview}">' in history.text
        assert client.get(preview + "missing.js", headers={"Accept": "text/html"}).status_code == 404
        assert client.get(preview + ".env", headers={"Accept": "text/html"}).status_code == 404
        assert client.get(preview, headers=SHARED_REMOTE).status_code == 404
        assert client.get(preview + "%2e%2e/job.json").status_code == 400
        restarted_server = builds.AppBuilds(manager.root)
        with TestClient(website.create_app(restarted_server), headers=OWN_REMOTE) as after_restart:
            reopened = after_restart.get(f"/apps/{job_id}/")
            new_preview = re.search(r'<iframe[^>]+src="([^"]+)"', reopened.text)[1]
            assert after_restart.get(new_preview.removeprefix("/agent/app_builder_agent")).status_code == 200
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(preview):
                pass
        assert client.post(path + "/restart").status_code == 202
        wait_ready(client, path)
        assert client.get(preview).status_code == 404
        assert client.delete(path).json() == {"removed": True}


def repository_archive(wrapper, commit, files, *, compression=zipfile.ZIP_STORED):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=compression) as package:
        package.comment = commit.encode("ascii")
        for path, value in files.items():
            package.writestr(f"{wrapper}/{path}", value)
    return output.getvalue()


def lfs_pointer(payload):
    return ("version https://git-lfs.github.com/spec/v1\n"
            f"oid sha256:{hashlib.sha256(payload).hexdigest()}\nsize {len(payload)}\n").encode("ascii")


@pytest.mark.parametrize("trigger", ["download-size", "expanded-size", "file-count", "private", "corrupt-file", "truncated-tree"])
def test_github_recovers_an_oversized_folder_at_one_commit(tmp_path, monkeypatch, trigger):
    commit, pinned_module = "a" * 40, "b" * 40
    root, examples, selected = "c" * 40, "d" * 40, "e" * 40
    folder = "examples/Site"
    payload = b"verified folder asset"
    pointer = lfs_pointer(payload)
    index_html = b'<main>Selected GitHub folder</main><script src="/vendor/app.js"></script>'
    module_payload = b"document.title = 'Pinned module';"
    files = {f"{folder}/index.html": index_html, f"{folder}/asset space.bin": pointer}
    limit = 4096
    monkeypatch.setattr(source, "MAX_SOURCE_BYTES", limit)
    private = trigger == "private"
    if private:
        monkeypatch.setenv(source.GITHUB_TOKEN_ENV, "synthetic-github-token")
    else:
        monkeypatch.delenv(source.GITHUB_TOKEN_ENV, raising=False)
    if trigger == "file-count":
        monkeypatch.setattr(source, "MAX_FILES", 16)
        siblings = {f"unrelated/{i}.txt": "fixture" for i in range(20)}
    else:
        siblings = {"unrelated.txt": b"x" * (2 * limit)}
    archive_limit = trigger not in {"expanded-size", "file-count"}
    compression = zipfile.ZIP_STORED if archive_limit else zipfile.ZIP_DEFLATED
    full = repository_archive("full", commit, {**files, **siblings}, compression=compression)
    assert (len(full) > limit) is archive_limit
    # Use an owner named "zip" to exercise ref extraction from the canonical archive URL.
    api = "https://api.github.com/repos/zip/site"
    raw = f"https://raw.githubusercontent.com/zip/site/{commit}/"
    archive = "https://codeload.github.com/zip/site/zip/release/ui"
    public_lfs = f"https://media.githubusercontent.com/media/zip/site/{commit}/{folder}/asset%20space.bin"
    lfs_batch = "https://github.com/zip/site.git/info/lfs/objects/batch"
    signed_lfs = "https://storage.example.invalid/folder-asset?signature=fixture"
    ref = "release%2Fui" if archive_limit else commit
    commit_url = f"{api}/commits/{ref}?per_page=1"
    blobs = {}

    def blob(name, body):
        oid = hashlib.sha1(f"blob {len(body)}\0".encode() + body, usedforsecurity=False).hexdigest()
        blobs[name] = (oid, body)
        return {"path": name.rsplit("/", 1)[-1], "mode": "100644", "type": "blob", "sha": oid, "size": len(body)}

    def tree_entry(name, sha):
        return {"path": name, "mode": "040000", "type": "tree", "sha": sha}

    def tree_reply(sha, *entries):
        return json.dumps({"sha": sha, "truncated": False, "tree": entries}).encode()

    replies = {
        commit_url: json.dumps({"sha": commit, "commit": {"tree": {"sha": root}}}).encode(),
        f"{api}/git/trees/{root}": tree_reply(
            root, tree_entry("examples", examples), tree_entry("unrelated", "f" * 40),
            blob(".gitattributes", b"[attr]large filter=lfs\n"),
            blob(".gitmodules", b'[submodule "widget"]\npath = examples/Site/vendor\nurl = https://github.com/example/widget.git\n'),
        ),
        f"{api}/git/trees/{examples}": tree_reply(
            examples, tree_entry("Site", selected), blob("examples/.gitattributes", b"Site/*.bin large\n"),
        ),
        f"{api}/git/trees/{selected}?recursive=1": tree_reply(
            selected, blob(f"{folder}/index.html", index_html), blob(f"{folder}/asset space.bin", pointer),
            {"path": "vendor", "mode": "160000", "type": "commit", "sha": pinned_module},
        ),
        f"https://codeload.github.com/example/widget/zip/{pinned_module}":
            repository_archive("widget", pinned_module, {"app.js": module_payload}),
    }
    for name, (oid, content) in blobs.items():
        replies[f"{api}/git/blobs/{oid}"] = content
        replies[raw + name.replace(" ", "%20")] = content
    replies[raw + f"{folder}/asset%20space.bin"] = payload
    if trigger == "truncated-tree":
        flat_tree = f"{api}/git/trees/{selected}"
        replies[flat_tree] = replies[flat_tree + "?recursive=1"]
        replies[flat_tree + "?recursive=1"] = json.dumps({"sha": selected, "truncated": True, "tree": []}).encode()
    if trigger == "corrupt-file":
        replies[raw + f"{folder}/index.html"] = b"?" * len(index_html)
        replies[f"{api}/git/blobs/{blobs[f'{folder}/index.html'][0]}"] = b"?" * len(index_html)
    if private:
        replies[api + "/zipball/release%2Fui"] = full
        lfs_object = {"oid": hashlib.sha256(payload).hexdigest(), "size": len(payload)}
        replies[lfs_batch] = json.dumps({
            "objects": [{**lfs_object, "actions": {"download": {"href": signed_lfs}}}],
        }).encode()
        replies[signed_lfs] = payload
    else:
        replies[archive] = full
        replies[public_lfs] = payload
    calls = []

    @asynccontextmanager
    async def https(**_options):
        @asynccontextmanager
        async def get(url, headers=None, *, json_body=None):
            credential = (headers or {}).get("Authorization")
            calls.append((url, credential))
            is_private = private and (url.startswith(api + "/") or url == lfs_batch)
            authenticated = bool(credential)
            assert not authenticated or is_private
            if url == lfs_batch:
                assert json_body == {"operation": "download", "transfers": ["basic"], "objects": [lfs_object]}
                assert credential == "Basic " + base64.b64encode(b"x-access-token:synthetic-github-token").decode()
            else:
                assert json_body is None
            body = replies.get(url) if authenticated or not is_private else None

            async def chunks(_limit):
                for i in range(0, len(body or b""), 1024):
                    yield body[i:i + 1024]

            yield public_https.Response(200 if body is not None else 404, {}, len(body or b""), chunks)

        yield get

    monkeypatch.setattr(source, "open_public_https", https)
    monkeypatch.setattr(builds, "DockerRunner", lambda *_args, **_kwargs: pytest.fail("The static site started Docker"))
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    manager = builds.AppBuilds(tmp_path / "builds")
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        link = "https://github.com/zip/site/tree/release%2Fui/examples/Site"
        created = client.post("/api/builds", json={"kind": "url", "source": link})
        assert created.status_code == 202
        job_id = created.json()["id"]
        path = f"/api/builds/{job_id}"
        if trigger == "corrupt-file":
            with pytest.raises(AssertionError, match="pinned Git blob"):
                wait_ready(client, path)
            assert not (manager.path(job_id) / "source").exists()
            assert not list(manager.path(job_id).glob("github-folder-*"))
            return
        job = wait_ready(client, path)
        assert job["mode"] == "static" and job["model_calls"] == 0
        assert client.get(path + "/verify").json() == {"ready": True}
        document = client.get(job["launch_path"].removeprefix("/agent/app_builder_agent")).text
        preview = re.search(r'<iframe[^>]+src="([^"]+)"', document)[1].removeprefix("/agent/app_builder_agent")
        assert "Selected GitHub folder" in client.get(preview).text
        assert client.get(preview + "asset%20space.bin").content == payload
        assert client.get(preview + "vendor/app.js").content == module_payload
        assert client.post(path + "/restart").status_code == 202
        assert wait_ready(client, path)["model_calls"] == 0

    assert manager.read(job_id)["source_directory"] == f"checkout/{folder}"
    assert sorted(child.name for child in (manager.path(job_id) / "source" / "checkout").iterdir()) == [
        ".gitattributes", ".gitmodules", "examples",
    ]
    assert not any(url.endswith("?recursive=1") and selected not in url for url, _ in calls)
    assert any(url == commit_url for url, _ in calls)
    if trigger == "truncated-tree":
        assert (f"{api}/git/trees/{selected}", None) in calls
    if private:
        assert (commit_url, "Bearer synthetic-github-token") in calls
        assert (signed_lfs, None) in calls
        assert not any(url.startswith(raw) for url, _ in calls)
    else:
        assert (raw + f"{folder}/index.html", None) in calls
        assert (public_lfs, None) in calls


@pytest.mark.parametrize("trigger", ["download-size", "expanded-size", "file-count"])
def test_gitlab_retries_oversized_repository_as_a_pinned_folder(tmp_path, monkeypatch, trigger):
    commit, pinned_module = "d" * 40, "e" * 40
    payload = b"verified folder asset"
    module_payload = b"document.title = 'Pinned module';"
    folder = "examples/Site"
    files = {
        f"{folder}/index.html": '<main>Selected folder</main><script src="/vendor/app.js"></script>',
        f"{folder}/asset.bin": lfs_pointer(payload),
        f"{folder}/vendor/": "",
    }
    source_limit = 4096
    monkeypatch.setattr(source, "MAX_SOURCE_BYTES", source_limit)
    if trigger == "file-count":
        monkeypatch.setattr(source, "MAX_FILES", 16)
        siblings = {f"unrelated/{index}.txt": "fixture" for index in range(20)}
    else:
        siblings = {"unrelated.txt": b"x" * (2 * source_limit)}
    compression = zipfile.ZIP_STORED if trigger == "download-size" else zipfile.ZIP_DEFLATED
    full = repository_archive("full", commit, {**files, **siblings}, compression=compression)
    assert (len(full) > source_limit) is (trigger == "download-size")
    scoped = repository_archive("scoped", commit, files)
    api = "https://gitlab.com/api/v4/projects/group%2Fsite/repository"
    archive = api + "/archive.zip?sha=release%2Fui&ref_type=tags"
    replies = {
        archive: full,
        archive + "&path=examples%2FSite": scoped,
        api + f"/files/.gitmodules/raw?ref={commit}": (
            '[submodule "widget"]\npath = examples/Site/vendor\nurl = https://github.com/example/widget.git\n'
        ).encode(),
        api + f"/files/.gitattributes/raw?ref={commit}": b"[attr]large filter=lfs\n",
        api + f"/files/examples%2F.gitattributes/raw?ref={commit}": b"Site/*.bin large\n",
        api + f"/files/examples%2FSite%2Fasset.bin/raw?ref={commit}&lfs=true": payload,
        api + f"/tree?ref={commit}&per_page=100&page=1&path=examples%2FSite": json.dumps([
            {"mode": "160000", "path": f"{folder}/vendor", "id": pinned_module},
        ]).encode(),
        f"https://codeload.github.com/example/widget/zip/{pinned_module}": repository_archive(
            "widget", pinned_module, {"app.js": module_payload},
        ),
    }
    calls = []

    @asynccontextmanager
    async def https(**_options):
        @asynccontextmanager
        async def get(url, headers=None):
            assert not headers
            calls.append(url)
            body = replies[url]

            async def chunks(_limit):
                for index in range(0, len(body), 1024):
                    yield body[index:index + 1024]

            yield public_https.Response(200, {}, None, chunks)

        yield get

    monkeypatch.setattr(source, "open_public_https", https)
    monkeypatch.setattr(builds, "DockerRunner", lambda *_args, **_kwargs: pytest.fail("The static site started Docker"))
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    manager = builds.AppBuilds(tmp_path / "builds")
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        link = "https://gitlab.com/group/site/-/archive/release%2Fui/site-release-ui.zip?path=examples%2FSite&ref_type=tags"
        response = client.post("/api/builds", json={"kind": "url", "source": link})
        assert response.status_code == 202
        job_id = response.json()["id"]
        path = f"/api/builds/{job_id}"
        job = wait_ready(client, path)
        assert job["mode"] == "static" and job["model_calls"] == 0
        assert client.get(path + "/verify").json() == {"ready": True}
        document = client.get(job["launch_path"].removeprefix("/agent/app_builder_agent")).text
        preview = re.search(r'<iframe[^>]+src="([^"]+)"', document)[1].removeprefix("/agent/app_builder_agent")
        assert "Selected folder" in client.get(preview).text
        assert client.get(preview + "asset.bin").content == payload
        assert client.get(preview + "vendor/app.js").content == module_payload
        assert client.post(path + "/restart").status_code == 202
        assert wait_ready(client, path)["model_calls"] == 0

    assert manager.read(job_id)["source_directory"] == f"scoped/{folder}"
    assert [child.name for child in (manager.path(job_id) / "source").iterdir()] == ["scoped"]
    assert not list(manager.path(job_id).glob("extract-*"))
    assert calls == list(replies)


@pytest.mark.parametrize("archive_type", ["zip", "tar.gz"])
def test_extensionless_download_redirect_saves_and_launches_an_app(tmp_path, monkeypatch, archive_type):
    content = b"<!doctype html><main>App from a download link</main>"
    if archive_type == "zip":
        archive = repository_archive("downloaded-site", "", {"index.html": content})
        expected_title = "downloaded-site"
    else:
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w:gz") as package:
            entry = tarfile.TarInfo("index.html")
            entry.size = len(content)
            package.addfile(entry, io.BytesIO(content))
        archive = output.getvalue()
        expected_title = source.DEFAULT_PROJECT_TITLE
    link = "https://archives.example/fetch/sample-id?signature=one%2Btwo"
    target = "https://cdn.example/files/archive-key"
    calls = []

    @asynccontextmanager
    async def https(**_options):
        @asynccontextmanager
        async def get(url, headers=None):
            assert not headers
            calls.append(url)

            async def chunks(_limit):
                yield archive

            if url == link:
                yield public_https.Response(302, {"Location": target}, 0, chunks)
            else:
                assert url == target
                yield public_https.Response(200, {"Content-Type": "application/octet-stream"}, len(archive), chunks)

        yield get

    monkeypatch.setattr(source, "open_public_https", https)
    monkeypatch.setenv(source.GITHUB_TOKEN_ENV, "test-github-download-token")
    monkeypatch.setenv(source.GITLAB_TOKEN_ENV, "test-gitlab-download-token")
    monkeypatch.setattr(builds, "DockerRunner", lambda *_args, **_kwargs: pytest.fail("The static site started Docker"))
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    manager = builds.AppBuilds(tmp_path / "builds")
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        response = client.post("/api/builds", json={"kind": "url", "source": link})
        assert response.status_code == 202
        assert response.json()["title"] == source.DEFAULT_PROJECT_TITLE
        job_id = response.json()["id"]
        path = f"/api/builds/{job_id}"
        job = wait_ready(client, path)
        assert job["title"] == expected_title and job["model_calls"] == 0
        assert client.get(path + "/verify").json() == {"ready": True}
        document = client.get(job["launch_path"].removeprefix("/agent/app_builder_agent")).text
        preview = re.search(r'<iframe[^>]+src="([^"]+)"', document)[1].removeprefix("/agent/app_builder_agent")
        assert b"App from a download link" in client.get(preview).content
        assert client.get(preview, headers=SHARED_REMOTE).status_code == 404
    record = manager.read(job_id)
    assert not record["source"] and not record["archive_locations"]
    assert calls == [link, target]


@pytest.mark.parametrize("first_status", [404, 403])
def test_repository_folder_saves_the_longest_ref_and_scopes_dependencies(tmp_path, monkeypatch, first_status):
    ref = "d" * 40
    folder = "examples/Selected App"
    payload = b"Example data from the linked folder" * 400
    archive = repository_archive("site-fixture", ref, {
        "index.html": "Repository homepage",
        ".gitattributes": "/examples/** filter=lfs\n",
        ".gitmodules": '[submodule "unrelated"]\npath = vendor/other\nurl = https://github.com/example/private\n',
        f"{folder}/index.html": '<main>Selected folder</main><a href="/asset.bin">Open data</a>',
        f"{folder}/asset.bin": lfs_pointer(payload),
        "examples/Other/asset.bin": lfs_pointer(b"Unrelated data"),
    })
    prefix = "https://codeload.github.com/example/site/zip/"
    object_url = f"https://media.githubusercontent.com/media/example/site/{ref}/examples/Selected%20App/asset.bin"
    responses = {
        prefix + "feature/ui/examples": (first_status, b""),
        prefix + "feature/ui": (200, archive),
        object_url: (200, payload),
    }
    calls = []

    @asynccontextmanager
    async def https(**_options):
        @asynccontextmanager
        async def get(url, headers=None):
            assert not headers
            calls.append(url)
            status, body = responses[url]

            async def chunks(_limit):
                yield body

            yield public_https.Response(status, {}, len(body), chunks)

        yield get

    monkeypatch.setattr(source, "open_public_https", https)
    monkeypatch.delenv(source.GITHUB_TOKEN_ENV, raising=False)
    monkeypatch.setattr(builds, "DockerRunner", lambda *_args, **_kwargs: pytest.fail("The static site started Docker"))
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    manager = builds.AppBuilds(tmp_path / "builds")
    link = "https://github.com/example/site/tree/feature%2Fui/examples/Selected%20App"
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        response = client.post("/api/builds", json={"kind": "url", "source": link})
        assert response.status_code == 202
        job_id = response.json()["id"]
        path = f"/api/builds/{job_id}"
        if first_status == 403:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                job = client.get(path).json()
                if job["phase"] == "failed":
                    break
                time.sleep(0.1)
            assert job["phase"] == "failed" and "HTTP 403" in job["message"]
            assert calls == [prefix + "feature/ui/examples"]
            return
        for restart in (False, True):
            if restart:
                assert client.post(path + "/restart").status_code == 202
            job = wait_ready(client, path)
            assert job["mode"] == "static" and job["model_calls"] == 0
            document = client.get(job["launch_path"].removeprefix("/agent/app_builder_agent")).text
            preview = re.search(r'<iframe[^>]+src="([^"]+)"', document)[1].removeprefix("/agent/app_builder_agent")
            assert "Selected folder" in client.get(preview).text
            assert client.get(preview + "asset.bin").content == payload
            assert client.get(preview + "examples/Other/asset.bin").status_code == 404
            assert client.get(preview, headers=SHARED_REMOTE).status_code == 404
        record = manager.read(job_id)
        assert record["static_directory"] == f"site-fixture/{folder}"
        assert not record["source"] and not record["archive_locations"]
        assert calls == list(responses)


@pytest.mark.parametrize("files", [
    {"package.json": '{"private":true,"workspaces":["apps/*"]}',
     "apps/selected/package.json": '{"name":"selected"}'},
    {"pyproject.toml": '[tool.uv.workspace]\nmembers = ["apps/*"]', "uv.lock": "version = 1",
     "apps/selected/pyproject.toml": '[project]\nname = "selected"\nversion = "1.0.0"'},
    {"pom.xml": "<project><packaging>pom</packaging><modules><module>apps/selected</module></modules></project>",
     "apps/selected/pom.xml": "<project><artifactId>selected</artifactId></project>"},
])
def test_declared_workspaces_are_retained_before_a_launch_plan_is_known(tmp_path, files):
    for name, contents in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="ascii")
    selected = tmp_path / "apps/selected"
    assert detect_plan(tmp_path, workspace_member="apps/selected") is None
    assert repository._workspace_scope(tmp_path, selected) == (tmp_path, "apps/selected")

    index = selected / "index.html"
    index.write_text("<h1>Standalone site</h1>", encoding="ascii")
    assert repository._workspace_scope(tmp_path, selected) == (selected, "")
    index.unlink()
    (selected / "autoyou.app.json").write_text("{}", encoding="ascii")
    assert repository._workspace_scope(tmp_path, selected) == (selected, "")


def test_explicit_workspace_member_selection_works_with_many_siblings(tmp_path):
    (tmp_path / "package.json").write_text('{"private":true,"workspaces":["apps/*","!apps/ignored"]}', encoding="ascii")
    for name in [*(str(index) for index in range(75)), "selected", "ignored"]:
        folder = tmp_path / "apps" / name
        folder.mkdir(parents=True)
        (folder / "package.json").write_text('{"scripts":{"start":"node app.cjs"}}', encoding="ascii")
    assert detect_plan(tmp_path) is None
    assert detect_plan(tmp_path, workspace_member="apps/selected").workdir == "apps/selected"
    assert detect_plan(tmp_path, workspace_member="apps/ignored") is None
    assert repository._workspace_scope(tmp_path, tmp_path / "apps/selected") == (tmp_path, "apps/selected")


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
@pytest.mark.parametrize("needs_model", [False, True])
def test_repository_folder_builds_the_selected_workspace_member(tmp_path, monkeypatch, needs_model):
    archive = repository_archive("workspace-fixture", "d" * 40, {
        "package.json": '{"name":"fixture","private":true,"workspaces":["apps/*","packages/*"]}',
        "apps/other/package.json": '{"name":"other","scripts":{"start":"node -e \'process.exit(1)\'"}}',
        "apps/selected/package.json": json.dumps({
            "name": "selected", "scripts": {"serve-local" if needs_model else "start": "node server.cjs"},
            "dependencies": {"fixture-shared": "1.0.0"},
        }),
        "apps/selected/README.md": "## Run locally\nUse `npm run serve-local`.\n" if needs_model else "Run `npm start`.",
        "apps/selected/server.cjs": '''const http = require('node:http');
const shared = require('fixture-shared');
http.createServer((req, res) => {
  res.setHeader('content-type', 'text/html');
  res.end('<main>' + shared + '</main>');
}).listen(Number(process.env.PORT), '0.0.0.0');
''',
        "packages/shared/package.json": '{"name":"fixture-shared","version":"1.0.0","main":"index.cjs"}',
        "packages/shared/index.cjs": "module.exports = 'Shared workspace package';",
    })
    root_url = "https://codeload.github.com/example/workspace/zip/main"

    @asynccontextmanager
    async def https(**_options):
        @asynccontextmanager
        async def get(url, headers=None):
            assert url.startswith(root_url) and not headers
            status = 200 if url == root_url else 404

            async def chunks(_limit):
                yield archive if status == 200 else b""

            yield public_https.Response(status, {}, None, chunks)

        yield get

    monkeypatch.setattr(source, "open_public_https", https)
    monkeypatch.delenv(source.GITHUB_TOKEN_ENV, raising=False)
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    if needs_model:
        from shared import ollama_gateway

        async def probe(_base):
            return {"models": ["synthetic:3b"]}

        async def chat(**request):
            assert "apps/selected" in request["messages"][-1]["content"]
            return {"response": json.dumps({
                "stack": "node", "mode": "web", "port": 8000, "install": None,
                "run": {"program": "npm", "args": ["run", "serve-local"]},
            })}

        monkeypatch.setattr(builds, "suggested_plan", suggested_plan)
        monkeypatch.setattr(ollama_gateway, "probe_ollama", probe)
        monkeypatch.setattr(ollama_gateway, "call_ollama_gateway", chat)
    manager = builds.AppBuilds(tmp_path / "builds")
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        link = "https://github.com/example/workspace/tree/main/apps/selected"
        response = client.post("/api/builds", json={"kind": "url", "source": link})
        assert response.status_code == 202
        job_id = response.json()["id"]
        path = f"/api/builds/{job_id}"
        try:
            job = wait_ready(client, path, seconds=180)
            assert job["model_calls"] == int(needs_model) and client.get(path + "/verify").json() == {"ready": True}
            record = manager.read(job_id)
            assert record["source_directory"] == "workspace-fixture" and record["workspace_member"] == "apps/selected"
            assert record["plan"]["install_workdir"] == "."
            runner = DockerRunner(job_id)
            for restart in (False, True):
                if restart:
                    runner.docker("rm", "-f", runner.name)
                    monkeypatch.setattr(DockerRunner, "prepare", lambda *_args: pytest.fail("The workspace rebuilt during recovery"))
                    assert client.post(path + "/restart").status_code == 202
                    job = wait_ready(client, path)
                    assert job["model_calls"] == 0
                shell = client.get(job["launch_path"].removeprefix("/agent/app_builder_agent"))
                preview = re.search(r'<iframe[^>]+src="([^"]+)"', shell.text)[1].removeprefix("/agent/app_builder_agent")
                assert "Shared workspace package" in client.get(preview).text
        finally:
            assert client.delete(path).json() == {"removed": True}


@pytest.mark.parametrize("result", [
    "ready", "private-submodule", "wrong-revision", "approved-private-module", "approved-nested", "unrelated-root",
    "unapproved-nested",
])
def test_repository_import_saves_pinned_submodules_before_the_build(tmp_path, monkeypatch, result):
    root_commit, module_commit, nested_commit = "a" * 40, "b" * 40, "c" * 40
    approved = result in {"approved-private-module", "approved-nested", "unapproved-nested"}
    private_module = approved or result == "unrelated-root"
    private_nested = result in {"private-submodule", "approved-nested", "unapproved-nested"}
    github_token, gitlab_token = "synthetic-test-token", "synthetic-gitlab-token"
    access_env = "AUTOYOU_APP_BUILDER_SUBMODULE_ACCESS"
    module_repo = "https://gitlab.com/example/tools/widget"
    root_url = "https://codeload.github.com/example/site/zip/HEAD"
    root_api = "https://api.github.com/repos/example/site/zipball"
    root_download = "https://codeload.github.com/example/site/legacy.zip/HEAD"
    root_tree = f"https://api.github.com/repos/example/site/git/trees/{root_commit}?recursive=1"
    module_base = "https://gitlab.com/api/v4/projects/example%2Ftools%2Fwidget/repository"
    module_url = module_base + f"/archive.zip?sha={module_commit}"
    module_tree = module_base + f"/tree?ref={module_commit}&per_page=100&page="
    module_download = "https://archives.example.test/widget.zip?signature=archive"
    module_lfs = module_base + f"/files/asset.bin/raw?ref={module_commit}&lfs=true"
    lfs_download = "https://archives.example.test/asset.bin?signature=object"
    asset = b"Private submodule asset"
    nested_url = f"https://codeload.github.com/example/shared/zip/{nested_commit}"
    nested_api = f"https://api.github.com/repos/example/shared/zipball/{nested_commit}"
    nested_batch = "https://github.com/example/shared.git/info/lfs/objects/batch"
    nested_asset = "https://archives.example.test/message.js?signature=object"
    root = repository_archive("site", root_commit, {
        "README.md": "Open index.html.",
        "index.html": '<script src="/assets/vendor/extra/shared/message.js"></script><main>Fixture site</main>',
        ".gitmodules": '[submodule "widget"]\n\tpath = assets/vendor\n  url = git@gitlab.com:example/tools/widget.git\n',
        "assets/vendor/": "",
    })
    module = repository_archive("widget", module_commit, {
        "README.md": "Widget fixture",
        ".gitmodules": '[submodule "shared"]\n  path = "extra/shared"\n  url = https://github.com/example/shared.git\n',
        **({".gitattributes": "*.bin filter=lfs -text\n", "asset.bin": lfs_pointer(asset)} if private_module else {}),
    })
    payload = b"document.title = 'Pinned submodule fixture';"
    nested = repository_archive("shared", root_commit if result == "wrong-revision" else nested_commit, {
        ".gitattributes": "*.js filter=lfs -text\n",
        "message.js": lfs_pointer(payload),
    })
    replies = {
        root_url: (404, {}, b""),
        root_api: (302, {"Location": root_download}, b""),
        root_download: (200, {}, root),
        root_tree: (200, {}, json.dumps({
            "truncated": False, "tree": [{"mode": "160000", "path": "assets/vendor", "sha": module_commit}],
        }).encode()),
        module_url: (302, {"Location": module_download}, b"") if private_module else (200, {}, module),
    }
    if approved:
        replies.update({
            module_download: (200, {}, module),
            module_lfs: (302, {"Location": lfs_download}, b""),
            lfs_download: (200, {}, asset),
        })
    replies.update({
        module_tree + "1&path=extra": (200, {}, json.dumps([
            {"mode": "100644", "path": f"extra/file-{index}"} for index in range(100)
        ]).encode()),
        module_tree + "2&path=extra": (200, {}, json.dumps([
            {"mode": "160000", "path": "extra/shared", "id": nested_commit},
        ]).encode()),
        nested_url: (404, {}, b"") if private_nested else (200, {}, nested),
    })
    ready = result in {"ready", "approved-private-module", "approved-nested"}
    if result == "approved-nested":
        replies.update({
            nested_api: (200, {}, nested),
            nested_batch: (200, {}, json.dumps({"objects": [{
                "oid": hashlib.sha256(payload).hexdigest(), "size": len(payload),
                "actions": {"download": {"href": nested_asset}},
            }]}).encode()),
            nested_asset: (200, {}, payload),
        })
    elif ready:
        replies[f"https://media.githubusercontent.com/media/example/shared/{nested_commit}/message.js"] = (200, {}, payload)
    calls = []

    @asynccontextmanager
    async def https(**_options):
        @asynccontextmanager
        async def get(url, headers=None, *, json_body=None):
            calls.append((url, dict(headers or {})))
            if url == nested_batch:
                assert json_body["objects"] == [{"oid": hashlib.sha256(payload).hexdigest(), "size": len(payload)}]
            if private_module and url == module_url and not headers:
                status, response_headers, body = 404, {}, b""
            else:
                status, response_headers, body = replies[url]

            async def chunks(_limit):
                yield body

            yield public_https.Response(status, response_headers, len(body), chunks)

        yield get

    monkeypatch.setattr(source, "open_public_https", https)
    monkeypatch.setenv(source.GITHUB_TOKEN_ENV, github_token)
    monkeypatch.setenv(source.GITLAB_TOKEN_ENV, gitlab_token)
    monkeypatch.delenv(access_env, raising=False)
    if private_module:
        permitted_root = "https://GitHub.com/Example/Site.git" if approved else "https://github.com/example/other"
        nested_repo = "https://github.com/example/shared"
        dependencies = [module_repo, nested_repo] if result == "approved-nested" else [module_repo]
        monkeypatch.setenv(access_env, json.dumps({permitted_root: dependencies, module_repo: [nested_repo]}))
    monkeypatch.setattr(builds, "DockerRunner", lambda *_args, **_kwargs: pytest.fail("The static site started Docker"))
    manager = builds.AppBuilds(tmp_path / "builds")
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        reply = client.post("/api/builds", json={"kind": "url", "source": "https://github.com/example/site/archive/HEAD.zip"})
        assert reply.status_code == 202
        job_id = reply.json()["id"]
        status_path = f"/api/builds/{job_id}"
        if ready:
            job = wait_ready(client, status_path)
            assert job["mode"] == "static" and job["model_calls"] == 0
            for _ in range(2):
                shell = client.get(f"/apps/{job_id}/")
                preview = re.search(r'<iframe[^>]+src="([^"]+)"', shell.text)[1].removeprefix("/agent/app_builder_agent")
                assert client.get(preview + "assets/vendor/extra/shared/message.js").content == payload
                if approved:
                    assert client.get(preview + "assets/vendor/asset.bin").content == asset
                assert client.post(status_path + "/restart").status_code == 202
                wait_ready(client, status_path)
            assert (manager.path(job_id) / "snapshot.complete").is_file()
        else:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                job = client.get(status_path).json()
                if job.get("phase") in {"failed", "ready"}:
                    break
                time.sleep(0.1)
            denied = "assets/vendor" if result == "unrelated-root" else "assets/vendor/extra/shared"
            assert job["phase"] == "failed" and f"submodule {denied}." in job["message"]
            if result != "wrong-revision":
                assert access_env in job["message"]
            assert not (manager.path(job_id) / "snapshot.complete").exists()
            assert client.get(f"/apps/{job_id}/").status_code == 404
        assert not (manager.path(job_id) / "submodule-download.bin").exists()
        assert github_token not in json.dumps(job) and gitlab_token not in json.dumps(job)
        expected = list(replies)
        module_index = expected.index(module_url)
        if approved:
            expected.insert(module_index, module_url)
        elif result == "unrelated-root":
            expected = expected[:module_index + 1]
        assert [url for url, _ in calls] == expected
        authorized = [(url, "Bearer " + github_token) for url in (root_api, root_tree)]
        if approved:
            authorized.extend((url, "Bearer " + gitlab_token) for url in (
                module_url, module_lfs, module_tree + "1&path=extra", module_tree + "2&path=extra",
            ))
        if result == "approved-nested":
            basic = base64.b64encode(f"x-access-token:{github_token}".encode()).decode()
            authorized.extend([(nested_api, "Bearer " + github_token), (nested_batch, "Basic " + basic)])
        assert [(url, headers["Authorization"]) for url, headers in calls if "Authorization" in headers] == authorized


@pytest.mark.parametrize(("provider", "result"), [
    ("github", "ready"), ("gitlab", "ready"), ("gitlab", "included"),
    ("gitlab", "directory-archive"),
    ("github", "wrong-hash"), ("github", "too-large"), ("github", "project-limit"),
])
def test_repository_import_verifies_tracked_git_lfs_objects(tmp_path, monkeypatch, provider, result):
    commit = "e" * 40
    payload = b"verified Git LFS data" * 500
    pointer = lfs_pointer(payload)
    if provider == "github":
        link = "https://github.com/example/site"
        download = "https://codeload.github.com/example/site/zip/HEAD"
        object_url = f"https://media.githubusercontent.com/media/example/site/{commit}/docs/assets/sample%20data.bin"
    else:
        link = "https://gitlab.com/example/site"
        api = "https://gitlab.com/api/v4/projects/example%2Fsite/repository"
        download = api + "/archive.zip"
        object_url = api + f"/files/docs%2Fassets%2Fsample%20data.bin/raw?ref={commit}&lfs=true"
        if result == "directory-archive":
            link = "https://gitlab.com/example/site/-/archive/release%2Fui/site-release-ui.tar.gz?path=docs&ref_type=tags"
            download += "?sha=release%2Fui&ref_type=tags"
    archive = repository_archive("site", commit, {
        ".gitattributes": "[attr]large filter=lfs -text\n/docs/assets/** large\n",
        "docs/.nojekyll": "",
        "docs/index.html": '<a href="/assets/sample%20data.bin">Download fixture</a>',
        "docs/assets/.gitattributes": '"pointer example.bin" -filter\n',
        "docs/assets/pointer example.bin": pointer,
        "docs/assets/sample data.bin": payload if result == "included" else pointer,
    })
    if result == "project-limit":
        monkeypatch.setattr(source, "MAX_SOURCE_BYTES", 4_000)
    if result == "wrong-hash":
        response_body = b"?" + payload[1:]
    elif result == "too-large":
        response_body = payload + b"!"
    else:
        response_body = payload
    storage = "https://objects.example.invalid/fixture"
    replies = {download: (200, {}, archive)}
    if result not in {"included", "project-limit"}:
        replies.update({object_url: (302, {"Location": storage}, b""), storage: (200, {}, response_body)})
    calls = []

    @asynccontextmanager
    async def https(**_options):
        @asynccontextmanager
        async def get(url, headers=None):
            calls.append((url, headers or {}))
            status, response_headers, body = replies[url]

            async def chunks(_limit):
                yield body[:3]
                yield body[3:]

            yield public_https.Response(status, response_headers, None, chunks)

        yield get

    monkeypatch.setattr(source, "open_public_https", https)
    monkeypatch.setenv(source.GITHUB_TOKEN_ENV, "synthetic-token")
    monkeypatch.setattr(builds, "DockerRunner", lambda *_args, **_kwargs: pytest.fail("The static site started Docker"))
    manager = builds.AppBuilds(tmp_path / "builds")
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        submission = client.post("/api/builds", json={"kind": "url", "source": link})
        assert submission.status_code == 202
        job_id = submission.json()["id"]
        path = f"/api/builds/{job_id}"
        if result in {"ready", "included", "directory-archive"}:
            job = wait_ready(client, path)
            assert job["title"] == "site" and job["model_calls"] == 0
            if result == "directory-archive":
                assert manager.read(job_id)["source_directory"] == "site/docs"
            shell = client.get(f"/apps/{job_id}/")
            preview = re.search(r'<iframe[^>]+src="([^"]+)"', shell.text)[1].removeprefix("/agent/app_builder_agent")
            assert client.get(preview + "assets/sample%20data.bin").content == payload
            assert client.get(preview + "assets/pointer%20example.bin").content == pointer
            assert client.post(path + "/restart").status_code == 202
            assert wait_ready(client, path)["model_calls"] == 0
        else:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                job = client.get(path).json()
                if job.get("phase") in {"failed", "ready"}:
                    break
                time.sleep(0.1)
            assert job["phase"] == "failed" and "Git LFS object" in job["message"]
            assert not (manager.path(job_id) / "snapshot.complete").exists()
            assert client.get(f"/apps/{job_id}/").status_code == 404
        assert not (manager.path(job_id) / "lfs-download.bin").exists()
        assert calls == [(url, {}) for url in replies]


@pytest.mark.parametrize(("result", "error"), [
    ("ready", ""),
    ("batch-redirect", "GitHub Git LFS returned HTTP 307"),
    ("wrong-object", "GitHub did not return the requested Git LFS objects"),
    ("wrong-size", "GitHub reported a different size"),
    ("reflected-token", "GitHub returned invalid Git LFS download headers"),
    ("corrupt", "did not match the size and SHA-256"),
])
def test_private_github_import_serves_verified_lfs_without_forwarding_the_repository_token(
    tmp_path, monkeypatch, result, error,
):
    token = "synthetic-repository-token"
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    payload = b"private Git LFS example"
    empty = b""
    oid, empty_oid = hashlib.sha256(payload).hexdigest(), hashlib.sha256(empty).hexdigest()
    archive = repository_archive("private-site", "f" * 40, {
        ".gitattributes": "*.bin filter=lfs -text\n",
        ".lfsconfig": "[lfs]\nurl = https://project-controlled.example.invalid/lfs\n",
        "README.md": "Open index.html.",
        "index.html": '<a href="/asset.bin">Download</a>',
        "asset.bin": lfs_pointer(payload),
        "duplicate.bin": lfs_pointer(payload),
        "empty.bin": lfs_pointer(empty),
    })
    anonymous = "https://codeload.github.com/example/private-site/zip/HEAD"
    archive_api = "https://api.github.com/repos/example/private-site/zipball"
    batch = "https://github.com/example/private-site.git/info/lfs/objects/batch"
    signed = "https://lfs.example.invalid/asset?signature=short%2Blived"
    redirected = "https://storage.example.invalid/asset?signature=new%2Bvalue"
    empty_url = "https://lfs.example.invalid/empty"
    delegated = "RemoteAuth synthetic-object-grant"
    signed_auth = f"Basic {basic}" if result == "reflected-token" else delegated
    objects = [
        {
            "oid": "0" * 64 if result == "wrong-object" else oid,
            "size": len(payload) + (result == "wrong-size"),
            "actions": {"download": {"href": signed, "header": {"Authorization": signed_auth}}},
        },
        {"oid": empty_oid, "size": 0, "actions": {"download": {"href": empty_url}}},
    ]
    batch_response = json.dumps({"transfer": "basic", "objects": objects}).encode()
    replies = {
        anonymous: (404, {}, b""),
        archive_api: (200, {}, archive),
        batch: (307, {"Location": redirected}, b"") if result == "batch-redirect" else (200, {}, batch_response),
        signed: (302, {"Location": redirected}, b""),
        redirected: (200, {}, b"?" + payload[1:] if result == "corrupt" else payload),
        empty_url: (200, {}, empty),
    }
    calls = []

    @asynccontextmanager
    async def https(**_options):
        @asynccontextmanager
        async def request(url, headers=None, *, json_body=None):
            calls.append((url, dict(headers or {}), json_body))
            status, response_headers, body = replies[url]

            async def chunks(_limit):
                yield body[:5]
                yield body[5:]

            yield public_https.Response(status, response_headers, None, chunks)

        yield request

    monkeypatch.setattr(source, "open_public_https", https)
    monkeypatch.setenv(source.GITHUB_TOKEN_ENV, token)
    monkeypatch.setattr(builds, "DockerRunner", lambda *_args, **_kwargs: pytest.fail("The static site started Docker"))
    manager = builds.AppBuilds(tmp_path / "builds")
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        submitted = client.post("/api/builds", json={"kind": "url", "source": "https://github.com/example/private-site"})
        assert submitted.status_code == 202
        job_id = submitted.json()["id"]
        path = f"/api/builds/{job_id}"
        if result == "ready":
            assert wait_ready(client, path)["model_calls"] == 0
            assert client.get(path + "/verify").json()["ready"] is True
            assert client.post(path + "/restart").status_code == 202
            assert wait_ready(client, path)["model_calls"] == 0
            shell = client.get(f"/apps/{job_id}/")
            preview = re.search(r'<iframe[^>]+src="([^"]+)"', shell.text)[1].removeprefix("/agent/app_builder_agent")
            for name, expected in [("asset.bin", payload), ("duplicate.bin", payload), ("empty.bin", empty)]:
                response = client.get(preview + name)
                assert response.status_code == 200 and response.content == expected
        else:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                job = client.get(path).json()
                if job["phase"] in {"failed", "ready"}:
                    break
                time.sleep(0.05)
            assert job["phase"] == "failed" and error in job["message"]
            assert token not in job["message"] and basic not in job["message"]
            assert not (manager.path(job_id) / "snapshot.complete").exists()
            assert client.get(f"/apps/{job_id}/").status_code == 404
        assert not (manager.path(job_id) / "lfs-download.bin").exists()
        assert [(url, body) for url, _, body in calls if body is not None] == [(batch, {
            "operation": "download", "transfers": ["basic"],
            "objects": [{"oid": oid, "size": len(payload)}, {"oid": empty_oid, "size": 0}],
        })]
        assert calls[0] == (anonymous, {}, None)
        assert calls[1][0] == archive_api and calls[1][1]["Authorization"] == f"Bearer {token}"
        assert calls[2][0] == batch and calls[2][1] == {
            "Authorization": f"Basic {basic}",
            "Accept": "application/vnd.git-lfs+json",
            "Content-Type": "application/vnd.git-lfs+json",
        }
        expected_transfers = []
        if result in {"ready", "corrupt"}:
            expected_transfers = [(signed, {"authorization": delegated}, None), (redirected, {}, None)]
        if result == "ready":
            expected_transfers = expected_transfers * 2 + [(empty_url, {}, None)]
        assert calls[3:] == expected_transfers


@pytest.mark.asyncio
@pytest.mark.parametrize("recover", [True, False], ids=["transient", "unavailable"])
@pytest.mark.parametrize("frontend", [False, True], ids=["application", "separate-frontend"])
async def test_package_connection_retries_without_changing_the_build_plan(tmp_path, monkeypatch, recover, frontend):
    project = tmp_path / "project"
    project.mkdir()
    if frontend:
        for name, contents in compose_frontend_files().items():
            path = project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(contents, encoding="ascii")
    else:
        (project / "requirements.txt").write_text("Flask\n", encoding="ascii")
        (project / "app.py").write_text("from flask import Flask\napp = Flask(__name__)\n", encoding="ascii")
    plans = []

    class Runner:
        def __init__(self, _job_id, *, start_engine):
            assert start_engine

        def prepare(self, _source, plan, _workspace, update):
            plans.append(plan.to_dict())
            update("installing", "Installing dependencies.")
            if len(plans) == 1 or not recover:
                error = runtime.DockerCommandError("exec", 1, f"Tunnel connection failed: 503 {broker.REGISTRY_UNAVAILABLE}")
                if frontend:
                    raise runtime.FrontendBuildError(error) from error
                raise error

        def cache_build(self, _workspace):
            return {}

        def launch(self, _plan, _workspace):
            return AppEndpoint(None)

        def clean(self):
            pass

    async def avoid_research(*_args):
        pytest.fail("Package network outages must stay out of model planning and research")

    monkeypatch.setattr(builds, "DockerRunner", Runner)
    monkeypatch.setattr(builds, "research_failure", avoid_research)
    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(manager, "schedule", lambda *_: None)
    job_id = manager.create("folder", str(project))["id"]
    await manager._build(job_id)

    job = manager.read(job_id)
    assert len(plans) == 2 and plans[0] == plans[1]
    assert job["model_calls"] == 0
    if recover:
        assert job["phase"] == "ready" and job["plan"] == plans[0]
    else:
        assert job["phase"] == "failed" and "Check the Docker engine's registry access" in job["message"]
        assert "HTTPS_PROXY" in job["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("frontend", "repeat_failure"), [(False, False), (True, False), (False, True)],
                         ids=["application", "separate-frontend", "retry-limit"])
async def test_npm_engine_failure_tries_one_compatible_runtime_before_ollama(tmp_path, monkeypatch,
                                                                         frontend, repeat_failure):
    project = tmp_path / "project"
    project.mkdir()
    if frontend:
        for name, contents in compose_frontend_files().items():
            path = project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(contents, encoding="ascii")
    else:
        (project / "package.json").write_text(json.dumps({
            "scripts": {"start": "node app.js"}, "engines": {"node": "^22 || ^24 || ^26"},
        }), encoding="ascii")
    images = []

    class Runner:
        def __init__(self, _job_id, *, start_engine=False):
            assert start_engine

        def prepare(self, _source, plan, _workspace, update):
            images.append(plan.frontend.node_plan().image if frontend else plan.image)
            update("installing", "Installing dependencies.")
            if len(images) == 1 or repeat_failure:
                requirement, actual = (">=24 <26", "v22.22.3") if len(images) == 1 else (">=26", "v24.1.0")
                error = runtime.DockerCommandError("exec", 1, (
                    'npm error code EBADENGINE\n'
                    f'npm error notsup Required: {{"node":"{requirement}"}}\n'
                    f'npm error notsup Actual:   {{"node":"{actual}","npm":"11.17.0"}}'
                ))
                if frontend:
                    raise runtime.FrontendBuildError(error) from error
                raise error

        def cache_build(self, _workspace):
            return {}

        def launch(self, _plan, _workspace):
            return AppEndpoint(None)

        def clean(self):
            pass

    async def no_release_lookup(*_args):
        pytest.fail("An allowed different major can use its floating image")

    from autoyou_agents.app_builder_agent import plan as planner
    monkeypatch.setattr(planner, "published_node_version", no_release_lookup)
    monkeypatch.setattr(builds, "DockerRunner", Runner)
    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(manager, "schedule", lambda *_: None)
    job_id = manager.create("folder", str(project))["id"]
    await manager._build(job_id)

    assert images == ["node:22-bookworm-slim", "node:24-bookworm-slim"]
    job = manager.read(job_id)
    if repeat_failure:
        assert job["phase"] == "failed" and job["model_calls"] == 1
    else:
        assert job["phase"] == "ready" and job["model_calls"] == 0
        saved = job["plan"]
        if frontend:
            assert saved["stack"] == "python"
            saved = saved["frontend"]
        assert saved["runtime_version"] == "24"


@pytest.mark.asyncio
@pytest.mark.parametrize(("engines", "required", "actual", "pin", "prefix", "expected"), [
    (">=22", ">=22.24 <23", "v22.22.3", "", "npm ERR!", "22.24.0"),
    (">=22", ">=22.24 <23", "v22.22.3", "22.22.3", "npm error", ""),
    ("^22", ">=24", "v22.22.3", "", "npm error", ""),
    (">=22", ">=22", "v22.22.3", "", "npm error", ""),
    (">=22", ">=24", "v20.0.1", "", "npm error", ""),
    (">=22", ">=24", "v22.22.3", "", "npm warn", ""),
], ids=["cached-patch", "version-pin", "project-range", "npm-only", "different-runtime", "warning"])
async def test_npm_engine_retry_honors_reported_failure_and_project_constraints(tmp_path, monkeypatch,
                                                                                engines, required, actual, pin,
                                                                                prefix, expected):
    from autoyou_agents.app_builder_agent import plan as planner

    package = {"scripts": {"start": "node app.js"}, "engines": {"node": engines}}
    (tmp_path / "package.json").write_text(json.dumps(package), encoding="ascii")
    if pin:
        (tmp_path / ".nvmrc").write_text(pin + "\n", encoding="ascii")
    output = "\r\n".join((
        f"{prefix} code EBADENGINE", f'{prefix} notsup Required: {{"node":"{required}","npm":">=12"}}',
        f'{prefix} notsup Actual:   {{"node":"{actual}","npm":"11.17.0"}}',
    ))
    calls = []

    async def releases(ranges, supported):
        calls.append(True)
        assert "22" in supported and any(window.contains((22, 24, 0)) for window in ranges)
        assert not any(window.contains((22, 22, 3)) for window in ranges)
        return "22.24.0"

    monkeypatch.setattr(planner, "published_node_version", releases)
    assert await planner.retry_node_runtime(tmp_path, detect_plan(tmp_path), output) == expected
    assert len(calls) == int(bool(expected))


@pytest.mark.parametrize("repair", ["revised", "invalid", "unavailable", "source_declined"])
def test_repair_is_bounded_and_does_not_publish_a_failed_app(tmp_path, monkeypatch, repair):
    class FailingRunner:
        def __init__(self, _job_id, *, start_engine=False):
            assert start_engine

        def prepare(self, *_):
            raise source.BuildError("The test dependency could not be installed. "
                                    "https://fixture:fixture-password@packages.example/app?token=fixture-token")

        def clean(self, *, remove_data=False):
            pass

    calls = []
    searches = []

    async def suggest(_project, prior, failure, research, **options):
        assert "dependency" in failure
        calls.append(research)
        if repair == "unavailable":
            raise source.BuildError("The test model is unavailable.")
        if repair == "invalid":
            if len(calls) == 1:
                raise InvalidModelPlan("The plan needs a numeric port.")
            assert "numeric port" in failure
        if repair == "source_declined":
            if len(calls) == 1:
                raise NoSourceRepair("The app needs a dependency change.")
            assert options == {"prefer_source_edits": False}
        return BuildPlan("python", "static", directory=f"attempt-{len(calls)}")

    async def search(_plan, _error):
        searches.append(True)
        return "test research"

    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "index.html").write_text("Fixture")
    (folder / "autoyou.app.json").write_text('{"stack":"python","mode":"static","install":["python","--version"]}')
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
        assert "The test dependency could not be installed." in job["message"]
        assert "fixture-password" not in job["message"] and "fixture-token" not in job["message"]
        if repair == "unavailable":
            assert "The test model is unavailable." in job["message"]
            assert job["model_calls"] == 1
            assert calls == ["test research"]
        else:
            assert job["model_calls"] == 2
            assert calls == ["test research", "test research" if repair in {"invalid", "source_declined"} else ""]
        assert searches == [True]
        assert builds.catalog_entries() == []


@pytest.mark.asyncio
async def test_build_resumes_an_accepted_repair_without_another_model_call(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_bytes(b"print('old value')\n")
    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(manager, "schedule", lambda *_: None)
    job_id = manager.create("folder", str(project), 0)["id"]
    snapshot = await manager._stage(manager.read(job_id))
    prior = BuildPlan("python", "cli", run=["python", "app.py"])

    async def propose(root, *_args):
        return BuildPlan.parse({**prior.to_dict(),
                                "edits": [{"path": "app.py", "before": "old value", "after": "new value"}]}, root)

    monkeypatch.setattr(builds, "suggested_plan", propose)
    selected = await manager._ask(job_id, snapshot, prior)
    assert manager.read(job_id)["pending_model_plan"] == selected.to_dict()

    class RecoveredRunner:
        def prepare(self, root, plan, *_args):
            assert edited_files(root, plan.edits)["app.py"] == b"print('new value')\n"
            assert (root / "app.py").read_bytes() == b"print('old value')\n"

        def cache_build(self, _workspace):
            return {}

        def launch(self, _plan, _workspace):
            return AppEndpoint(None, view="cli")

    async def redundant_model_call(*_args):
        pytest.fail("The interrupted build already has an accepted repair.")

    monkeypatch.setattr(builds, "suggested_plan", redundant_model_call)
    monkeypatch.setattr(builds, "DockerRunner", lambda *_args, **_kwargs: RecoveredRunner())
    resumed = builds.AppBuilds(manager.root)
    await resumed._build(job_id)
    saved = resumed.read(job_id)
    assert saved["phase"] == "ready" and saved["model_calls"] == 1
    assert saved["pending_model_plan"] is None
    assert saved["plan"] == selected.to_dict()


@pytest.mark.asyncio
async def test_repair_research_uses_generic_import_failure_terms(monkeypatch):
    from autoyou_agents.internet_agent import internet_tool

    async def search(query, *, max_results):
        assert query == "Python pip documentation module imports and library version compatibility"
        assert max_results == 3
        return {"results": [{"snippet": "Check the supported package imports."}]}

    monkeypatch.setattr(internet_tool, "internet_search", search)
    plan = BuildPlan("python", "web", run=["python", "app.py"])
    details = await research_failure(plan, "Healthy HTTP check failed. ImportError: cannot import name 'fixture'")
    assert details == "Check the supported package imports."


@pytest.mark.asyncio
async def test_repair_keeps_known_import_guidance_when_search_is_unavailable(monkeypatch):
    from autoyou_agents.internet_agent import internet_tool

    async def search(query, *, max_results):
        assert query == "jinja2 documentation Markup import from MarkupSafe"
        assert max_results == 3
        raise TimeoutError

    monkeypatch.setattr(internet_tool, "internet_search", search)
    plan = BuildPlan("python", "web", run=["python", "app.py"])
    details = await research_failure(plan, "ImportError: cannot import name 'Markup' from 'jinja2' (/work/fixture.py)")
    assert "from markupsafe import Markup" in details
    assert "fixture" not in details


def test_harness_plan_retries_saved_source_without_ollama(tmp_path, monkeypatch):
    async def unexpected_model(*_):
        pytest.fail("The harness supplied the plan")

    folder = tmp_path / "project"
    (folder / "site" / "public").mkdir(parents=True)
    (folder / "site" / "public" / "index.html").write_text("Fixture")
    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(builds, "DockerRunner", lambda *_args, **_kwargs: pytest.fail("The static site started Docker"))
    monkeypatch.setattr(builds, "suggested_plan", unexpected_model)
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    initial = {"stack": "python", "mode": "static", "workdir": "site", "directory": "missing"}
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
        assert "static site directory is unavailable" in failed["message"]
        folder.rename(tmp_path / "original-moved")
        revised = {"plan": {**initial, "directory": "public"}}
        assert client.post(f"{path}/restart", headers=SHARED_REMOTE, json=revised).status_code == 403
        assert client.post(f"{path}/restart", json=revised).status_code == 202
        assert wait_ready(client, path, seconds=5)["model_calls"] == 0
        assert client.get(f"{path}/verify").json() == {"ready": True}
        assert manager.read(created.json()["id"])["static_directory"] == "project/site/public"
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


@pytest.mark.parametrize(("message", "expected"), [
    ("Use python launch.py --serve.", ["python", "launch.py", "--serve"]),
    ("Use python other.py --serve.", None),
    ("Use python launch.py --serve && python other.py.", None),
    ("Use python launch.py --serve. Try python launch.py --foreground.", None),
])
def test_start_command_retry_accepts_only_one_flag_change_for_the_same_command(message, expected):
    plan = BuildPlan("python", "web", run=["python", "launch.py"])
    assert builds._retry_start_command(plan, message) is None
    assert builds._retry_start_command(plan, f"{runtime.START_COMMAND_EXITED} {message}") == expected


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
def test_exited_app_retries_a_reported_startup_flag_without_ollama(tmp_path, monkeypatch):
    project = tmp_path / "start-flag-fixture"
    project.mkdir()
    (project / "autoyou.app.json").write_text(json.dumps({
        "stack": "python", "mode": "web", "run": ["python", "launch.py"], "port": 8000,
    }))
    (project / "launch.py").write_text(
        "import os\nimport sys\nfrom http.server import BaseHTTPRequestHandler, ThreadingHTTPServer\n"
        "if '--serve' not in sys.argv:\n    sys.exit('Use python launch.py --serve.')\n"
        "class App(BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        self.send_response(200)\n"
        "        self.send_header('Content-Type', 'text/html')\n"
        "        self.end_headers()\n"
        "        self.wfile.write(b'<h1>Recovered app</h1>')\n"
        "ThreadingHTTPServer(('0.0.0.0', int(os.environ['PORT'])), App).serve_forever()\n",
    )
    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    prepared = []
    original_prepare = DockerRunner.prepare

    def prepare(workload, *args):
        prepared.append(workload.name)
        return original_prepare(workload, *args)

    monkeypatch.setattr(DockerRunner, "prepare", prepare)
    with TestClient(website.create_app(manager)) as client:
        created = client.post("/api/builds", json={"kind": "folder", "source": str(project)})
        assert created.status_code == 202
        job_id = created.json()["id"]
        path = f"/api/builds/{job_id}"
        try:
            job = wait_ready(client, path)
            assert job["model_calls"] == 0
            assert len(prepared) == 1
            assert manager.read(job_id)["plan"]["run"] == ["python", "launch.py", "--serve"]
            assert client.get(path + "/verify").json() == {"ready": True}
        finally:
            assert client.delete(path).json() == {"removed": True}


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
def test_multistage_docker_site_builds_from_a_folder_upload_and_restores(tmp_path, monkeypatch):
    package = {"name": "fixture-site", "version": "1.0.0", "scripts": {"build": "node build.js", "start": "node dev.js"}}
    lock = {"name": "fixture-site", "version": "1.0.0", "lockfileVersion": 3,
            "packages": {"": {"name": "fixture-site", "version": "1.0.0"}}}
    payload = folder_upload({
        "Fixture/Dockerfile": STATIC_DOCKER_RECIPE.encode("ascii"),
        "Fixture/package.json": json.dumps(package).encode("ascii"),
        "Fixture/package-lock.json": json.dumps(lock).encode("ascii"),
        "Fixture/build.js": b"const fs = require('node:fs');\n"
                            b"fs.mkdirSync('dist/public/guide', {recursive: true});\n"
                            b"fs.writeFileSync('dist/public/index.html', '<h1>Built Docker site</h1>');\n"
                            b"fs.writeFileSync('dist/public/style.css', 'h1 { color: green }');\n"
                            b"fs.writeFileSync('dist/public/guide/index.html', '<h1>Nested page</h1>');\n",
    })
    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(builds, "builds_root", lambda: manager.root)
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        reply = client.post("/api/builds", json={"kind": "upload", "source": "Fixture", "size": len(payload)})
        assert reply.status_code == 202
        job_id = reply.json()["id"]
        path = f"/api/builds/{job_id}"
        try:
            assert client.put(path + "/upload?offset=0", content=payload).status_code == 200
            assert client.post(path + "/finish").status_code == 202
            job = wait_ready(client, path, seconds=120)
            assert job["mode"] == "static" and job["model_calls"] == 0
            assert client.get(path + "/verify").json() == {"ready": True}
            assert any(entry["launch_path"] == job["launch_path"] for entry in builds.catalog_entries())
            saved_build = manager.read(job_id)["prepared_build"]["archive"]

            def assert_built_site():
                launch = job["launch_path"].removeprefix("/agent/app_builder_agent")
                shell = client.get(launch)
                scoped_url = re.search(r'<iframe[^>]+src="([^"]+)"', shell.text)[1]
                preview = scoped_url.removeprefix("/agent/app_builder_agent")
                response = client.get(preview)
                assert response.status_code == 200 and "Built Docker site" in response.text
                fallback = client.get(preview + "tickets/active", headers={"Accept": "text/html"})
                assert fallback.status_code == 200 and f'<base href="{scoped_url}">' in fallback.text
                guide = client.get(preview + "guide")
                assert guide.status_code == 200 and f'<base href="{scoped_url}guide/">' in guide.text
                assert "Nested page" in guide.text
                assert client.get(preview + "style.css").text == "h1 { color: green }"
                assert client.get(preview + "tickets/active", headers={"Accept": "application/json"}).status_code == 404
                assert client.get(preview + "build.js").status_code == 404
                assert client.get(preview, headers=SHARED_REMOTE).status_code == 404

            assert_built_site()
            runner = DockerRunner(job_id)
            runner.docker("rm", "-f", runner.name)
            assert client.post(path + "/restart").status_code == 202
            assert wait_ready(client, path, seconds=120)["model_calls"] == 0
            assert manager.read(job_id)["prepared_build"]["archive"] == saved_build
            assert_built_site()
        finally:
            assert client.delete(path).json() == {"removed": True}


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
@pytest.mark.parametrize("package_manager", ["pip", "uv"])
def test_python_console_project_opens_and_restores_without_ollama(tmp_path, monkeypatch, package_manager):
    project = tmp_path / "python-command"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["setuptools>=68"]\nbuild-backend = "setuptools.build_meta"\n'
        '[project]\nname = "fixture-command"\nversion = "1.0"\nrequires-python = "==3.12.*"\n'
        '[project.scripts]\nfixture-command = "fixture_tool:main"\n'
        '[tool.setuptools]\npy-modules = ["fixture_tool"]\n',
        encoding="ascii",
    )
    if package_manager == "uv":
        (project / "uv.lock").write_text(
            'version = 1\nrevision = 5\nrequires-python = "==3.12.*"\n\n'
            '[[package]]\nname = "fixture-command"\nversion = "1.0"\nsource = { editable = "." }\n', encoding="ascii",
        )
    (project / "fixture_tool.py").write_text(
        "import argparse\n"
        "def main():\n"
        "    parser = argparse.ArgumentParser()\n"
        "    parser.add_argument('message')\n"
        "    print(parser.parse_args().message.upper())\n",
        encoding="ascii",
    )
    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})

    with TestClient(website.create_app(manager)) as client:
        created = client.post("/api/builds", json={"kind": "folder", "source": str(project)})
        assert created.status_code == 202
        job_id = created.json()["id"]
        path = f"/api/builds/{job_id}"
        try:
            assert wait_ready(client, path, seconds=180)["model_calls"] == 0
            assert 'id="run-form"' in client.get(f"/apps/{job_id}/").text
            assert client.get(path + "/verify").json() == {"ready": True}
            assert client.post(path + "/invoke", json={"arguments": '"hello from the command"'}).json() == {
                "output": "HELLO FROM THE COMMAND",
            }

            runner = DockerRunner(job_id)
            runner.docker("stop", runner.name)
            assert client.post(path + "/restart").status_code == 202
            assert wait_ready(client, path, seconds=180)["model_calls"] == 0
            assert client.post(path + "/invoke", json={"arguments": '"restored command"'}).json() == {
                "output": "RESTORED COMMAND",
            }
        finally:
            assert client.delete(path).json() == {"removed": True}


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
def test_node_console_project_builds_and_restores_without_ollama(tmp_path, monkeypatch):
    project = tmp_path / "node-command"
    command = project / "packages" / "command"
    dependency = project / "packages" / "format"
    for package in (command, dependency):
        package.mkdir(parents=True)
    (project / "package.json").write_text('{"private":true,"workspaces":["packages/*"]}', encoding="ascii")
    (command / "package.json").write_text(json.dumps({
        "name": "autoyou-fixture-command", "version": "1.0.0", "bin": "dist/cli.mjs",
        "scripts": {"build": "node build.mjs"}, "dependencies": {"autoyou-fixture-format": "1.0.0"},
    }), encoding="ascii")
    (dependency / "package.json").write_text(json.dumps({
        "name": "autoyou-fixture-format", "version": "1.0.0", "exports": "./index.mjs",
    }), encoding="ascii")
    (dependency / "index.mjs").write_text("export const format = (value) => value.toUpperCase();\n", encoding="ascii")
    (command / "build.mjs").write_text(
        'import {mkdirSync, writeFileSync} from "node:fs";\n'
        'mkdirSync("dist", {recursive: true});\n'
        'writeFileSync("dist/cli.mjs", `#!/usr/bin/env node\n'
        'import {format} from "autoyou-fixture-format";\n'
        'const value = process.argv[2];\n'
        'console.log(value === "--help" ? "Usage: fixture-command TEXT" : format(value));\n'
        '`);\n', encoding="ascii",
    )
    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})

    with TestClient(website.create_app(manager)) as client:
        created = client.post("/api/builds", json={"kind": "folder", "source": str(project)})
        assert created.status_code == 202
        job_id = created.json()["id"]
        path = f"/api/builds/{job_id}"
        try:
            assert wait_ready(client, path, seconds=180)["model_calls"] == 0
            assert 'id="run-form"' in client.get(f"/apps/{job_id}/").text
            assert client.get(path + "/verify").json() == {"ready": True}
            assert client.post(path + "/invoke", json={"arguments": '"hello from node"'}).json() == {
                "output": "HELLO FROM NODE",
            }
            saved = manager.read(job_id)["prepared_build"]["archive"]
            runner = DockerRunner(job_id)
            runner.docker("rm", "-f", runner.name)
            assert client.post(path + "/restart").status_code == 202
            assert wait_ready(client, path, seconds=180)["model_calls"] == 0
            assert manager.read(job_id)["prepared_build"]["archive"] == saved
            assert client.post(path + "/invoke", json={"arguments": '"restored command"'}).json() == {
                "output": "RESTORED COMMAND",
            }
        finally:
            assert client.delete(path).json() == {"removed": True}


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
            reply = client.post(api, json={
                "kind": "upload", "source": "Example", "size": len(payload),
                "plan": {"stack": "python", "mode": "static", "install": ["python", "--version"]},
            })
            assert reply.status_code == 202
            job_path = f"{api}/{reply.json()['id']}"
            try:
                assert client.put(f"{job_path}/upload?offset=0", content=payload).status_code == 200
                assert client.post(f"{job_path}/finish").status_code == 202
                job = wait_ready(client, job_path, seconds=180)
                assert client.get(f"{job_path}/verify").json() == {"ready": True}
                runner = DockerRunner(job["id"])
                log_config = json.loads(runner.docker("inspect", "--format", "{{json .HostConfig.LogConfig}}", runner.name))
                assert log_config["Type"] == "local"
                assert {"max-size": "1m", "max-file": "1", "compress": "false"}.items() <= log_config["Config"].items()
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
    plan = {"stack": "python", "mode": mode, "run": ["python", "fixture.py"], "data_dirs": ["records"]}
    (project / "autoyou.app.json").write_text(json.dumps(plan), encoding="ascii")
    if mode == "cli":
        fixture = (
            "import argparse\n"
            "from os import environ\n"
            "from pathlib import Path\n"
            "parser = argparse.ArgumentParser()\n"
            "parser.add_argument('--text', required=True)\n"
            "text = parser.parse_args().text\n"
            "Path('records/value.txt').write_text(text)\n"
            "print((Path(environ['DATA_DIR']) / 'records/value.txt').read_text())\n"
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
            assert client.delete(path).json() == {"removed": True}


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
@pytest.mark.parametrize(("schema_path", "schema_hint"), [
    ("/schema/v1.json", None), ("/openapi.json", "/schema/stale.json"),
])
def test_api_without_a_homepage_opens_with_its_custom_schema_and_proxies_operations(tmp_path, monkeypatch, schema_path, schema_hint):
    project = tmp_path / "api-project"
    project.mkdir()
    (project / "requirements.txt").write_text("fastapi==0.115.12\nuvicorn==0.34.2\n", encoding="ascii")
    (project / "main.py").write_text(
        "from fastapi import FastAPI\n"
        "from pydantic import BaseModel\n"
        f"api = FastAPI(openapi_url={schema_path!r})\n"
        "class Item(BaseModel):\n"
        "    name: str\n"
        "    weight: int\n"
        "@api.post('/items')\n"
        "def write_item(item: Item):\n"
        "    return item\n"
        "@api.get('/items/{item_id}')\n"
        "def read_item(item_id: int, detailed: bool):\n"
        "    return {'id': item_id, 'detailed': detailed}\n",
        encoding="ascii",
    )
    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        payload = {"kind": "folder", "source": str(project)}
        if schema_hint:
            plan = detect_plan(project)
            plan.openapi_path = schema_hint
            payload["plan"] = plan.to_dict()
        created = client.post("/api/builds", json=payload)
        assert created.status_code == 202
        path = f"/api/builds/{created.json()['id']}"
        try:
            job = wait_ready(client, path)
            assert job["model_calls"] == 0 and client.get(path + "/verify").json() == {"ready": True}
            view = client.get(job["launch_path"].removeprefix("/agent/app_builder_agent"))
            assert view.status_code == 200
            assert 'id="api-operation"' in view.text and f'data-schema="{schema_path}"' in view.text
            assert 'src="/agent/app_builder_agent/assets/api.js"' in view.text
            preview = re.search(r'data-preview="([^"]+)"', view.text)[1].removeprefix("/agent/app_builder_agent")
            schema = client.get(preview + schema_path.lstrip("/"))
            assert schema.status_code == 200 and "post" in schema.json()["paths"]["/items"]
            assert client.get(preview + schema_path.lstrip("/"), headers=SHARED_REMOTE).status_code == 404
            assert client.post(preview + "items", json={"name": "fixture item", "weight": 3}).json() == {
                "name": "fixture item", "weight": 3,
            }
            assert client.get(preview + "items/7?detailed=true").json() == {"id": 7, "detailed": True}
        finally:
            assert client.delete(path).json() == {"removed": True}


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
@pytest.mark.parametrize("bind", ["0.0.0.0", "127.0.0.1", "::1"])
def test_web_app_discovers_its_listener_and_recovers_through_the_private_relay(tmp_path, monkeypatch, bind):
    project = tmp_path / "port-fixture"
    project.mkdir()
    (project / "package.json").write_text('{"name":"fixture-app","scripts":{"start":"node server.cjs"}}', encoding="ascii")
    (project / "server.cjs").write_text(
        "const app = require('node:http').createServer((_, response) => {\n"
        "  response.writeHead(200, {'Content-Type': 'text/html'});\n"
        "  response.end('<h1>Dynamic port fixture</h1><p>' + app.address().port + '</p>');\n"
        "});\n"
        f"app.listen(0, {json.dumps(bind)});\n",
        encoding="ascii",
    )
    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        response = client.post("/api/builds", json={"kind": "folder", "source": str(project)})
        assert response.status_code == 202
        job_id = response.json()["id"]
        path = f"/api/builds/{job_id}"
        try:
            job = wait_ready(client, path)
            record = manager.read(job_id)
            assert job["model_calls"] == 0 and record["plan"]["auto_port"] and record["plan"]["port"] == 8000
            launch = job["launch_path"].removeprefix("/agent/app_builder_agent")
            runner = DockerRunner(job_id)

            def assert_running():
                wrapper = client.get(launch)
                assert wrapper.status_code == 200
                preview = re.search(r'<iframe[^>]+src="([^"]+)"', wrapper.text)[1].removeprefix("/agent/app_builder_agent")
                result = client.get(preview)
                assert result.status_code == 200
                app_port = re.search(r"<h1>Dynamic port fixture</h1><p>(\d+)</p>", result.text)[1]
                assert int(app_port) >= 1024 and app_port != "8000"
                if bind != "0.0.0.0":
                    mode = runner.docker("container", "inspect", "--format", "{{.HostConfig.NetworkMode}}", runner.loopback_bridge)
                    assert mode.startswith("container:")
                    assert runner.docker("exec", runner.loopback_bridge, "printenv", "PROJECT_PORT") == app_port
                else:
                    assert runner.docker("exec", runner.relay, "printenv", "PROJECT_PORT") == app_port
                assert not json.loads(runner.docker("container", "inspect", "--format", "{{json .HostConfig.PortBindings}}", runner.name))

            assert_running()
            if bind == "127.0.0.1":
                runner.docker("stop", "--time", "2", runner.loopback_bridge)
                assert client.get(launch, follow_redirects=False).status_code == 303
                assert wait_ready(client, path)["model_calls"] == 0
                assert_running()
            runner.docker("stop", "--time", "3", runner.name)
            assert client.get(launch, follow_redirects=False).status_code == 303
            assert wait_ready(client, path)["model_calls"] == 0
            assert manager.read(job_id)["prepared_build"]["archive"] == record["prepared_build"]["archive"]
            assert_running()
        finally:
            assert client.delete(path).json() == {"removed": True}


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
@pytest.mark.parametrize(("pin", "lock_name", "lock_content"), [
    ("pnpm@10.33.0+sha512.10568bb4a6afb58c9eb3630da90cc9516417abebd3fabbe6739f0ae795728da1491e9db5a544c76ad8eb7570f5c4bb3d6c637b2cb41bfdcdb47fa823c8649319",
     "pnpm-lock.yaml", "lockfileVersion: '9.0'\nimporters:\n  .: {}\n"),
    ("yarn@4.18.0+sha224.5707fce90df5d8720fae4e85a07ab55e90aa20fded8914893e2ba225",
     "yarn.lock", "__metadata:\n  version: 8\n  cacheKey: 10c0\n"),
], ids=["pnpm", "yarn"])
def test_node_workspace_repairs_its_lockfile_and_restores_offline(tmp_path, monkeypatch, pin, lock_name, lock_content):
    project = tmp_path / "node-workspace"
    app, library = project / "apps/site", project / "packages/shared"
    app.mkdir(parents=True)
    library.mkdir(parents=True)
    tool, _, descriptor = pin.partition("@")
    version = descriptor.partition("+")[0]
    (project / "package.json").write_text(json.dumps({
        "name": "autoyou-workspace", "private": True, "packageManager": pin, "workspaces": ["apps/*", "packages/*"],
    }), encoding="ascii")
    if tool == "pnpm":
        (project / "pnpm-workspace.yaml").write_text("packages:\n- apps/*\n- packages/*\n", encoding="ascii")
    (project / lock_name).write_bytes(lock_content.encode("ascii"))
    (library / "package.json").write_text(
        '{"name":"autoyou-workspace-lib","version":"1.0.0","main":"index.cjs"}', encoding="ascii",
    )
    (library / "index.cjs").write_text("module.exports = 'workspace ready';\n", encoding="ascii")
    (app / "package.json").write_text(json.dumps({
        "name": "autoyou-workspace-site", "version": "1.0.0",
        "scripts": {"build": "node build.cjs", "start": "node server.cjs", "db:migrate": "node setup.cjs"},
        "dependencies": {"autoyou-workspace-lib": "workspace:*", "is-number": "7.0.0"},
    }), encoding="ascii")
    (app / "README.md").write_bytes(f"## Setup\r\n\r\n{tool} run db:migrate\r\n".encode("ascii"))
    (app / "build.cjs").write_text(
        "const {writeFileSync} = require('node:fs');\n"
        "if (!require('is-number')('7')) process.exit(1);\n"
        "writeFileSync('built.txt', require('autoyou-workspace-lib'));\n",
        encoding="ascii",
    )
    (app / "setup.cjs").write_text("require('node:fs').appendFileSync('data/setup.txt', '1');\n", encoding="ascii")
    (app / "server.cjs").write_text(
        "const {readFileSync} = require('node:fs');\n"
        "const message = require('autoyou-workspace-lib');\n"
        "if (!require('is-number')('7') || readFileSync('built.txt', 'utf8') !== message) process.exit(1);\n"
        "require('node:http').createServer((_, result) => {\n"
        "    result.writeHead(200, {'Content-Type': 'text/html'});\n"
        "    result.end('<h1>' + message + '</h1><p>setup: ' + readFileSync('data/setup.txt', 'utf8') + '</p>');\n"
        "}).listen(Number(process.env.PORT), '0.0.0.0');\n",
        encoding="ascii",
    )
    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        created = client.post("/api/builds", json={"kind": "folder", "source": str(project)})
        assert created.status_code == 202
        job_id = created.json()["id"]
        path = f"/api/builds/{job_id}"
        try:
            job = wait_ready(client, path)
            record = manager.read(job_id)
            assert job["model_calls"] == 0
            assert record["plan"]["workdir"] == "apps/site" and record["plan"]["install_workdir"] == "."
            assert record["plan"]["package_manager"] == pin
            frozen_flag = "--frozen-lockfile" if tool == "pnpm" else "--immutable"
            assert frozen_flag not in record["plan"]["install"]
            assert (project / lock_name).read_bytes() == lock_content.encode("ascii")
            launch_path = job["launch_path"].removeprefix("/agent/app_builder_agent")
            runner = DockerRunner(job_id)

            def assert_running():
                response = client.get(launch_path)
                assert response.status_code == 200
                preview = re.search(r'<iframe[^>]+src="([^"]+)"', response.text)[1].removeprefix("/agent/app_builder_agent")
                page = client.get(preview)
                assert page.status_code == 200
                assert "<h1>workspace ready</h1><p>setup: 1</p>" in page.text
                assert runner.docker("exec", runner.name, tool, "--version") == version

            assert_running()
            runner.docker("stop", "--time", "3", runner.name)
            assert client.get(launch_path, follow_redirects=False).status_code == 303
            restored = wait_ready(client, path)
            assert restored["model_calls"] == 0
            assert manager.read(job_id)["prepared_build"]["archive"] == record["prepared_build"]["archive"]
            assert_running()
        finally:
            assert client.delete(path).json() == {"removed": True}


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
def test_compose_dependencies_start_privately_and_restore_with_the_app(tmp_path, monkeypatch):
    project = tmp_path / "managed-services"
    project.mkdir()
    project.joinpath("README.md").write_text("# Database fixture\n\n## Setup\n\nnpm run db:migrate\n", encoding="ascii")
    project.joinpath("compose.yml").write_text("""
services:
  web:
    build: .
    depends_on: [database, cache]
    environment:
      DATABASE_URL: postgresql://fixture_user:ignored-fixture-password@database:5432/fixture_db?application_name=compose_fixture
      REDIS_URL: redis://cache:6379/2
  database:
    image: postgres:16-bookworm
    environment:
      POSTGRES_USER: fixture_user
      POSTGRES_DB: fixture_db
      POSTGRES_PASSWORD: ignored-fixture-password
    ports: ["15432:5432"]
  cache:
    image: redis:7-alpine
    ports: ["16379:6379"]
""", encoding="ascii")
    project.joinpath("package.json").write_text(json.dumps({
        "scripts": {"start": "node server.cjs", "db:migrate": "node bootstrap.cjs"},
        "dependencies": {"pg": "8.16.3", "redis": "5.8.2"},
    }), encoding="ascii")
    project.joinpath("bootstrap.cjs").write_text("""
const {Client} = require("pg");
const {createClient} = require("redis");
const {writeFileSync} = require("node:fs");
async function start() {
    const database = new Client({connectionString: process.env.DATABASE_URL});
    const cache = createClient({url: process.env.REDIS_URL});
    await database.connect();
    await cache.connect();
    await database.query("CREATE TABLE IF NOT EXISTS visits (id INT PRIMARY KEY, tally INT NOT NULL)");
    await database.query("INSERT INTO visits VALUES (1, 0) ON CONFLICT (id) DO NOTHING");
    await cache.setNX("visits", "0");
    await cache.incr("setup_runs");
    await cache.quit();
    await database.end();
    writeFileSync("configured.txt", "fixture ready");
}
start().catch(() => { console.error("Fixture could not prepare its database services"); process.exit(1); });
""", encoding="ascii")
    project.joinpath("server.cjs").write_text("""
const {createServer} = require("node:http");
const {Pool} = require("pg");
const {createClient} = require("redis");
const {existsSync} = require("node:fs");
if (!existsSync("configured.txt")) throw new Error("Fixture setup did not run");
const database = new Pool({connectionString: process.env.DATABASE_URL});
const cache = createClient({url: process.env.REDIS_URL});
cache.on("error", () => {});
cache.connect().then(() => {
    const server = createServer(async (request, reply) => {
        if (request.url === "/") {
            reply.writeHead(200, {"Content-Type": "text/html"});
            reply.end("<h1>Private database fixture</h1>");
            return;
        }
        try {
            if (request.method === "POST") {
                await database.query("UPDATE visits SET tally = tally + 1 WHERE id = 1");
                await cache.incr("visits");
            }
            const saved = await database.query("SELECT tally, current_database() AS name, rolsuper, " +
                                               "current_setting('application_name') AS application_name FROM visits " +
                                               "CROSS JOIN pg_roles WHERE id = 1 AND rolname = current_user");
            reply.writeHead(200, {"Content-Type": "application/json"});
            reply.end(JSON.stringify({postgres: saved.rows[0].tally, database: saved.rows[0].name,
                                      postgres_admin: saved.rows[0].rolsuper,
                                      application_name: saved.rows[0].application_name,
                                      redis: Number(await cache.get("visits")),
                                      setup_runs: Number(await cache.get("setup_runs"))}));
        } catch {
            reply.writeHead(503);
            reply.end();
        }
    });
    server.listen(Number(process.env.PORT), "0.0.0.0");
}).catch(() => { console.error("Fixture cache unavailable"); process.exit(1); });
""", encoding="ascii")

    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        created = client.post("/api/builds", json={"kind": "folder", "source": str(project)})
        assert created.status_code == 202
        job_id = created.json()["id"]
        path = f"/api/builds/{job_id}"
        runner = DockerRunner(job_id)

        def open_app(job):
            shell = client.get(job["launch_path"].removeprefix("/agent/app_builder_agent"))
            assert shell.status_code == 200
            return re.search(r'<iframe[^>]+src="([^"]+)"', shell.text)[1].removeprefix("/agent/app_builder_agent") + "state"

        try:
            job = wait_ready(client, path, seconds=200)
            assert job["model_calls"] == 0
            assert "autoyou-db-" not in json.dumps(job)
            saved_plan = manager.read(job_id)["plan"]
            assert [service["name"] for service in saved_plan["services"]] == ["database", "cache"]
            assert "ignored-fixture-password" not in json.dumps(saved_plan)
            assert saved_plan["setup"] == [["npm", "run", "db:migrate"]]
            archive = manager.read(job_id)["prepared_build"]["archive"]
            app_container = runner.docker("container", "inspect", "--format", "{{.Id}}", runner.name)
            for kind in ("postgres", "redis"):
                assert runner.docker("port", f"{runner.name}-{kind}") == ""
                assert runner._service_state(kind) == "healthy"

            state = open_app(job)
            initial = {"postgres": 0, "database": "fixture_db", "postgres_admin": False, "redis": 0, "setup_runs": 1,
                       "application_name": "compose_fixture"}
            first = {**initial, "postgres": 1, "redis": 1}
            assert client.get(state).json() == initial
            assert client.post(state).json() == first
            redis_container = f"{runner.name}-redis"
            read_cache = 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli --raw -n "$1" GET visits'
            assert runner.docker("exec", redis_container, "sh", "-c", read_cache, "read-cache", "2") == "1"
            assert runner.docker("exec", redis_container, "sh", "-c", read_cache, "read-cache", "0") == ""

            runner.docker("stop", "--time", "5", f"{runner.name}-postgres")
            assert client.get(path + "/verify").json() == {"ready": False}
            launch_path = job["launch_path"].removeprefix("/agent/app_builder_agent")
            assert client.get(launch_path, follow_redirects=False).status_code == 303
            job = wait_ready(client, path)
            assert job["model_calls"] == 0
            assert runner.docker("container", "inspect", "--format", "{{.Id}}", runner.name) == app_container
            assert client.get(open_app(job)).json() == first

            runner.docker("stop", "--time", "5", runner.name, f"{runner.name}-redis")
            with monkeypatch.context() as cold:
                def fail_install(*_args):
                    raise source.BuildError("Restoring a database-backed app attempted a fresh installation")

                cold.setattr(DockerRunner, "prepare", fail_install)
                assert client.get(launch_path, follow_redirects=False).status_code == 303
                job = wait_ready(client, path)
            assert job["model_calls"] == 0
            assert manager.read(job_id)["prepared_build"]["archive"] == archive
            assert client.post(open_app(job)).json() == {**initial, "postgres": 2, "redis": 2}

            # Recreate a missing fixture data volume from the saved project.
            runner._remove("container", f"{runner.name}-redis")
            runner._remove("volume", f"{runner.name}-redis-data")
            assert client.get(launch_path, follow_redirects=False).status_code == 303
            job = wait_ready(client, path, seconds=180)
            assert job["model_calls"] == 0
            assert manager.read(job_id)["prepared_build"]["archive"] != archive
            assert client.get(open_app(job)).json() == {**initial, "postgres": 2}
        finally:
            assert client.delete(path).json() == {"removed": True}
        assert runner.docker("volume", "ls", "--filter", f"label=com.autoyou.app-builder={runner.name}",
                             "--format", "{{.Name}}") == ""


def mysql_family_project_files(kind):
    version, prefix = {"mysql": ("8.4", "MYSQL"), "mariadb": ("11.8", "MARIADB")}[kind]
    return {
        "README.md": "# Database fixture\n\n## Setup\n\nnpm run db:migrate\n\n## Start\n\nnpm start\n",
        "compose.yaml": f"""services:
  web:
    build: .
    depends_on:
      database:
        condition: service_healthy
  database:
    image: {kind}:{version}
    environment:
      {prefix}_USER: fixture_user
      {prefix}_DATABASE: fixture_db
      {prefix}_ROOT_PASSWORD: ignored-fixture-password
    ports: ["33306:3306"]
""",
        "package.json": json.dumps({
            "name": "autoyou-managed-sql-fixture", "scripts": {"start": "node app.cjs", "db:migrate": "node migrate.cjs"},
            "dependencies": {"mysql2": "3.15.3"},
        }),
        "connection.cjs": """const assert = require('node:assert/strict');
const {createConnection} = require('mysql2/promise');

module.exports = function connect() {
  const env = process.env;
  assert.equal(env.DB_HOST, 'database');
  assert.equal(env.DB_PORT, '3306');
  assert.equal(env.DB_DATABASE, 'fixture_db');
  assert.equal(env.DB_USERNAME, 'fixture_user');
  assert.equal(env.MYSQL_PASSWORD, env.DB_PASSWORD);
  assert.equal(env.MYSQL_ROOT_PASSWORD, undefined);
  assert.equal(env.MARIADB_ROOT_PASSWORD, undefined);
  return createConnection(env.DATABASE_URL);
};
""",
        "migrate.cjs": """const connect = require('./connection.cjs');

async function migrate() {
  const db = await connect();
  try {
    await db.execute('CREATE TABLE IF NOT EXISTS visits (id INT PRIMARY KEY, tally INT NOT NULL)');
    await db.execute('INSERT IGNORE INTO visits (id, tally) VALUES (1, 0)');
  } finally {
    await db.end();
  }
}
migrate().catch((error) => { console.error(error.code || error.message); process.exit(1); });
""",
        "app.cjs": """const {createServer} = require('node:http');
const connect = require('./connection.cjs');

async function main() {
  const db = await connect();
  try {
    await db.query('SELECT User FROM mysql.user');
    throw new Error('The app account could read the system accounts.');
  } catch (error) {
    if (error.code !== 'ER_TABLEACCESS_DENIED_ERROR' && error.code !== 'ER_DBACCESS_DENIED_ERROR') throw error;
  }
  const [[identity]] = await db.query('SELECT CURRENT_USER() AS account, DATABASE() AS name, VERSION() AS version');
  createServer(async (request, response) => {
    try {
      if (request.url === '/state' && request.method === 'POST') {
        await db.execute('UPDATE visits SET tally = tally + 1 WHERE id = 1');
      }
      const [[{tally}]] = await db.query('SELECT tally FROM visits WHERE id = 1');
      if (request.url === '/state') {
        response.setHeader('Content-Type', 'application/json');
        response.end(JSON.stringify({...identity, tally}));
      } else {
        response.setHeader('Content-Type', 'text/html');
        response.end('<main>Managed SQL fixture ' + tally + '</main>');
      }
    } catch (error) {
      response.writeHead(503);
      response.end('Database unavailable');
    }
  }).listen(Number(process.env.PORT), '0.0.0.0');
}
main().catch((error) => { console.error(error.code || error.message); process.exit(1); });
""",
    }


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
@pytest.mark.parametrize("kind", ["mysql", "mariadb"])
def test_mysql_family_compose_app_restores_private_database_data(tmp_path, monkeypatch, kind):
    project = tmp_path / "managed-sql-fixture"
    project.mkdir()
    for name, text in mysql_family_project_files(kind).items():
        (project / name).write_text(text, encoding="ascii")

    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        created = client.post("/api/builds", json={"kind": "folder", "source": str(project)})
        assert created.status_code == 202
        job_id = created.json()["id"]
        path = f"/api/builds/{job_id}"
        runner = DockerRunner(job_id)
        database = f"{runner.name}-{kind}"

        def open_state(launch):
            page = client.get(launch)
            assert page.status_code == 200
            preview = re.search(r'<iframe[^>]+src="([^"]+)"', page.text)[1].removeprefix("/agent/app_builder_agent")
            return preview + "state"

        try:
            job = wait_ready(client, path, seconds=200)
            assert job["model_calls"] == 0 and "autoyou-db-" not in json.dumps(job)
            record = manager.read(job_id)
            assert record["plan"]["setup"] == [["npm", "run", "db:migrate"]]
            assert [entry["kind"] for entry in record["plan"]["services"]] == [kind]
            assert runner._service_state(kind) == "healthy"
            assert runner.docker("port", database) == ""
            assert runner.docker("inspect", "--format", "{{.HostConfig.ReadonlyRootfs}} {{.Config.User}}", database) == "true 999:999"

            launch = job["launch_path"].removeprefix("/agent/app_builder_agent")
            state = open_state(launch)
            initial = client.get(state).json()
            assert (initial["tally"], initial["name"], initial["account"]) == (0, "fixture_db", "fixture_user@%")
            if kind == "mariadb":
                assert "mariadb" in initial["version"].lower()
            else:
                assert initial["version"].startswith("8.4.")
            changed = {**initial, "tally": 1}
            assert client.post(state).json() == changed

            # Replace both containers to exercise the saved credentials and private volume.
            runner.docker("stop", "--time", "5", runner.name)
            runner._remove("container", database)
            assert client.get(path + "/verify").json() == {"ready": False}
            assert client.get(launch, follow_redirects=False).status_code == 303
            job = wait_ready(client, path, seconds=150)
            assert job["model_calls"] == 0
            assert manager.read(job_id)["prepared_build"] == record["prepared_build"]
            assert client.get(open_state(launch)).json() == changed
        finally:
            assert client.delete(path).json() == {"removed": True}
        assert runner.docker("volume", "ls", "--filter", f"label=com.autoyou.app-builder={runner.name}",
                             "--format", "{{.Name}}") == ""


def uv_workspace_project_files(*, stale=False):
    lock = Path(__file__).resolve().parents[2] / "fixtures" / "app_builder_uv.lock"
    version = "0.34.3" if stale else "0.35.0"
    return {
        "README.md": "# Locked Python fixture\n\n## Run\n\n`uv run uvicorn app:app`\n",
        "pyproject.toml": f"""[project]
name = "autoyou-uv-fixture"
version = "0.1.0"
requires-python = ">=3.12,<3.13"
dependencies = ["autoyou-appbuilder-locked-workspace-fixture", "uvicorn=={version}"]

[tool.uv.sources]
autoyou-appbuilder-locked-workspace-fixture = {{ workspace = true }}

[tool.uv.workspace]
members = ["packages/shared"]
""",
        "packages/shared/pyproject.toml": """[build-system]
requires = ["setuptools==80.9.0"]
build-backend = "setuptools.build_meta"

[project]
name = "autoyou-appbuilder-locked-workspace-fixture"
version = "0.1.0"
requires-python = ">=3.12,<3.13"
""",
        "packages/shared/autoyou_locked_sample/__init__.py": 'MESSAGE = "Workspace locked dependency verified"\n',
        "app.py": """from uvicorn import __version__
from autoyou_locked_sample import MESSAGE

async def app(scope, receive, send):
    if scope["type"] != "http":
        return
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/html")]})
    await send({"type": "http.response.body", "body": f"<main>{MESSAGE} {__version__}</main>".encode("ascii")})
""",
        "uv.lock": lock.read_text(encoding="ascii"),
    }


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
@pytest.mark.parametrize("stale", [False, True], ids=["locked", "stale"])
def test_uv_workspace_serves_the_saved_environment_without_ollama(tmp_path, monkeypatch, stale):
    project = tmp_path / "uv-workspace"
    files = uv_workspace_project_files(stale=stale)
    for name, body in files.items():
        path = project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body.encode("ascii"))
    prepare = DockerRunner.prepare
    attempts = []

    def track_prepare(self, source_path, plan, workspace, update):
        attempts.append(plan.install)
        return prepare(self, source_path, plan, workspace, update)

    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(DockerRunner, "prepare", track_prepare)
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    payload = {"kind": "folder", "source": str(project)}
    if not stale:
        payload["plan"] = detect_plan(project).to_dict()
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        created = client.post("/api/builds", json=payload)
        assert created.status_code == 202
        job_id = created.json()["id"]
        path = f"/api/builds/{job_id}"
        try:
            job = wait_ready(client, path, seconds=240)
            saved = manager.read(job_id)
            assert saved["prepared_build"]
            runner = DockerRunner(job_id)
            assert runner.docker("exec", runner.name, "test", "!", "-e", f"{runtime.UV_TOOL_PREFIX}/bin/uv") == ""
            for cold in (False, True):
                if cold:
                    runner.docker("stop", "--time", "2", runner.name)
                    assert client.post(path + "/restart").status_code == 202
                    job = wait_ready(client, path)
                assert job["model_calls"] == 0 and client.get(path + "/verify").json() == {"ready": True}
                shell = client.get(job["launch_path"].removeprefix("/agent/app_builder_agent"))
                preview = re.search(r'<iframe[^>]+src="([^"]+)"', shell.text)[1].removeprefix("/agent/app_builder_agent")
                version = "0.34.3" if stale else "0.35.0"
                assert f"<main>Workspace locked dependency verified {version}</main>" in client.get(preview).text

            expected = [["uv", "sync", "--locked", "--no-dev"]]
            if stale:
                expected.append(["uv", "sync", "--no-dev"])
            assert attempts == expected and manager.read(job_id)["prepared_build"] == saved["prepared_build"]
            assert (project / "uv.lock").read_bytes() == files["uv.lock"].encode("ascii")
        finally:
            assert client.delete(path).json() == {"removed": True}


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
@pytest.mark.parametrize("stale", [False, True], ids=["locked", "stale"])
def test_poetry_service_reuses_its_locked_environment_without_ollama(tmp_path, monkeypatch, stale):
    project = tmp_path / "poetry-app"
    project.mkdir()
    lock = Path(__file__).resolve().parents[2] / "fixtures" / "app_builder_poetry.lock"
    original_lock = lock.read_text(encoding="ascii").encode("ascii")
    (project / "poetry.lock").write_bytes(original_lock)
    (project / "README.md").write_text("## Run\n\n`poetry run uvicorn service:app`\n", encoding="ascii")
    dev_constraint = "^3.12" if stale else "^3.11"
    (project / "pyproject.toml").write_text(f'''[tool.poetry]
name = "app-builder-poetry-fixture"
version = "0.1.0"
package-mode = false

[tool.poetry.dependencies]
python = "~3.12"
uvicorn = "^0.56.0"

[tool.poetry.group.dev.dependencies]
idna = "{dev_constraint}"
''', encoding="ascii")
    (project / "service.py").write_text('''from importlib.metadata import version
from importlib.util import find_spec
import sys

async def app(scope, receive, send):
    if scope["type"] != "http":
        return
    isolated = sys.prefix == "/work/.venv" and find_spec("poetry") is None and find_spec("idna") is None
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": f"Uvicorn {version('uvicorn')}, isolated {isolated}".encode("ascii")})
''', encoding="ascii")

    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        created = client.post("/api/builds", json={"kind": "folder", "source": str(project)})
        assert created.status_code == 202
        job_id = created.json()["id"]
        path = f"/api/builds/{job_id}"
        try:
            job = wait_ready(client, path, seconds=240)
            saved = manager.read(job_id)
            assert tuple(saved["plan"]["install"]) == POETRY_INSTALL and saved["prepared_build"]
            runner = DockerRunner(job_id)
            staged_lock = runner.docker("exec", runner.name, "cat", "/work/poetry.lock")
            assert (staged_lock.strip() == original_lock.decode("ascii").strip()) is (not stale)
            assert runner.docker("exec", runner.name, "test", "!", "-e", runtime.POETRY_TOOL_ENV) == ""
            for cold in (False, True):
                if cold:
                    runner.docker("stop", "--time", "2", runner.name)
                    assert client.post(path + "/restart").status_code == 202
                    job = wait_ready(client, path, seconds=120)
                assert job["model_calls"] == 0 and client.get(path + "/verify").json() == {"ready": True}
                shell = client.get(job["launch_path"].removeprefix("/agent/app_builder_agent"))
                assert shell.status_code == 200 and 'id="api-form"' in shell.text
                preview = re.search(r'data-preview="([^"]+)"', shell.text)[1].removeprefix("/agent/app_builder_agent")
                assert client.get(preview).text == "Uvicorn 0.56.0, isolated True"
            assert manager.read(job_id)["prepared_build"] == saved["prepared_build"]
            assert (project / "poetry.lock").read_bytes() == original_lock
        finally:
            assert client.delete(path).json() == {"removed": True}


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
def test_streamlit_widgets_and_files_work_in_the_protected_preview_after_cold_restart(tmp_path, monkeypatch):
    from fastapi import FastAPI

    playwright_api = pytest.importorskip("playwright.sync_api")
    project = tmp_path / "dashboard"
    project.mkdir()
    (project / "requirements.txt").write_text("streamlit==1.68.0\n", encoding="ascii")
    (project / "streamlit_app.py").write_text('''import csv
from io import StringIO
import sys

import streamlit as st

st.title("App Builder dashboard")
st.text(f"Environment {sys.prefix}")
if st.button("Increment"):
    st.session_state.count = st.session_state.get("count", 0) + 1
st.text(f"Count {st.session_state.get('count', 0)}")

uploaded = st.file_uploader("Upload CSV", type="csv")
if uploaded:
    records = csv.DictReader(StringIO(uploaded.getvalue().decode("ascii")))
    total = sum(int(record["value"]) for record in records)
    st.text(f"Total {total}")
    st.download_button("Download summary", f"total\\n{total}\\n", "summary.csv", mime="text/csv")
''', encoding="ascii")

    manager = builds.AppBuilds(tmp_path / "builds")
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    mounted = FastAPI()
    mounted.mount(website.BASE.rstrip("/"), website.create_app(manager))
    identity = [(name.lower().encode("ascii"), value.encode("ascii")) for name, value in OWN_REMOTE.items()]

    async def paired_bridge(scope, receive, send):
        # The paired-device relay adds identity on the server side.
        if scope["type"] in {"http", "websocket"}:
            scope = {**scope, "headers": [*scope["headers"], *identity]}
        await mounted(scope, receive, send)

    with playwright_api.sync_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            pytest.skip("requires the optional Playwright Chromium browser")
        with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client, serve(paired_bridge) as port:
            created = client.post("/api/builds", json={"kind": "folder", "source": str(project)})
            assert created.status_code == 202
            job_id = created.json()["id"]
            path = f"/api/builds/{job_id}"
            try:
                job = wait_ready(client, path, seconds=240)
                saved = manager.read(job_id)
                assert saved["plan"]["framework"] == "streamlit" and saved["prepared_build"]
                with playwright.chromium.launch() as browser:
                    for cold in (False, True):
                        if cold:
                            runner = DockerRunner(job_id)
                            runner.docker("stop", "--time", "2", runner.name)
                            assert client.post(path + "/restart").status_code == 202
                            job = wait_ready(client, path, seconds=120)
                        assert job["model_calls"] == 0 and client.get(path + "/verify").json() == {"ready": True}
                        page = browser.new_page()
                        page.goto(f"http://127.0.0.1:{port}{job['launch_path']}")
                        preview = page.frame_locator("iframe")
                        playwright_api.expect(preview.get_by_role("heading", name="App Builder dashboard")).to_be_visible(
                            timeout=20_000,
                        )
                        playwright_api.expect(preview.get_by_text("Environment /work/.venv")).to_be_visible()
                        preview.get_by_role("button", name="Increment").click()
                        playwright_api.expect(preview.get_by_text("Count 1", exact=True)).to_be_visible()
                        with page.expect_response(lambda response: response.request.method == "PUT"
                                                  and "/_stcore/upload_file/" in response.url) as sent:
                            preview.locator('input[type="file"]').set_input_files({
                                "name": "values.csv", "mimeType": "text/csv", "buffer": b"value\n2\n3\n",
                            })
                        assert sent.value.ok, f"Streamlit rejected the protected upload with HTTP {sent.value.status}."
                        assert sent.value.request.all_headers().get("x-xsrftoken")
                        with requests.put(sent.value.url, files={"file": ("invalid.csv", b"value\n99\n")}, timeout=10) as unsigned:
                            assert unsigned.status_code == 403
                        playwright_api.expect(preview.get_by_text("Total 5", exact=True)).to_be_visible()
                        with page.expect_download() as received:
                            preview.get_by_role("button", name="Download summary").click()
                        assert received.value.suggested_filename == "summary.csv"
                        assert Path(received.value.path()).read_bytes() == b"total\n5\n"
                        page.close()
                    assert manager.read(job_id)["prepared_build"] == saved["prepared_build"]
            finally:
                assert client.delete(path).json() == {"removed": True}


def native_toolchain_project_files(stack):
    if stack == "python":
        return {
            "requirements.txt": "Flask==3.1.2\n--no-binary psycopg2\npsycopg2==2.9.11\n",
            "compose.yaml": """services:
  app:
    build: .
    depends_on: [db]
  db:
    image: postgres:16
""",
            "app.py": '''import os
import psycopg2
from flask import Flask

app = Flask(__name__)

@app.get("/")
def hello():
    with psycopg2.connect(os.environ["DATABASE_URL"]) as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 42")
            result = cursor.fetchone()[0]
    return f"<main>Native PostgreSQL fixture {result}</main>"
''',
        }
    if stack == "node":
        return {
            "package.json": json.dumps({"name": "native-fixture", "scripts": {
                "install": "node-gyp rebuild --nodedir=/usr/local", "start": "node server.cjs",
            }}),
            "binding.gyp": '{"targets":[{"target_name":"fixture","sources":["fixture.cc"]}]}',
            "fixture.cc": '''#include <node_api.h>

napi_value init(napi_env env, napi_value exports) {
    napi_value value;
    napi_create_int32(env, 42, &value);
    napi_set_named_property(env, exports, "number", value);
    return exports;
}

NAPI_MODULE(NODE_GYP_MODULE_NAME, init)
''',
            "server.cjs": '''const http = require("node:http");
const fixture = require("./build/Release/fixture.node");

http.createServer((_request, response) => {
  response.setHeader("Content-Type", "text/html");
  response.end(`<main>Native Node fixture ${fixture.number}</main>`);
}).listen(Number(process.env.PORT), process.env.HOST);
''',
        }
    return {
        "Cargo.toml": '[package]\nname="native-fixture"\nversion="0.1.0"\nedition="2024"\n'
                      '[dependencies]\nopenssl="=0.10.75"\n',
        "src/main.rs": '''use openssl::sha::sha256;

fn main() {
    let input = std::env::args().nth(1).unwrap_or_default();
    if input == "--help" {
        println!("Provide a message to hash.");
    } else {
        for byte in sha256(input.as_bytes()) {
            print!("{byte:02x}");
        }
        println!();
    }
}
''',
    }


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
@pytest.mark.parametrize(("stack", "version", "slim", "marker"), [
    ("python", "3.12", "3.12-slim-bookworm", "Native PostgreSQL fixture 42"),
    ("node", "22", "22-bookworm-slim", "Native Node fixture 42"),
    ("rust", "1.100.1", "1.100.1-slim-bookworm", ""),
])
def test_recovers_missing_native_tools_before_ollama_and_restores_the_prepared_build(tmp_path, monkeypatch, stack, version, slim, marker):
    project = tmp_path / "toolchain-fixture"
    for name, text in native_toolchain_project_files(stack).items():
        path = project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="ascii")
    original_prepare = DockerRunner.prepare
    attempts = []

    def track_prepare(self, source_path, plan, workspace, update):
        attempts.append(plan.image)
        return original_prepare(self, source_path, plan, workspace, update)

    monkeypatch.setattr(DockerRunner, "prepare", track_prepare)
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    manager = builds.AppBuilds(tmp_path / "builds")
    payload = {"kind": "folder", "source": str(project)}
    if stack == "node":
        # An external harness can send its commands and use the same deterministic recovery.
        payload["plan"] = detect_plan(project).to_dict()
    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        created = client.post("/api/builds", json=payload)
        assert created.status_code == 202
        job_id = created.json()["id"]
        path = f"/api/builds/{job_id}"
        try:
            job = wait_ready(client, path, seconds=240)
            assert attempts == [f"{stack}:{slim}", f"{stack}:{version}-bookworm"]
            record = manager.read(job_id)
            assert record["plan"]["native_toolchain"] is True and record["prepared_build"]
            runner = DockerRunner(job_id)
            assert runner.docker("container", "inspect", "--format", "{{.Image}}", runner.name) == record["prepared_build"]["image"]
            for cold_restart in (False, True):
                if cold_restart:
                    runner.docker("stop", "--time", "2", runner.name)
                    assert client.post(path + "/restart").status_code == 202
                    job = wait_ready(client, path)
                assert client.get(path + "/verify").json() == {"ready": True} and job["model_calls"] == 0
                shell = client.get(job["launch_path"].removeprefix("/agent/app_builder_agent"))
                if stack == "rust":
                    assert 'id="run-form"' in shell.text
                    reply = client.post(path + "/invoke", json={"arguments": '"fixture message"'})
                    assert reply.json() == {"output": hashlib.sha256(b"fixture message").hexdigest()}
                else:
                    preview = re.search(r'<iframe[^>]+src="([^"]+)"', shell.text)[1].removeprefix("/agent/app_builder_agent")
                    assert marker in client.get(preview).text
            assert len(attempts) == 2 and manager.read(job_id)["prepared_build"] == record["prepared_build"]
        finally:
            assert client.delete(path).json() == {"removed": True}


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
@pytest.mark.parametrize("stack", ["go", "rust", "dotnet-web", "dotnet-api", "dotnet-cli", "java-api"])
def test_compiled_apps_use_public_dependencies_and_restore_without_the_compiler(tmp_path, monkeypatch, stack):
    project = tmp_path / "compiled-fixture"
    project.mkdir()
    if stack == "go":
        (project / "go.mod").write_text("module example.test/fixture\n\ngo 1.24\n\nrequire github.com/google/uuid v1.6.0\n",
                                       encoding="ascii")
        (project / "go.sum").touch()
        (project / "main.go").write_text('''package main
import ("fmt"; "net/http"; "github.com/google/uuid")
func main() {
    err := http.ListenAndServe(":8123", http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
        w.Header().Set("Content-Type", "text/html")
        fmt.Fprintf(w, "<h1>Go fixture %s</h1>", uuid.Nil.String())
    }))
    if err != nil { panic(err) }
}
''', encoding="ascii")
    elif stack == "rust":
        (project / "Cargo.toml").write_text('[package]\nname="fixture"\nversion="0.1.0"\nedition="2024"\n'
                                           '[dependencies]\nbase64="=0.22.1"\n', encoding="ascii")
        (project / "src").mkdir()
        (project / "src" / "main.rs").write_text('''use base64::{Engine, engine::general_purpose::STANDARD};
fn main() {
    let input = std::env::args().nth(1).unwrap_or_default();
    if input == "--help" { println!("Supply text to encode"); }
    else { println!("{}", STANDARD.encode(input)); }
}
''', encoding="ascii")
    elif stack == "java-api":
        files = maven_reactor_files()
    else:
        web = stack in {"dotnet-web", "dotnet-api"}
        app = project / "src" / "Web" if web else project
        app.mkdir(parents=True, exist_ok=True)
        sdk = "Microsoft.NET.Sdk.Web" if web else "Microsoft.NET.Sdk"
        framework = "net10.0" if web else "net11.0"
        package = ("Microsoft.AspNetCore.OpenApi", "10.0.16") if stack == "dotnet-api" else ("Newtonsoft.Json", "13.0.3")
        (app / "Fixture.csproj").write_text(
            f'<Project Sdk="{sdk}"><PropertyGroup><TargetFramework>{framework}</TargetFramework>'
            '<OutputType>Exe</OutputType><ImplicitUsings>enable</ImplicitUsings></PropertyGroup>'
            f'<ItemGroup><PackageReference Include="{package[0]}" Version="{package[1]}" /></ItemGroup></Project>',
            encoding="ascii",
        )
        if stack == "dotnet-api":
            code = '''var builder = WebApplication.CreateBuilder(args);
builder.Services.AddOpenApi();
var app = builder.Build();
app.MapOpenApi();
app.MapGet("/message", () => new { message = "ASP.NET fixture" });
app.Run();
'''
        elif web:
            pages = app / "Pages"
            pages.mkdir()
            (pages / "Index.cshtml").write_text(
                '''@page
@addTagHelper *, Microsoft.AspNetCore.Mvc.TagHelpers
@inject Microsoft.AspNetCore.Hosting.IWebHostEnvironment HostEnvironment
@using Newtonsoft.Json
<meta name="fixture-root" content="@HostEnvironment.ContentRootPath" />
<link rel="stylesheet" href="~/fixture.css" asp-append-version="true" />
<h1>.NET fixture @Html.Raw(JsonConvert.ToString("NuGet"))</h1>
''', encoding="ascii",
            )
            webroot = app / "wwwroot"
            webroot.mkdir()
            (webroot / "fixture.css").write_bytes(b"h1{color:blue}\n")
            code = '''var builder = WebApplication.CreateBuilder(args);
builder.Services.AddRazorPages();
var app = builder.Build();
app.MapStaticAssets();
app.MapRazorPages();
app.Run();
'''
        else:
            code = '''using System.Text;
using Newtonsoft.Json;
var input = args.FirstOrDefault() ?? "";
if (input == "--help") Console.WriteLine("Supply text to encode");
else {
    var value = JsonConvert.DeserializeObject<string>(JsonConvert.ToString(input)) ?? "";
    Console.WriteLine(Convert.ToBase64String(Encoding.UTF8.GetBytes(value)));
}
'''
        (app / "Program.cs").write_text(code, encoding="ascii")

    async def no_model(_source, _prior, error="", _research=""):
        raise source.BuildError(error or "This recognized project should not use Ollama")

    async def no_research(*_args):
        return ""

    monkeypatch.setattr(builds, "suggested_plan", no_model)
    monkeypatch.setattr(builds, "research_failure", no_research)
    monkeypatch.setattr(website, "_describe_chat_auth_state", lambda *_: {"authenticated": True})
    manager = builds.AppBuilds(tmp_path / "builds")

    def check_app(client, job, path):
        launched = client.get(job["launch_path"].removeprefix("/agent/app_builder_agent"))
        assert launched.status_code == 200
        if stack in {"go", "dotnet-web"}:
            prefix = "/agent/app_builder_agent"
            preview = re.search(r'<iframe[^>]+src="([^"]+)"', launched.text)[1].removeprefix(prefix)
            expected = 'Go fixture 00000000-0000-0000-0000-000000000000' if stack == "go" else '.NET fixture "NuGet"'
            page = client.get(preview)
            assert expected in page.text
            if stack == "dotnet-web":
                assert f'<meta name="fixture-root" content="{DOTNET_PUBLISH_DIR}"' in page.text
                stylesheet = re.search(r'<link rel="stylesheet" href="([^"]+)"', page.text)[1]
                assert stylesheet.startswith(prefix + preview)
                asset = client.get(stylesheet.removeprefix(prefix))
                assert asset.status_code == 200 and asset.text == "h1{color:blue}\n"
        elif stack in {"dotnet-api", "java-api"}:
            schema_path, label = ("/v3/api-docs", "Spring Boot fixture") if stack == "java-api" else (
                "/openapi/v1.json", "ASP.NET fixture",
            )
            assert f'data-schema="{schema_path}"' in launched.text
            preview = re.search(r'data-preview="([^"]+)"', launched.text)[1].removeprefix("/agent/app_builder_agent")
            assert "/message" in client.get(preview + schema_path.lstrip("/")).json()["paths"]
            assert client.get(preview + "message").json() == {"message": label}
            if stack == "java-api":
                assert client.get(preview + "message", headers=SHARED_REMOTE).status_code == 404
        else:
            assert 'id="run-form"' in launched.text
            response = client.post(path + "/invoke", json={"arguments": '"fixture output"'})
            assert response.json() == {"output": base64.b64encode(b"fixture output").decode()}

    def refuse_recompile(*_args):
        raise source.BuildError("Cold recovery must use the prepared executable")

    with TestClient(website.create_app(manager), headers=OWN_REMOTE) as client:
        if stack == "java-api":
            payload = folder_upload({f"Java fixture/{name}": text.encode("ascii") for name, text in files.items()})
            created = client.post("/api/builds", json={"kind": "upload", "source": "Java fixture", "size": len(payload)})
        else:
            created = client.post("/api/builds", json={"kind": "folder", "source": str(project)})
        assert created.status_code == 202
        path = f"/api/builds/{created.json()['id']}"
        try:
            if stack == "java-api":
                assert client.put(path + "/upload?offset=0", content=payload).json() == {"uploaded": len(payload)}
                assert client.post(path + "/finish").status_code == 202
            job = wait_ready(client, path, seconds=540 if stack == "java-api" else 180)
            assert job["model_calls"] == 0
            assert manager.read(job["id"])["prepared_build"]
            check_app(client, job, path)
            runner = DockerRunner(job["id"])
            assert runner.docker("exec", runner.name, "find", BUILD_CACHE_DIR, "-mindepth", "1", "-print", "-quit") == ""
            runner.docker("stop", "--time", "2", runner.name)
            with monkeypatch.context() as cold:
                cold.setattr(DockerRunner, "prepare", refuse_recompile)
                assert client.post(path + "/restart").status_code == 202
                job = wait_ready(client, path)
                assert job["model_calls"] == 0
                check_app(client, job, path)
        finally:
            client.delete(path)


LIVE_APP_FILES = {
    "README.md": b"Install with npm install and run with npm start. The browser opens a socket and an event stream.",
    "package.json": b'{"scripts":{"start":"node app.js"},"dependencies":{"ws":"8.18.3"}}',
    "data/seed.txt": b"seeded from the repository",
    "app.js": b"""
const fs = require('node:fs');
const path = require('node:path');
const {createServer} = require('node:http');
const {WebSocketServer} = require('ws');
const startsFile = path.join(process.env.AUTOYOU_APP_DATA_DIR, 'data', 'starts.txt');
const starts = (fs.existsSync(startsFile) ? Number(fs.readFileSync(startsFile)) : 0) + 1;
fs.writeFileSync(startsFile, String(starts));
const server = createServer((request, response) => {
  if (request.url === '/events') {
    response.writeHead(200, {'Content-Type': 'text/event-stream'});
    response.write('data: live-fixture\\n\\n');
    setTimeout(() => response.end(), 6000);
  } else if (request.url === '/state') {
    response.writeHead(200, {'Content-Type': 'application/json'});
    response.end(JSON.stringify({starts, seed: fs.readFileSync('data/seed.txt', 'utf8')}));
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
    fs.writeFileSync('data/seed.txt', 'updated by the app');
    socket.send(message, {binary});
  });
});
server.listen(Number(process.env.PORT), '0.0.0.0');
""",
}


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_DOCKER") != "1", reason="requires a local Linux Docker engine")
@pytest.mark.parametrize("damage_workload", [False, True], ids=["stopped-workload", "failed-warm-restart"])
def test_app_live_connections_and_restart_keep_runtime_data(tmp_path, monkeypatch, damage_workload):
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
        file = folder / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content)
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
                assert client.get(preview + "state").json() == {"starts": 1, "seed": "seeded from the repository"}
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
                assert client.get(preview + "state").json() == {"starts": 2, "seed": "updated by the app"}
                assert runner.docker("container", "inspect", "--format", "{{.Id}}", runner.name) == original

                # Opening the launch URL should restore the verified npm build
                # when the container is gone or its local command no longer starts.
                assert manager.read(job["id"])["prepared_build"]
                if damage_workload:
                    runner.docker("exec", runner.name, "mv", "/work/app.js", "/work/displaced-app.js")
                    runner.docker("stop", "--time", "2", runner.relay)
                else:
                    runner.docker("stop", "--time", "2", runner.name)
                with monkeypatch.context() as cold:
                    def fail_install(*_args):
                        raise source.BuildError("Snapshot recovery attempted a fresh installation")

                    cold.setattr(DockerRunner, "prepare", fail_install)
                    recovering = client.get(job["launch_path"], follow_redirects=False)
                    assert recovering.status_code == 303
                    job = wait_ready(client, job_path)
                assert job["model_calls"] == 0
                assert runner.docker("container", "inspect", "--format", "{{.Id}}", runner.name) != original
                restored = client.get(job["launch_path"])
                restored_url = re.search(r'<iframe[^>]+src="([^"]+)"', restored.text)[1]
                assert client.get(restored_url + "state").json() == {"starts": 3, "seed": "updated by the app"}
            finally:
                assert client.delete(job_path).json() == {"removed": True}
            assert runner.docker("volume", "ls", "--filter", f"name={runner.data_volume}", "--format", "{{.Name}}") == ""


@pytest.mark.skipif(os.getenv("AUTOYOU_APP_BUILDER_LIVE_PEER") != "1", reason="requires a local WebRTC test environment")
def test_imported_app_socket_over_a_real_webrtc_datachannel(tmp_path, monkeypatch, caplog):
    from aiortc import RTCConfiguration, RTCPeerConnection
    from fastapi import FastAPI, Request, Response, WebSocket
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
    exported_bytes = b"AutoYou file fixture: caf\xe9\xff\r\n" * 4096

    @relay.put("/file-fixture")
    async def export_file(request: Request):
        assert request.headers.get("x-xsrftoken") == "synthetic-token"
        async with request.form() as form:
            content = await form["file"].read()
        return Response(hashlib.sha256(content).hexdigest(), media_type="text/plain",
                        headers={"Content-Disposition": 'attachment; filename="checksum.txt"'})

    @relay.get("/download-fixture")
    async def download_file():
        return Response(exported_bytes, media_type="text/plain; charset=iso-8859-1",
                        headers={"Content-Disposition": 'attachment; filename="export.txt"'})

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
    asset = browser_assets.parse_asset("https://cdn.jsdelivr.net/npm/example@1.2.3/app.js")
    asset_folder = manager.path(job_id) / browser_assets.ASSET_DIRECTORY
    asset_folder.mkdir()
    asset_content = "window.assetFromAutoYou = true;"
    asset.cached_file(asset_folder).write_text(asset_content, encoding="ascii")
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
        for kind in (MessageType.CHAT, MessageType.VOICE_CALL_CONTROL, MessageType.HTTP_RESPONSE, MessageType.HTTP_STREAM_OPEN,
                     MessageType.HTTP_STREAM_DATA, MessageType.HTTP_STREAM_END, MessageType.HTTP_WS_UPGRADE,
                     MessageType.HTTP_WS_DATA, MessageType.HTTP_WS_CLOSE):
            client.register_handler(kind, messages.put)

        def upgrade(target):
            return create_http_request_message("GET", target, {"Upgrade": "websocket", "Sec-WebSocket-Protocol": "fixture"},
                                               session_id=owner)

        async def browser_request(method, target, body=None, *, headers=None, expected_headers=None):
            headers = dict(headers or {})
            if isinstance(body, bytes):
                headers.setdefault("Content-Type", "application/octet-stream")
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
            assert response.payload["request_id"] == request.header.message_id
            if expected_headers:
                received_headers = {name.lower(): value for name, value in response.payload["headers"].items()}
                received_headers.update((name.lower(), value) for name, value in response.payload.get("raw_headers") or ())
                for name, value in expected_headers.items():
                    assert received_headers.get(name) == value
            if response.header.message_type == MessageType.HTTP_STREAM_OPEN:
                result = bytearray()
                while True:
                    frame = await asyncio.wait_for(messages.get(), timeout=12)
                    assert frame.payload["request_id"] == request.header.message_id
                    if frame.header.message_type == MessageType.HTTP_STREAM_END:
                        return response.payload["status_code"], bytes(result)
                    assert frame.header.message_type == MessageType.HTTP_STREAM_DATA
                    piece = frame.payload["data"]
                    assert piece.startswith("base64:")
                    result.extend(base64.b64decode(piece.removeprefix("base64:"), validate=True))
            assert response.header.message_type == MessageType.HTTP_RESPONSE
            text = response.payload["body"]
            if response.payload.get("compressed"):
                text = gzip.decompress(base64.b64decode(text)).decode("utf-8")
            return response.payload["status_code"], text

        builds_path = "/agent/app_builder_agent/api/builds"

        async def begin_upload(kind, title, data, **options):
            code, text = await browser_request("POST", builds_path,
                                               {"kind": kind, "source": title, "size": len(data), **options})
            assert code == 202, text
            created = json.loads(text)
            return f"{builds_path}/{created['id']}", created

        async def finish_upload(job_path, created, data, *, start=0):
            chunk_size = created["upload_chunk_bytes"]
            assert chunk_size == source.REMOTE_UPLOAD_CHUNK_BYTES
            for offset in range(start, len(data), chunk_size):
                code, text = await browser_request("PUT", f"{job_path}/upload?offset={offset}", data[offset:offset + chunk_size])
                assert code == 200 and json.loads(text)["uploaded"] == min(len(data), offset + chunk_size), text
            assert (await browser_request("POST", f"{job_path}/finish"))[0] == 202
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                code, text = await browser_request("GET", job_path)
                assert code == 200, text
                job = json.loads(text)
                if job["phase"] == "ready":
                    assert job["model_calls"] == 0
                    return job
                assert job["phase"] != "failed", job["message"]
                await asyncio.sleep(0.2)
            pytest.fail("The paired browser's import did not become ready")

        async def import_project_snapshot():
            capabilities = builds_path + "?capabilities=true"
            code, body = await browser_request("GET", capabilities)
            assert code == 200 and json.loads(body)["upload_sha256"] is True
            code, guide = await browser_request("GET", "/agent/app_builder_agent/assets/app-builder/UPLOAD.md")
            assert code == 200 and "upload_receipt" in (guide.decode() if isinstance(guide, bytes) else guide)
            archive = io.BytesIO()
            contents = hashlib.shake_256(b"paired project snapshot").digest(70 * 1024)
            with zipfile.ZipFile(archive, "w") as package:
                package.writestr("Mobile Fixture/public/index.html", "<!doctype html><h1>Paired folder snapshot</h1>")
                package.writestr("Mobile Fixture/public/sample.bin", contents)
                package.writestr("__MACOSX/._Mobile Fixture", b"synthetic archive metadata")
            data = archive.getvalue()
            digest = hashlib.sha256(data).hexdigest()
            job_path, created = await begin_upload("archive", "Mobile Fixture.zip", data, sha256=digest,
                                                   upload_key="b" * 32,
                                                   plan={"stack": "python", "mode": "static", "directory": "public"})
            try:
                first = created["upload_chunk_bytes"]
                assert created["sha256"] == digest and len(created["upload_receipt"]) == 64
                code, progress = await browser_request("PUT", f"{job_path}/upload?offset=0", data[:first])
                assert code == 200 and json.loads(progress)["uploaded"] == first
                code, body = await browser_request("GET", capabilities)
                resumed = next(item for item in json.loads(body)["builds"] if item["id"] == created["id"])
                assert code == 200 and resumed["uploaded"] == first and resumed["sha256"] == digest
                assert resumed["upload_receipt"] == created["upload_receipt"]
                job = await finish_upload(job_path, created, data, start=first)
                assert (manager.path(job["id"]) / "source/Mobile Fixture/public/sample.bin").read_bytes() == contents
                code, result = await browser_request("GET", f"{job_path}/verify")
                assert code == 200 and json.loads(result) == {"ready": True}
                code, shell = await browser_request("GET", job["launch_path"])
                assert code == 200
                preview = re.search(r'<iframe[^>]+src="([^"]+)"', shell)[1]
                code, page = await browser_request("GET", preview)
                assert code == 200 and "Paired folder snapshot" in page
                assert await browser_request("GET", preview + "sample.bin") == (200, contents)
            finally:
                assert (await browser_request("DELETE", job_path))[0] == 200

        async def import_folder():
            data = folder_upload({
                "Remote Fixture/package.json": b'{"name":"paired-fixture","scripts":{"start":"node server.cjs"}}',
                "Remote Fixture/payload.txt": b"n" * 70_000,
                "Remote Fixture/schema.json": (
                    b'{"openapi":"3.1.0","info":{"title":"Paired fixture","version":"1.0"},'
                    b'"paths":{"/info":{"get":{"summary":"Read folder","parameters":[{"in":"query","name":"label",'
                    b'"schema":{"type":"string"}}],"responses":{"200":{"description":"Folder details"}}}}}}'
                ),
                "Remote Fixture/server.cjs": (
                    b"const {readFileSync, statSync} = require('node:fs');\n"
                    b"require('node:http').createServer((request, response) => {\n"
                    b"  const url = new URL(request.url, 'http://localhost');\n"
                    b"  if (url.pathname === '/openapi.json') {\n"
                    b"    response.writeHead(200, {'Content-Type': 'application/json'});\n"
                    b"    response.end(readFileSync('schema.json'));\n"
                    b"  } else if (url.pathname === '/info') {\n"
                    b"    response.writeHead(200, {'Content-Type': 'application/json'});\n"
                    b"    response.end(JSON.stringify({label: url.searchParams.get('label'), bytes: statSync('payload.txt').size}));\n"
                    b"  } else response.writeHead(404).end();\n"
                    b"}).listen(0, '127.0.0.1');\n"
                ),
            })
            job_path, created = await begin_upload("upload", "Remote Fixture", data)
            try:
                job = await finish_upload(job_path, created, data)
                code, shell = await browser_request("GET", job["launch_path"])
                assert code == 200 and 'id="api-operation"' in shell and 'data-schema="/openapi.json"' in shell
                preview = re.search(r'data-preview="([^"]+)"', shell)[1]
                code, schema = await browser_request("GET", preview + "openapi.json")
                assert code == 200 and "get" in json.loads(schema)["paths"]["/info"]
                code, content = await browser_request("GET", preview + "info?label=paired+fixture")
                assert code == 200 and json.loads(content) == {"label": "paired fixture", "bytes": 70000}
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

            code, body = await browser_request("GET", "/api/agent-directory")
            assert code == 200
            assert any(entry["agent_name"] == agent["agent_name"] and entry["launch_path"] == agent["launch_path"]
                       for entry in json.loads(body)["agents"])
            engine.remember_device_ownership(identity, "shared")
            try:
                code, body = await browser_request("GET", "/api/agent-directory")
                assert code == 200 and agent["agent_name"] not in json.loads(body)["agent_names"]
            finally:
                engine.remember_device_ownership(identity, "own")

            assert await client.send_message(upgrade("/agent/app_builder_agent/"))
            rejected = await asyncio.wait_for(messages.get(), timeout=10)
            assert rejected.header.message_type == MessageType.HTTP_WS_CLOSE

            preview = path.rsplit("/", 1)[0]
            asset_path = f"{preview}/{browser_assets.ASSET_ROUTE}/{asset.host}{asset.path}"
            assert await browser_request("GET", asset_path) == (200, asset_content)
            sample = hashlib.shake_256(b"protected file fixture").digest(256 * 1024)
            payload = (b'--autoyou-fixture\r\nContent-Disposition: form-data; name="file"; filename="sample.txt"\r\n'
                       b'Content-Type: application/octet-stream\r\n\r\n' + sample + b'\r\n--autoyou-fixture--\r\n')
            assert await browser_request(
                "PUT", preview + "/file-fixture", payload,
                headers={"Content-Type": "multipart/form-data; boundary=autoyou-fixture", "X-Xsrftoken": "synthetic-token"},
                expected_headers={"content-disposition": 'attachment; filename="checksum.txt"'},
            ) == (200, hashlib.sha256(sample).hexdigest().encode("ascii"))
            assert await browser_request(
                "GET", preview + "/download-fixture",
                expected_headers={"content-disposition": 'attachment; filename="export.txt"',
                                  "content-type": "text/plain; charset=iso-8859-1",
                                  "content-length": str(len(exported_bytes))},
            ) == (200, exported_bytes)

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

            await import_project_snapshot()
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
            client.disconnect()
            host.disconnect()
            await sessions.shutdown()
            async with asyncio.timeout(10):
                await asyncio.gather(client_peer.close(), server_peer.close())

    with serve(relay, ssl_keyfile=str(key_file), ssl_certfile=str(certificate_file)) as port:
        job = manager._write({"id": job_id, "created": time.time(), "phase": "ready", "port": port,
                              "fingerprint": fingerprint, "agent": agent, "plan": {"mode": "web"}})
        grant = manager.grant(job)
        path = f"/agent/app_builder_agent/runtime/{job_id}/{grant}/socket"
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
                # aioice's UDP close callback can stall on the Windows Proactor loop.
                with (
                    caplog.at_level("INFO", logger="autoyou.server"),
                    asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as peer_loop,
                ):
                    peer_loop.run(exchange(path))
                assert "/runtime/[redacted]/" in caplog.text and grant not in caplog.text
