"""Persist submitted projects and publish only verified builds."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import shlex
import shutil
import threading
import time
from contextlib import suppress
from dataclasses import dataclass, field, replace
from itertools import islice
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from filelock import FileLock, Timeout
from yarl import URL

from autoyou_agents.agent_builder_agent.imported_app import scaffold_imported_app
from autoyou_agents.website_agent.imported_app import imported_app_frontend
from shared.platform_runtime import get_mutable_data_dir, get_user_data_dir
from shared.secure_storage import SecureStorageError, load_secure_json, save_secure_json

from .broker import REGISTRY_UNAVAILABLE
from .browser_assets import MAX_DOCUMENT_BYTES, prepare_browser_assets
from .fastapi_project import FASTAPI_SECRET
from .php_runtime import LARAVEL_APP_KEY
from .plan import (MAX_ARGUMENTS, MAX_MODEL_CALLS, NATIVE_IMAGE_PATTERNS, BuildPlan, InvalidModelPlan, NoSourceRepair, detect_plan,
                   read_text, resolve_node_runtime, retry_node_runtime, suggested_plan)
from .repository import stage_project_url
from .runner import (DJANGO_SIGNING_KEY, FRONTEND_NAME, LOOPBACK, PREPARED_NAME, PREVIEW_NETWORK_ENV, RELAY_PORT, START_COMMAND_EXITED,
                     AppEndpoint, DockerCommandError, DockerRunner, FrontendBuildError, RuntimeUnavailable, relay_name, verify_http)
from .services import SERVICE_SECRET, discover_services
from .source import (DEFAULT_PROJECT_TITLE, MAX_SOURCE_BYTES, ArchiveLocation, BuildError, copy_folder,
                     extract_archive, project_archives, project_root, relative_parts, unpack_browser_folder)
from .static_site import static_directory, verify_static_site

LOGGER = logging.getLogger(__name__)
MAX_JOBS = 20
MAX_PENDING = 4
MAX_UPLOAD_BYTES = MAX_SOURCE_BYTES + 4 * 1024 * 1024 + 4
PUBLIC_FIELDS = {"id", "title", "kind", "phase", "message", "updated", "created", "model_calls", "size", "uploaded"}
ACTIVE_PHASES = {"queued", "importing", "planning", "preparing", "installing", "building", "configuring", "verifying", "repairing"}
REGISTRY_CONNECTION_ERROR = re.compile(
    rf"{re.escape(REGISTRY_UNAVAILABLE)}|\b(?:temporary failure in name resolution|getaddrinfo EAI_AGAIN|"
    r"could not resolve (?:host|proxy))\b", re.IGNORECASE,
)
NATIVE_TOOLCHAIN_ERROR = re.compile(
    r"(?:\b(?:gcc|g\+\+|cc|c\+\+|make|pkg-config|pg_config|mysql_config|mariadb_config|python3): (?:command )?not found\b"
    r"|\bpg_config executable not found\b"
    r"|\bpkg-config command could not be found\b"
    r"|\bCould not find any Python installation to use\b"
    r"|\bCould not find directory of OpenSSL installation\b"
    r"|\blinker [\x60'\"](?:cc|gcc|g\+\+)[\x60'\"] not found\b"
    r"|\bspawn (?:gcc|g\+\+|cc|make|pkg-config|python3) ENOENT\b"
    r"|\bcommand ['\"](?:/usr/bin/)?(?:gcc|g\+\+|cc|c\+\+|make|pkg-config)['\"] failed: "
    r"(?:\[Errno 2\] )?No such file or directory\b"
    r"|\bfatal error: (?:libpq-fe\.h|openssl/ssl\.h|zlib\.h|ffi\.h|jpeglib\.h|png\.h|yaml\.h): "
    r"No such file or directory\b)", re.IGNORECASE,
)


class AppCookieJar(aiohttp.CookieJar):
    """Keep an app's HTTP session inside its scoped preview."""

    def __init__(self, host: str):
        super().__init__(unsafe=host == LOOPBACK)
        self._app_host = host

    def update_cookies(self, cookies, response_url=URL()):
        if not cookies or response_url.raw_host != self._app_host:
            return
        items = cookies.items() if hasattr(cookies, "items") else cookies
        bounded = [(name, value) for name, value in islice(items, 32) if len(name) + len(str(value)) <= 4096]
        if len(self) + len(bounded) > 32:
            self.clear()
        super().update_cookies(bounded, response_url)

    def browser_cookie(self, name: str, url: URL) -> str:
        if url.raw_host != self._app_host:
            return ""
        selected = self.filter_cookies(url).get(name)
        if selected is None or any(cookie.key == name and cookie.value == selected.value and cookie["httponly"]
                                   for cookie in self):
            return ""
        return selected.value


@dataclass
class PreviewGrant:
    job_id: str
    expires_at: float
    revision: float
    host: str
    cookies: AppCookieJar | None = None
    storage: dict[str, dict[str, str]] = field(default_factory=dict)
    root_document_base: bool = False
    framework: str = ""


def builds_root() -> Path:
    if os.getenv(PREVIEW_NETWORK_ENV, "").strip():
        # Source and compiled Compose images mount the per-user state directory.
        return get_user_data_dir() / "app_builder"
    return get_mutable_data_dir(anchor=Path(__file__).resolve().parents[2]) / "app_builder"


def _project_title(value: str) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", "", value)[:100] or DEFAULT_PROJECT_TITLE


def load_records(root: Path) -> list[dict]:
    jobs = []
    for path in root.glob("*/job.json"):
        if not re.fullmatch(r"[0-9a-f]{24}", path.parent.name):
            continue
        with suppress(OSError, SecureStorageError):
            value = load_secure_json(path)
            if (isinstance(value, dict) and value.get("id") == path.parent.name
                    and isinstance(value.get("created"), (int, float)) and "phase" in value):
                jobs.append(value)
    return sorted(jobs, key=lambda entry: entry["created"], reverse=True)


def _ready_agents():
    return (job["agent"] for job in load_records(builds_root())
            if job.get("phase") == "ready" and job.get("agent"))


def catalog_entries() -> list[dict]:
    return [imported_app_frontend(agent) for agent in _ready_agents()]


def ready_agent(name: str) -> dict[str, str] | None:
    return next((agent for agent in _ready_agents() if agent["agent_name"] == name), None)


def _preview_host(job: dict) -> str | None:
    host = job.get("relay_host", LOOPBACK)
    if host == LOOPBACK or (host == relay_name(job["id"]) and job.get("port") == RELAY_PORT):
        return host
    return None


def _safe_diagnostic(value: Any) -> str:
    text = str(value)
    for pattern in (SERVICE_SECRET, DJANGO_SIGNING_KEY, LARAVEL_APP_KEY, FASTAPI_SECRET):
        text = pattern.sub("[redacted]", text)
    text = text[-2200:]
    # Never echo credentials from package URLs or token-like environment values.
    text = re.sub(r"(?:https?|postgres(?:ql)?|rediss?|(?:mysqlx?|mariadb)(?:\+[a-z0-9_.-]+)?)://[^\s]+",
                  lambda match: _url_without_secrets(match[0]), text, flags=re.IGNORECASE)
    text = re.sub(r"(?i)([\w.-]*(?:secret|token|password|api_key)[\w.-]*\s*[:=]\s*)[^\s,;]+", r"\1[redacted]", text)
    return text


def _url_without_secrets(value: str) -> str:
    try:
        parsed = urlsplit(value)
        return f"{parsed.scheme}://{parsed.hostname or 'host'}{parsed.path}"
    except ValueError:
        return "[redacted URL]"


async def research_failure(plan: BuildPlan, error: str) -> str:
    lowered = error.lower()
    issue = next((label for words, label in (
        (("lockfile", "package-lock", "eresolve"), "lockfile dependency resolution"),
        (("no matching distribution", "requires-python", "unsupported engine", "node-gyp"), "Linux runtime and package version compatibility"),
        (("cannot import name", "modulenotfounderror", "err_module_not_found"), "module imports and library version compatibility"),
        (("healthy http", "connection refused", "address already"), "HTTP server binding host port"),
        (("failed building wheel", "compiler", "gcc"), "Linux wheels and build dependencies"),
        (("nu1101", "nu1301", "netsdk1045"), "NuGet restore or SDK target framework compatibility"),
        (("invalid target release", "dependencyresolutionexception", "non-resolvable parent pom"),
         "Maven dependency resolution and Java compiler compatibility"),
    ) if any(word in lowered for word in words)), "common dependency installation errors in Linux containers")
    # The query is entirely derived from a fixed vocabulary. README, private
    # repository names, machine paths and logs stay on the computer.
    ecosystem = {"python": "Python pip", "node": f"Node {plan.node_manager}", "go": "Go modules",
                 "rust": "Rust Cargo", "dotnet": ".NET NuGet", "java": "Java Maven", "php": "PHP Composer Laravel"}[plan.stack]
    query = f"{ecosystem} documentation {issue}"
    guidance = ""
    # Flask and Jinja release notes direct callers to MarkupSafe for these exports.
    if plan.stack == "python" and (move := re.search(
        r"\bImportError: cannot import name ['\"](Markup|escape)['\"] from ['\"](flask|jinja2)['\"]", error
    )):
        symbol, library = move.groups()
        query = f"{library} documentation {symbol} import from MarkupSafe"
        guidance = (f"Use 'from markupsafe import {symbol}' to keep {symbol} available. "
                    f"Keep the other names in the existing {library} import.")
    try:
        from autoyou_agents.internet_agent.internet_tool import internet_search

        result = await asyncio.wait_for(internet_search(query, max_results=3), timeout=15)
        snippets = [str(item.get("snippet") or item.get("title") or "")[:400]
                    for item in result.get("results", [])[:3] if isinstance(item, dict)]
    except Exception:
        snippets = []
    return "\n".join(filter(None, [guidance, *snippets]))


def _refresh_install(plan: BuildPlan, error: str) -> list[str] | None:
    command = plan.install
    if not command:
        return None
    lowered = error.lower()
    if (plan.uses_uv and "--locked" in command
            and "the lockfile at `uv.lock` needs to be updated, but `--locked` was provided" in lowered):
        return [arg for arg in command if arg != "--locked"]
    if plan.stack != "node":
        return None
    if command[:2] == ["npm", "ci"] and any(hint in lowered for hint in ("in sync", "lockfile", "usage: npm ci")):
        return ["npm", "install", *command[2:]]
    if command[:2] == ["pnpm", "install"] and "--frozen-lockfile" in command and any(
        hint in lowered for hint in ("outdated_lockfile", "lockfile_config_mismatch")
    ):
        return ["--no-frozen-lockfile" if arg == "--frozen-lockfile" else arg for arg in command]
    if command[:2] == ["bun", "install"] and "--frozen-lockfile" in command and "lockfile had changes" in lowered:
        return [arg for arg in command if arg != "--frozen-lockfile"]
    if command[:2] == ["yarn", "install"] and (
        ("--immutable" in command and "yn0028" in lowered)
        or ("--frozen-lockfile" in command and "lockfile needs to be updated" in lowered)
    ):
        return [arg for arg in command if arg not in {"--immutable", "--frozen-lockfile"}]
    return None


def _retry_start_command(plan: BuildPlan, error: str) -> list[str] | None:
    if plan.mode != "web" or not plan.run or START_COMMAND_EXITED not in error:
        return None
    command = re.escape(shlex.join(plan.run))
    flag = r"--[a-zA-Z][a-zA-Z0-9-]{0,39}"
    suggestions = {
        tuple(match.split()) for match in re.findall(
            rf"(?i:\b(?:use|run|try)[ \t]+)`?{command}[ \t]+((?:{flag}[ \t]+){{0,3}}{flag})"
            rf"(?=`|\.(?=[ \t\r\n]|$)|[ \t]*(?:[\r\n]|$))", error,
        )
    }
    if len(suggestions) != 1:
        return None
    flags, = suggestions
    if len(plan.run) + len(flags) > MAX_ARGUMENTS or len(set(flags)) != len(flags) or set(flags).intersection(plan.run):
        return None
    return [*plan.run, *flags]


class AppBuilds:
    def __init__(self, root: Path | None = None):
        self.root = root or builds_root()
        self.workers: dict[str, threading.Thread] = {}
        self.queue = threading.Lock()
        self.lock = threading.RLock()
        self.previews: dict[str, PreviewGrant] = {}
        self.active_cli: set[str] = set()
        self.removing: set[str] = set()

    def path(self, job_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{24}", job_id):
            raise KeyError(job_id)
        return self.root / job_id

    def _remove_tree(self, path: Path) -> None:
        resolved = path.resolve()
        root = self.root.resolve()
        if resolved == root or not resolved.is_relative_to(root) or path.is_symlink():
            raise BuildError("The build workspace is outside App Builder's data directory.")
        shutil.rmtree(path)

    def read(self, job_id: str) -> dict:
        job = load_secure_json(self.path(job_id) / "job.json")
        if not isinstance(job, dict) or job.get("id") != job_id:
            raise KeyError(job_id)
        return job

    @staticmethod
    def public(job: dict, *, include_upload_receipt: bool = False) -> dict:
        result = {key: value for key, value in job.items() if key in PUBLIC_FIELDS}
        if job["phase"] == "ready":
            result["launch_path"] = job["agent"]["launch_path"]
            result["agent_name"] = job["agent"]["agent_name"]
            result["mode"] = job["plan"]["mode"]
        elif include_upload_receipt and job["phase"] == "uploading":
            if job.get("upload_key"):
                result["upload_receipt"] = hashlib.sha256(f"upload:{job['id']}:{job['upload_key']}".encode()).hexdigest()
            if job.get("upload_sha256"):
                result["sha256"] = job["upload_sha256"]
        return result

    def list(self, *, include_upload_receipt: bool = False) -> list[dict]:
        return [self.public(job, include_upload_receipt=include_upload_receipt) for job in load_records(self.root)]

    def _write(self, job: dict) -> dict:
        folder = self.path(job["id"])
        job["updated"] = time.time()
        save_secure_json(folder / "job.json", job)
        return job

    def update(self, job_id: str, **changes) -> dict:
        with self.lock:
            job = self.read(job_id)
            job.update(changes)
            return self._write(job)

    def create(self, kind: str, value: str, length: int = 0, *, plan: dict | None = None,
               upload_key: str | None = None, sha256: str | None = None) -> dict:
        requested_plan = BuildPlan.parse(plan).to_dict() if plan is not None else None
        locations = ()
        if kind == "url":
            locations, title = project_archives(value)
            value = locations[0].url
        elif kind == "folder":
            if len(value) > 1024 or value.startswith(("\\\\", "//")):
                raise BuildError("Use an absolute folder on the AutoYou computer.")
            source = Path(value).expanduser()
            if not source.is_absolute() or not source.is_dir():
                raise BuildError("Use an existing absolute folder path on the AutoYou computer.")
            source = source.resolve()
            if self.root.resolve().is_relative_to(source) or source.is_relative_to(self.root.resolve()):
                raise BuildError("Use a project folder outside App Builder's data directory.")
            value, title = str(source), source.name
        elif kind in {"upload", "archive"}:
            if type(length) is not int or not 0 < length <= (MAX_UPLOAD_BYTES if kind == "upload" else MAX_SOURCE_BYTES):
                raise BuildError("The file upload is empty or exceeds the 256 MB project limit.")
            title = value.replace("\\", "/").rsplit("/", 1)[-1]
            value = ""
        else:
            raise BuildError("Choose a repository URL, server folder, or upload.")

        pending = kind in {"upload", "archive"}
        job = {"id": secrets.token_hex(12), "title": _project_title(title),
               "kind": kind, "source": value, "created": time.time(), "phase": "uploading" if pending else "queued",
               "message": "Waiting for files." if pending else "Queued for build.", "model_calls": 0,
               "size": length if pending else 0, "uploaded": 0}
        if any(location.directory for location in locations):
            job["archive_locations"] = locations
        if requested_plan is not None:
            job["requested_plan"] = requested_plan
        if sha256 is not None:
            if not pending or not isinstance(sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", sha256):
                raise BuildError("An upload SHA-256 digest must contain 64 lowercase hexadecimal characters.")
            job["upload_sha256"] = sha256
        if upload_key is not None:
            if not pending or not isinstance(upload_key, str) or not re.fullmatch(r"[0-9a-f]{32}", upload_key):
                raise BuildError("The upload request ID is invalid.")
            job["upload_key"] = upload_key
            request = [kind, job["title"], length, sha256, requested_plan]
            job["upload_request_hash"] = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
        with self.lock:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            records = load_records(self.root)
            if upload_key is not None:
                existing = next((record for record in records if record.get("upload_key") == upload_key), None)
                if existing is not None:
                    recorded_hash = existing.get("upload_request_hash")
                    if recorded_hash is None:
                        matches = sha256 is None and all(existing[key] == job[key] for key in ("kind", "title", "size"))
                    else:
                        matches = recorded_hash == job["upload_request_hash"]
                    if not matches:
                        raise BuildError("This upload request ID belongs to another project.")
                    return self.public(existing, include_upload_receipt=True)
            if len(records) >= MAX_JOBS:
                raise BuildError("Remove a build before importing another project.")
            if sum(entry["phase"] in ACTIVE_PHASES | {"uploading"} for entry in records) >= MAX_PENDING:
                raise BuildError("The build queue is full. Try again after a build finishes.")
            self.path(job["id"]).mkdir(mode=0o700)
            self._write(job)
        if not pending:
            self.schedule(job["id"])
        return self.public(job, include_upload_receipt=True)

    def upload(self, job_id: str, offset: int, data: bytes) -> dict:
        with self.lock:
            if job_id in self.removing:
                raise BuildError("This project is being removed.")
            job = self.read(job_id)
            if job["phase"] != "uploading":
                raise BuildError("This upload is already complete.")
            path = self.path(job_id) / "upload.bin"
            current = path.stat().st_size if path.exists() else 0
            if offset != current:
                return {"uploaded": current, "expected_offset": True}
            if not data or current + len(data) > job["size"]:
                raise BuildError("The upload chunk exceeds the declared file size.")
            with path.open("ab") as stream:
                stream.write(data)
            return {"uploaded": self.update(job_id, uploaded=current + len(data))["uploaded"]}

    def finish_upload(self, job_id: str) -> dict:
        with self.lock:
            if job_id in self.removing:
                raise BuildError("This project is being removed.")
            job = self.read(job_id)
            if job["phase"] != "uploading":
                return self.public(job)
            path = self.path(job_id) / "upload.bin"
            if not path.is_file() or path.stat().st_size != job["size"]:
                raise BuildError("Wait for the entire folder or archive to upload.")
            if expected := job.get("upload_sha256"):
                with path.open("rb") as stream:
                    actual = hashlib.file_digest(stream, "sha256").hexdigest()
                if actual != expected:
                    self.update(job_id, uploaded=0, message="Upload checksum did not match. Waiting for files.")
                    path.unlink(missing_ok=True)
                    raise BuildError("The upload SHA-256 did not match. Upload the same file again from offset zero.")
            queued = self.update(job_id, phase="queued", message="Files saved. Queued for build.", uploaded=job["size"])
        self.schedule(job_id)
        return self.public(queued)

    def schedule(self, job_id: str) -> None:
        # The managed website can restart independently of the build queue.
        with self.lock:
            if job_id not in self.workers:
                worker = threading.Thread(target=self._work, args=(job_id,), daemon=True, name=f"app-build-{job_id[:8]}")
                self.workers[job_id] = worker
                worker.start()

    def resume(self) -> None:
        for job in load_records(self.root):
            if job["phase"] in ACTIVE_PHASES:
                self.schedule(job["id"])

    def _saved_source(self, job: dict) -> Path:
        root = self.path(job["id"]) / "source"
        if directory := job.get("source_directory"):
            selected = root if directory == "." else root.joinpath(*relative_parts(directory))
            if not selected.is_dir() or not selected.resolve().is_relative_to(root.resolve()):
                raise BuildError("The saved project directory is missing or no longer within the source snapshot.")
            return selected
        return project_root(root)

    async def _stage(self, job: dict) -> Path:
        workspace = self.path(job["id"])
        source = workspace / "source"
        if (workspace / "snapshot.complete").is_file():
            if job["kind"] == "url" and job.get("source"):
                self.update(job["id"], source="", archive_locations=[])
            return self._saved_source(job)
        if source.exists():
            await asyncio.to_thread(self._remove_tree, source)
        payload = workspace / "upload.bin"
        if job["kind"] == "folder":
            # Keep the selected folder as the project root, including when it
            # contains only a single subdirectory. Archives already wrap it.
            source.mkdir()
            await asyncio.to_thread(copy_folder, Path(job["source"]), source / "project")
        elif job["kind"] == "upload":
            await asyncio.to_thread(unpack_browser_folder, payload, source)
        elif job["kind"] == "archive":
            await asyncio.to_thread(extract_archive, payload, source)
        else:
            download = workspace / "download.bin"
            download.unlink(missing_ok=True)
            try:
                locations = [ArchiveLocation(*entry) for entry in job.get("archive_locations") or [(job["source"], "")]]
                project, member = await stage_project_url(locations, download, source)
            finally:
                download.unlink(missing_ok=True)
            title = job["title"]
            if title == DEFAULT_PROJECT_TITLE and project != source:
                title = _project_title(project.name)
            job = self.update(job["id"], source_directory=project.relative_to(source).as_posix(),
                              workspace_member=member, title=title)
        (workspace / "snapshot.complete").touch()
        payload.unlink(missing_ok=True)
        if job["kind"] == "url":
            # Drop signed query parameters once the source is saved.
            self.update(job["id"], source="", archive_locations=[])
        return self._saved_source(job)

    def _work(self, job_id: str) -> None:
        contended = False
        try:
            with self.queue, FileLock(self.path(job_id) / "build.lock", timeout=0):
                if self.read(job_id)["phase"] in ACTIVE_PHASES:
                    asyncio.run(self._build(job_id))
        except (KeyError, Timeout):
            contended = True
        finally:
            with self.lock:
                self.workers.pop(job_id, None)
                with suppress(KeyError):
                    if not contended and self.read(job_id)["phase"] == "queued":
                        self.schedule(job_id)

    async def _build(self, job_id: str) -> None:
        def status(phase: str, message: str):
            self.update(job_id, phase=phase, message=message)

        runner = None
        clean_on_failure = False
        workspace = self.path(job_id)
        try:
            job = self.update(job_id, phase="importing", message="Saving the project on this computer.")
            source = await self._stage(job)
            status("planning", "Reading the project instructions and build files.")
            job = self.read(job_id)
            requested_plan = job.get("requested_plan")
            if job.get("use_saved_plan"):
                plan = BuildPlan.parse(job["plan"], source)
            elif requested_plan is not None:
                plan = BuildPlan.parse(requested_plan, source)
                if plan.mode != "static" and plan.services is None:
                    plan.services = discover_services(source)
            elif job.get("pending_model_plan"):
                plan = BuildPlan.parse(job["pending_model_plan"], source)
            else:
                member = job.get("workspace_member", "")
                plan = detect_plan(source, workspace_member=member) if member else detect_plan(source)
                if plan is None:
                    if member:
                        raise BuildError("The selected app is no longer a runnable member of its saved workspace.")
                    status("planning", "Planning the app setup from its project files.")
                    plan = await self._ask(job_id, source, None)
                elif plan.stack == "node":
                    plan = await resolve_node_runtime(source, plan)
            if (plan.mode == "static" and not job.get("runtime_attempted")
                    and not (plan.install or plan.build or plan.setup or plan.package_manager or plan.edits)):
                status("verifying", "Preparing the saved website files.")
                relative = (source / plan.workdir / plan.directory).relative_to(workspace / "source").as_posix()
                published = static_directory(workspace, relative)
                if not verify_static_site(published, plan.health_path):
                    raise BuildError("The static directory needs a readable index.html and its configured health path.")
                try:
                    entry_html = await asyncio.to_thread(read_text, published / "index.html", MAX_DOCUMENT_BYTES)
                    await prepare_browser_assets(workspace, published, entry_html=entry_html)
                except (OSError, ValueError):
                    LOGGER.warning("App Builder could not prepare browser assets for %s", job_id)
                self._publish_ready(job, plan, AppEndpoint(None), {}, static_directory=relative)
                return
            status("preparing", "Checking the local container engine.")
            runner = await asyncio.to_thread(DockerRunner, job_id, start_engine=True)
            self.update(job_id, runtime_attempted=True)
            endpoint = None
            cache = job.get("prepared_build") or {}
            if job.get("use_saved_plan"):
                if plan.container and not cache:
                    raise BuildError("The published app's saved image digest is missing. Submit the project again to reinstall it.")
                if plan.frontend and plan.frontend.api_prefix:
                    runner.frontend_archive = cache.get("frontend", "")
                status("verifying", "Restarting the app and checking that it responds.")
                try:
                    endpoint = await asyncio.to_thread(runner.restart, plan, workspace)
                except RuntimeUnavailable:
                    raise
                except (BuildError, OSError):
                    LOGGER.info("App Builder could not restart the existing workload for %s", job_id)
                if endpoint is None and cache:
                    status("preparing", "Restoring the verified build from this computer.")
                    clean_on_failure = True
                    try:
                        endpoint = await asyncio.to_thread(runner.restore, plan, workspace, cache)
                    except RuntimeUnavailable:
                        raise
                    except (BuildError, OSError):
                        if plan.container:
                            raise
                        LOGGER.info("App Builder will rebuild %s after its prepared restore failed", job_id)
            refreshed_dependencies = set()
            retried_registry_connection = set()
            retried_native_toolchain = set()
            retried_node_runtime = set()
            retried_start = False
            retrying_start = False
            while endpoint is None:
                starting_app = retrying_start
                try:
                    if retrying_start:
                        retrying_start = False
                        endpoint = await asyncio.to_thread(runner.restart, plan, workspace)
                        if endpoint is not None:
                            break
                    starting_app = False
                    clean_on_failure = True
                    await asyncio.to_thread(runner.prepare, source, plan, workspace, status)
                    cache = await asyncio.to_thread(runner.cache_build, workspace) or {}
                    if plan.frontend and plan.frontend.target_directory:
                        cache.pop("frontend", None)
                    status("verifying", "Starting the app and checking that it responds.")
                    starting_app = True
                    endpoint = await asyncio.to_thread(runner.launch, plan, workspace)
                except BuildError as exc:
                    if plan.container:
                        raise
                    progress = self.read(job_id)
                    frontend_failed = isinstance(exc, FrontendBuildError)
                    failed_plan = plan.frontend.node_plan() if frontend_failed else plan
                    cause = exc.cause if frontend_failed else exc
                    diagnostic = cause.output if isinstance(cause, DockerCommandError) else str(cause)
                    if progress["phase"] in {"installing", "building"} and REGISTRY_CONNECTION_ERROR.search(diagnostic):
                        if frontend_failed in retried_registry_connection:
                            raise RuntimeUnavailable(
                                "The build container could not reach a package registry after retrying. "
                                "Check the Docker engine's registry access or configure the AutoYou server's HTTPS_PROXY, "
                                "then restart this build.\n"
                                + _safe_diagnostic(diagnostic)[-1700:]
                            ) from exc
                        retried_registry_connection.add(frontend_failed)
                        status("repairing", "Retrying the package registry connection.")
                        continue
                    if isinstance(cause, RuntimeUnavailable):
                        raise
                    if (frontend_failed not in retried_native_toolchain and not failed_plan.native_toolchain
                            and failed_plan.stack in NATIVE_IMAGE_PATTERNS
                            and progress["phase"] in {"installing", "building"} and NATIVE_TOOLCHAIN_ERROR.search(diagnostic)):
                        status("repairing", "Retrying with Linux compilers and development libraries.")
                        retried_native_toolchain.add(frontend_failed)
                        plan = (replace(plan, frontend=replace(plan.frontend, native_toolchain=True)) if frontend_failed
                                else replace(plan, native_toolchain=True))
                        continue
                    if job.get("use_saved_plan") or requested_plan is not None:
                        raise
                    if (frontend_failed not in retried_node_runtime and progress["phase"] == "installing" and not plan.edits
                            and (version := await retry_node_runtime(source, failed_plan, diagnostic))):
                        status("repairing", f"Retrying dependency installation with Node {version}.")
                        retried_node_runtime.add(frontend_failed)
                        plan = (replace(plan, frontend=replace(plan.frontend, runtime_version=version)) if frontend_failed
                                else replace(plan, runtime_version=version))
                        continue
                    error = _safe_diagnostic(exc)
                    run = _retry_start_command(plan, error) if starting_app and not retried_start else None
                    if run:
                        status("repairing", "Retrying with the startup options reported by the project.")
                        retried_start = True
                        retrying_start = True
                        plan = replace(plan, run=run)
                        continue
                    dependency_error = _safe_diagnostic(diagnostic)
                    install = _refresh_install(failed_plan, dependency_error) if frontend_failed not in refreshed_dependencies else None
                    if install:
                        status("repairing", "The lockfile is stale. Refreshing dependencies inside the build container.")
                        refreshed_dependencies.add(frontend_failed)
                        plan = (replace(plan, frontend=replace(plan.frontend, install=install)) if frontend_failed
                                else replace(plan, install=install))
                        continue
                    if (failed_plan.stack == "go" and frontend_failed not in refreshed_dependencies and "-mod=vendor" not in plan.build
                            and "-mod=mod" not in plan.build and "missing go.sum entry" in error.lower()):
                        status("repairing", "Completing Go module checksums inside the build container.")
                        refreshed_dependencies.add(frontend_failed)
                        go_options = [arg for arg in plan.build[2:] if arg != "-mod=readonly"]
                        plan = replace(plan, build=["go", "build", "-mod=mod", *go_options])
                        continue
                    if progress["model_calls"] >= MAX_MODEL_CALLS:
                        raise
                    status("repairing", "Checking setup errors and asking Ollama for a revised plan.")
                    research = await research_failure(failed_plan, error) if not progress.get("researched") else ""
                    self.update(job_id, researched=True)
                    try:
                        revised = await self._ask(job_id, source, plan, error, research)
                    except BuildError as repair_error:
                        raise BuildError(f"{_safe_diagnostic(repair_error)[:300]}\n{error[-1800:]}") from repair_error
                    plan = revised
            if endpoint.view == "web" and endpoint.port:
                status("verifying", "Preparing the website and its browser assets.")
                try:
                    await prepare_browser_assets(workspace, source, f"https://{endpoint.host}:{endpoint.port}{endpoint.path}",
                                                 endpoint.fingerprint)
                except (OSError, ValueError):
                    LOGGER.warning("App Builder could not prepare browser assets for %s", job_id)
            self._publish_ready(job, plan, endpoint, cache)
        except Exception as exc:
            if runner is not None and clean_on_failure:
                try:
                    await asyncio.to_thread(runner.clean)
                except BuildError:
                    LOGGER.warning("App Builder could not clean the failed runtime for %s", job_id)
            if not isinstance(exc, BuildError):
                LOGGER.warning("App Builder job %s failed with %s", job_id, type(exc).__name__)
            message = _safe_diagnostic(exc) if isinstance(exc, BuildError) else "The project could not be built. Check the server log for the error type."
            self.update(job_id, phase="failed", message=message, port=None)
        finally:
            with suppress(KeyError, SecureStorageError):
                saved = self.read(job_id).get("prepared_build") or {}
                for field, pattern, mask in (("archive", PREPARED_NAME, "prepared-*.tar.gz"),
                                             ("frontend", FRONTEND_NAME, "frontend-*.tar")):
                    for path in workspace.glob(mask):
                        if path.name != saved.get(field) and pattern.fullmatch(path.name):
                            with suppress(OSError):
                                path.unlink(missing_ok=True)

    def _publish_ready(self, job: dict, plan: BuildPlan, endpoint: AppEndpoint, cache: dict,
                       *, static_directory: str | None = None) -> None:
        job_id = job["id"]
        agent = scaffold_imported_app(job_id, job["title"], self.path(job_id) / "agent")
        self.update(job_id, phase="ready", message="Verified and available in Website Apps.",
                    port=endpoint.port, relay_host=endpoint.host, fingerprint=endpoint.fingerprint,
                    app_entry=endpoint.path, app_view=endpoint.view, app_openapi_path=endpoint.openapi_path,
                    runtime_health_path=endpoint.health_path,
                    plan=plan.to_dict(), agent=agent, prepared_build=cache, use_saved_plan=False, requested_plan=None,
                    pending_model_plan=None,
                    static_directory=static_directory)

    async def _ask(self, job_id: str, source: Path, prior: BuildPlan | None, error: str = "", research: str = "") -> BuildPlan:
        job = self.read(job_id)
        options = {}
        for used in range(job["model_calls"], MAX_MODEL_CALLS):
            self.update(job_id, model_calls=used + 1)
            try:
                plan = await suggested_plan(source, prior, error, research, **options)
                selected = plan.to_dict()
                if prior is not None and selected == prior.to_dict():
                    raise InvalidModelPlan("Ollama returned the same build plan. Address the reported error.")
                self.update(job_id, pending_model_plan=selected)
                return plan
            except InvalidModelPlan as exc:
                if used + 1 == MAX_MODEL_CALLS:
                    raise
                if isinstance(exc, NoSourceRepair):
                    options["prefer_source_edits"] = False
                self.update(job_id, phase="repairing", message="Correcting the build plan.")
                error = f"{error}\n{exc}".strip()
        raise BuildError("The build used its two Ollama requests. " + error)

    def restart(self, job_id: str, *, plan: dict | None = None) -> dict:
        requested_plan = BuildPlan.parse(plan).to_dict() if plan is not None else None
        with self.lock:
            job = self.read(job_id)
            if job_id in self.removing or job_id in self.active_cli:
                raise BuildError("Wait for the current app operation to finish.")
            phase = job["phase"]
            if phase in ACTIVE_PHASES and (requested_plan is None or requested_plan == job.get("requested_plan")):
                return self.public(job)
            if requested_plan is not None and phase != "failed":
                raise BuildError("Apply a revised plan to a failed build.")
            if phase == "uploading":
                raise BuildError("Finish uploading this project before restarting it.")
            if sum(entry["phase"] in ACTIVE_PHASES for entry in load_records(self.root)) >= MAX_PENDING:
                raise BuildError("The build queue is full. Try again after a build finishes.")
            job = self.update(job_id, phase="queued", message="Queued for restart.", model_calls=0, researched=False,
                              port=None, use_saved_plan=bool(job.get("plan")) and requested_plan is None,
                              requested_plan=requested_plan or job.get("requested_plan"), pending_model_plan=None)
        self.schedule(job_id)
        return self.public(job)

    def _running(self, job: dict) -> bool:
        if directory := job.get("static_directory"):
            return verify_static_site(static_directory(self.path(job["id"]), directory), job["plan"]["health_path"])
        runner = DockerRunner(job["id"])
        certificate = self.path(job["id"]) / "relay.pem"
        host = _preview_host(job)
        health = job.get("runtime_health_path") or job["plan"]["health_path"]
        if health == "/":
            health = job.get("app_entry", "/")
        service_kinds = tuple(service["kind"] for service in job["plan"].get("services") or ())
        return runner.running(job["port"], service_kinds=service_kinds) and (job["port"] is None or (
            host is not None and certificate.is_file() and verify_http(job["port"], health, certificate, host)
        ))

    async def verify(self, job_id: str) -> bool:
        job = self.read(job_id)
        if job["phase"] != "ready":
            return False
        try:
            return await asyncio.to_thread(self._running, job)
        except (BuildError, OSError, RuntimeError):
            return False

    async def remove(self, job_id: str) -> None:
        with self.lock:
            job = self.read(job_id)
            if job["phase"] in ACTIVE_PHASES or job_id in self.active_cli or job_id in self.removing:
                raise BuildError("Wait for the current build or command to finish.")
            self.removing.add(job_id)
        try:
            if job["phase"] != "uploading" and job.get("runtime_attempted"):
                runner = await asyncio.to_thread(DockerRunner, job_id)
                await asyncio.to_thread(runner.clean, remove_data=True)
            await asyncio.to_thread(self._remove_tree, self.path(job_id))
        finally:
            with self.lock:
                self.removing.discard(job_id)

    async def invoke(self, job_id: str, args: list[str]) -> str:
        job = self.read(job_id)
        if job["phase"] != "ready" or job["plan"]["mode"] != "cli":
            raise BuildError("This project has no available command interface.")
        if job_id in self.active_cli or job_id in self.removing:
            raise BuildError("A command is already running for this app.")
        self.active_cli.add(job_id)
        try:
            runner = await asyncio.to_thread(DockerRunner, job_id)
            plan = BuildPlan.parse(job["plan"], self._saved_source(job))
            return await asyncio.to_thread(runner.invoke, plan, args)
        finally:
            self.active_cli.discard(job_id)

    def grant(self, job: dict) -> str:
        host = _preview_host(job)
        if host is None:
            raise KeyError(job["id"])
        now = time.monotonic()
        self.previews = {key: value for key, value in self.previews.items() if value.expires_at > now}
        if len(self.previews) >= 128:
            self.previews.pop(next(iter(self.previews)))
        token = secrets.token_urlsafe(24)
        plan = job.get("plan") or {}
        frontend = plan.get("frontend") or {}
        self.previews[token] = PreviewGrant(job["id"], now + 3600, job["updated"], host,
                                            root_document_base=bool(frontend.get("target_directory")),
                                            framework=plan.get("framework", ""))
        return token

    def preview_target(self, job_id: str, token: str) -> tuple[int, bytes, str] | Path:
        job = self.read(job_id)
        record = self.previews.get(token)
        directory = job.get("static_directory")
        if (not record or record.job_id != job_id or record.expires_at <= time.monotonic() or record.revision != job["updated"]
                or job["phase"] != "ready" or job_id in self.removing
                or not (directory or (job.get("port") and job.get("fingerprint")))):
            if record and record.job_id == job_id:
                self.previews.pop(token, None)
            raise KeyError(job_id)
        if directory:
            try:
                return static_directory(self.path(job_id), directory)
            except BuildError as exc:
                raise KeyError(job_id) from exc
        return job["port"], bytes.fromhex(job["fingerprint"]), record.host

    def preview_cookies(self, token: str) -> AppCookieJar:
        # Instantiate on the website event loop after preview_target authorizes access.
        record = self.previews[token]
        if record.cookies is None:
            record.cookies = AppCookieJar(record.host)
        return record.cookies

    def preview_session(self, token: str) -> PreviewGrant:
        return self.previews[token]
