# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Local AI that sets itself up: one consent, then Ollama, running, with a model.

``status`` says what local AI needs on this computer:

- ``ready``: a chat model is installed (it may not be the configured one;
  ``shared.ollama_model_resolver`` picks an installed one, and nobody is asked).
- ``needs_model``: Ollama answers but has no chat model.
- ``needs_ollama``: Ollama is not installed.
- ``stopped``: Ollama is installed but does not answer; starting it needs no
  download, so it needs no consent either.
- ``unreachable``: a remote Ollama does not answer; there is nothing to set up here.

``prompt`` is true while a download is needed and the person has neither
agreed nor said "not now"; pages show the offer once. ``start`` runs every
needed step in a background thread and reports progress through ``status``:
download and install Ollama, start it, download the model, then hand over to
``on_ready`` (the server restarts its AI worker there). A failed step leaves
the job ``failed`` with a plain message; starting again skips what is done,
and Ollama resumes a model download where it stopped.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import json
import logging
import os
import shutil
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import httpx

from shared import ollama_installer
from shared.ollama_model_resolver import (
    OllamaModelResolution,
    forget_installed_models,
    resolve_ollama_model,
)

logger = logging.getLogger(__name__)

STATE_READY = "ready"
STATE_NEEDS_MODEL = "needs_model"
STATE_NEEDS_OLLAMA = "needs_ollama"
STATE_STOPPED = "stopped"
STATE_UNREACHABLE = "unreachable"
STATE_SETTING_UP = "setting_up"
STATE_NOT_USED = "not_used"

# Download sizes shown before consent, for the starter models AutoYou chooses.
_KNOWN_MODEL_BYTES = {
    "qwen3.5:4b": 3_400_000_000,
    "qwen3.5:9b": 6_600_000_000,
}
_STEP_TITLES = {
    "install": "Install Ollama",
    "start": "Start Ollama",
    "model": "Download the AI model",
    "finish": "Get the assistant ready",
}


@dataclass(frozen=True)
class SetupSettings:
    """What the server's configuration says, read fresh for every call."""

    api_base: str
    configured_model: str
    starter_model: str
    uses_ollama: bool = True
    local: bool = True
    dismissed: bool = False


def format_bytes(size: int) -> str:
    value = float(max(0, int(size or 0)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1000 or unit == "TB":
            return f"{value:.0f} {unit}" if unit in {"B", "KB"} else f"{value:.1f} {unit}"
        value /= 1000
    return f"{value:.1f} TB"


class SetupFailed(RuntimeError):
    pass


def pull_model(
    api_base: str,
    model: str,
    *,
    progress: Callable[[int, int, str], None],
    cancelled: Callable[[], bool],
    client: Optional[httpx.Client] = None,
) -> None:
    """Download ``model`` through Ollama's ``/api/pull``, reporting bytes over all layers."""
    owns_client = client is None
    http = client or httpx.Client(timeout=httpx.Timeout(30.0, read=None))
    layers: Dict[str, List[int]] = {}
    try:
        with http.stream("POST", f"{api_base.rstrip('/')}/api/pull", json={"model": model, "stream": True}) as response:
            if response.status_code >= 400:
                body = response.read().decode("utf-8", errors="replace")
                raise SetupFailed(_pull_error_message(model, body or f"HTTP {response.status_code}"))
            for line in response.iter_lines():
                if cancelled():
                    raise ollama_installer.InstallCancelled("Setup was cancelled.")
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("error"):
                    raise SetupFailed(_pull_error_message(model, str(event["error"])))
                digest = str(event.get("digest") or "")
                if digest and event.get("total"):
                    layers[digest] = [int(event.get("completed") or 0), int(event.get("total") or 0)]
                done = sum(item[0] for item in layers.values())
                total = sum(item[1] for item in layers.values())
                progress(done, total, str(event.get("status") or ""))
                if str(event.get("status") or "").lower() == "success":
                    return
    except httpx.HTTPError as exc:
        raise SetupFailed("The download stopped because Ollama stopped answering. Try again; it resumes.") from exc
    finally:
        if owns_client:
            http.close()


def _pull_error_message(model: str, detail: str) -> str:
    lowered = detail.lower()
    if "not found" in lowered or "does not exist" in lowered or "manifest" in lowered:
        return f"Ollama has no model called {model}."
    if "space" in lowered or "disk" in lowered:
        return f"There is not enough free disk space for {model}."
    return f"{model} could not be downloaded: {detail.strip()[:200]}"


class LocalAISetup:
    """The one-consent setup flow, shared by the admin page and the desktop apps."""

    def __init__(
        self,
        *,
        resolve: Callable[..., OllamaModelResolution] = resolve_ollama_model,
        plan: Callable[[], ollama_installer.InstallPlan] = ollama_installer.install_plan,
        find_ollama: Callable[[], Optional[str]] = lambda: ollama_installer.find_ollama_executable(),
        download: Callable[..., int] = ollama_installer.download_file,
        install: Callable[..., Path] = ollama_installer.install_downloaded,
        launch: Callable[[str], None] = ollama_installer.launch_ollama,
        pull: Callable[..., None] = pull_model,
        sleep: Callable[[float], None] = time.sleep,
        start_timeout: float = 60.0,
        work_dir: Optional[Path] = None,
    ) -> None:
        self._resolve = resolve
        self._plan = plan
        self._find_ollama = find_ollama
        self._download = download
        self._install = install
        self._launch = launch
        self._pull = pull
        self._sleep = sleep
        self._start_timeout = start_timeout
        self._work_dir = work_dir
        self._lock = threading.Lock()
        self._job: Optional[Dict[str, Any]] = None
        self._thread: Optional[threading.Thread] = None
        self._cancel = threading.Event()

    # ── status ───────────────────────────────────────────────────────────────

    def job(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            return None if self._job is None else _public_job(self._job)

    def running(self) -> bool:
        with self._lock:
            return bool(self._job and self._job["status"] == "running")

    def status(self, settings: SetupSettings, *, max_age: float = 2.0) -> Dict[str, Any]:
        job = self.job()
        payload: Dict[str, Any] = {
            "uses_ollama": settings.uses_ollama,
            "api_base": settings.api_base,
            "local": settings.local,
            "job": job,
            "prompt": False,
            "needs_consent": False,
        }
        if not settings.uses_ollama:
            payload.update(state=STATE_NOT_USED, model={"configured": settings.configured_model, "effective": ""})
            return payload
        resolution = self._resolve(configured=settings.configured_model, api_base=settings.api_base, max_age=max_age)
        installed = resolution.reachable or (settings.local and bool(self._find_ollama()))
        if job and job["status"] == "running":
            state = STATE_SETTING_UP
        elif resolution.effective:
            state = STATE_READY
        elif resolution.reachable:
            state = STATE_NEEDS_MODEL
        elif not settings.local:
            state = STATE_UNREACHABLE
        elif installed:
            state = STATE_STOPPED
        else:
            state = STATE_NEEDS_OLLAMA
        needs_consent = state in {STATE_NEEDS_MODEL, STATE_NEEDS_OLLAMA}
        download_model = self._download_model_name(settings)
        model_bytes = _KNOWN_MODEL_BYTES.get(download_model.casefold(), 0)
        plan = self._plan() if state == STATE_NEEDS_OLLAMA else None
        payload.update(
            state=state,
            ollama={"installed": bool(installed), "reachable": resolution.reachable, "plan": plan.to_dict() if plan else None},
            model={
                "configured": resolution.configured,
                "effective": resolution.effective,
                "substituted": resolution.substituted,
                "installed": list(resolution.installed),
            },
            download={
                "model": download_model,
                "model_bytes": model_bytes,
                "model_size": format_bytes(model_bytes) if model_bytes else "",
                "includes_ollama": state == STATE_NEEDS_OLLAMA,
                "manual_ollama": bool(plan and plan.manual),
            },
            needs_consent=needs_consent,
            prompt=needs_consent and not settings.dismissed and not (job and job["status"] in {"running", "failed"}),
        )
        return payload

    @staticmethod
    def _download_model_name(settings: SetupSettings) -> str:
        return str(settings.configured_model or settings.starter_model or "").strip()

    # ── setup job ────────────────────────────────────────────────────────────

    def start(self, settings: SetupSettings, *, on_ready: Optional[Callable[[OllamaModelResolution], None]] = None) -> Dict[str, Any]:
        """Run the setup in the background; a running setup is returned as is."""
        if not settings.uses_ollama:
            raise ValueError("Local AI is not the selected AI provider")
        with self._lock:
            if self._job and self._job["status"] == "running":
                return _public_job(self._job)
            self._cancel.clear()
            self._job = {
                "id": uuid.uuid4().hex,
                "status": "running",
                "step": "",
                "steps": [],
                "message": "Checking this computer…",
                "progress": 0.0,
                "completed_bytes": 0,
                "total_bytes": 0,
                "model": "",
                "error": "",
                "started_at": time.time(),
                "finished_at": None,
            }
            job_copy = _public_job(self._job)
        self._thread = threading.Thread(
            target=self._run,
            args=(settings, on_ready),
            name="autoyou-local-ai-setup",
            daemon=True,
        )
        self._thread.start()
        return job_copy

    def cancel(self) -> Optional[Dict[str, Any]]:
        self._cancel.set()
        return self.job()

    def wait(self, timeout: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """For tests and scripts: wait for the running setup to finish."""
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
        return self.job()

    def _update(self, **changes: Any) -> None:
        with self._lock:
            if self._job is not None:
                self._job.update(changes)

    def _set_steps(self, steps: List[str]) -> None:
        self._update(steps=[{"id": step, "title": _STEP_TITLES[step], "state": "pending"} for step in steps])

    def _enter(self, step: str, message: str, span: tuple) -> None:
        with self._lock:
            if self._job is None:
                return
            for item in self._job["steps"]:
                if item["id"] == step:
                    item["state"] = "active"
                elif item["state"] == "active":
                    item["state"] = "done"
            self._job.update(step=step, message=message, progress=span[0], completed_bytes=0, total_bytes=0, span=span)

    def _advance(self, fraction: float, *, message: Optional[str] = None, done: int = 0, total: int = 0) -> None:
        with self._lock:
            if self._job is None:
                return
            low, high = self._job.get("span", (0.0, 1.0))
            self._job["progress"] = max(self._job["progress"], low + (high - low) * max(0.0, min(1.0, fraction)))
            self._job["completed_bytes"] = done
            self._job["total_bytes"] = total
            if message:
                self._job["message"] = message

    def _run(self, settings: SetupSettings, on_ready: Optional[Callable[[OllamaModelResolution], None]]) -> None:
        try:
            resolution = self._resolve(configured=settings.configured_model, api_base=settings.api_base, max_age=0.0)
            needs_install = not resolution.reachable and settings.local and not self._find_ollama()
            needs_start = not resolution.reachable
            needs_model = not resolution.effective
            if needs_start and not settings.local:
                raise SetupFailed(f"Ollama at {settings.api_base} does not answer. Start it on that computer, then try again.")
            steps = [name for name, wanted in (
                ("install", needs_install), ("start", needs_start), ("model", needs_model), ("finish", True),
            ) if wanted]
            self._set_steps(steps)
            spans = _spans(steps)
            if needs_install:
                self._install_ollama(spans["install"])
            if needs_start:
                self._start_ollama(settings, spans["start"])
                resolution = self._resolve(configured=settings.configured_model, api_base=settings.api_base, max_age=0.0)
                needs_model = not resolution.effective
            if needs_model:
                self._download_model(settings, spans["model"])
            self._enter("finish", "Getting the assistant ready…", spans["finish"])
            forget_installed_models(settings.api_base)
            resolution = self._resolve(configured=settings.configured_model, api_base=settings.api_base, max_age=0.0)
            if not resolution.effective:
                raise SetupFailed("Ollama is running but reports no model yet. Try again.")
            if on_ready is not None:
                try:
                    on_ready(resolution)
                except Exception as exc:  # the model is there; the assistant restarts on its own later
                    logger.warning("Local AI is installed, but the assistant did not restart: %s", exc)
            self._finish("completed", message=f"Local AI is ready with {resolution.effective}.", model=resolution.effective)
            logger.info("Local AI setup finished: %s", resolution.effective)
        except ollama_installer.InstallCancelled:
            self._finish("cancelled", message="Setup was cancelled. Start it again at any time; downloads resume.")
        except (SetupFailed, ollama_installer.InstallError) as exc:
            logger.warning("Local AI setup stopped: %s", exc)
            self._finish("failed", message="Setup stopped.", error=str(exc))
        except Exception as exc:  # pragma: no cover - unexpected; still reported plainly
            logger.exception("Local AI setup failed")
            self._finish("failed", message="Setup stopped.", error=f"Something went wrong: {exc}")

    def _finish(self, status: str, **changes: Any) -> None:
        with self._lock:
            if self._job is None:
                return
            for item in self._job["steps"]:
                if item["state"] == "active":
                    item["state"] = "done" if status == "completed" else "failed"
                elif status == "completed" and item["state"] == "pending":
                    item["state"] = "done"
            if status == "completed":
                self._job["progress"] = 1.0
            self._job.update(status=status, finished_at=time.time(), **changes)

    def _install_ollama(self, span: tuple) -> None:
        plan = self._plan()
        if plan.manual:
            raise SetupFailed(
                f"This app cannot install Ollama itself. Install it from {ollama_installer.OLLAMA_DOWNLOAD_PAGE}, "
                "then start setup again."
            )
        low, high = span
        download_span = (low, low + (high - low) * 0.85)
        self._enter("install", "Downloading Ollama…", download_span)
        work_root = self._work_dir
        if work_root is None and os.environ.get("AUTOYOU_TEST_ROOT"):
            work_root = Path(os.environ["AUTOYOU_TEST_ROOT"]) / "ollama-downloads"
        if work_root is not None:
            work_root.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix="autoyou-ollama-", dir=str(work_root) if work_root else None))
        try:
            archive = work / plan.filename
            self._download(
                plan.url,
                archive,
                progress=lambda done, total: self._advance(done / total if total else 0.0, done=done, total=total),
                cancelled=self._cancel.is_set,
            )
            self._enter("install", "Installing Ollama…", (download_span[1], high))
            self._install(plan, archive)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _start_ollama(self, settings: SetupSettings, span: tuple) -> None:
        self._enter("start", "Starting Ollama…", span)
        executable = self._find_ollama()
        if not executable:
            raise SetupFailed(f"Ollama is not installed. Install it from {ollama_installer.OLLAMA_DOWNLOAD_PAGE}, then try again.")
        try:
            self._launch(executable)
        except OSError as exc:
            raise SetupFailed(f"Ollama could not be started: {exc}") from exc
        deadline = self._start_timeout
        waited = 0.0
        while waited <= deadline:
            if self._cancel.is_set():
                raise ollama_installer.InstallCancelled("Setup was cancelled.")
            if self._resolve(configured=settings.configured_model, api_base=settings.api_base, max_age=0.0).reachable:
                self._advance(1.0)
                return
            self._sleep(1.0)
            waited += 1.0
            self._advance(waited / deadline)
        raise SetupFailed("Ollama was started but does not answer yet. Try again in a moment.")

    def _download_model(self, settings: SetupSettings, span: tuple) -> None:
        candidates = [name for name in dict.fromkeys(
            [settings.configured_model.strip(), settings.starter_model.strip()]
        ) if name]
        last_error: Optional[Exception] = None
        for model in candidates:
            self._enter("model", f"Downloading {model}…", span)
            self._update(model=model)
            try:
                self._pull(
                    settings.api_base,
                    model,
                    progress=lambda done, total, status, name=model: self._advance(
                        done / total if total else 0.0,
                        message=_pull_message(name, status, done, total),
                        done=done,
                        total=total,
                    ),
                    cancelled=self._cancel.is_set,
                )
                return
            except SetupFailed as exc:
                last_error = exc
                # A configured name Ollama does not know: the starter model still gets the assistant going.
                if "has no model called" not in str(exc):
                    raise
        raise last_error or SetupFailed("No model could be downloaded.")


def _pull_message(model: str, status: str, done: int, total: int) -> str:
    lowered = status.lower()
    if total:
        return f"Downloading {model}…"  # the pages show the bytes beside the bar
    if lowered.startswith("verifying"):
        return f"Checking {model}…"
    if lowered.startswith("writing") or lowered.startswith("success"):
        return f"Finishing {model}…"
    return f"Downloading {model}…"


def _spans(steps: List[str]) -> Dict[str, tuple]:
    weights = {"install": 0.3, "start": 0.05, "model": 0.6, "finish": 0.05}
    total = sum(weights[step] for step in steps) or 1.0
    spans: Dict[str, tuple] = {}
    cursor = 0.0
    for step in steps:
        width = weights[step] / total
        spans[step] = (cursor, cursor + width)
        cursor += width
    return spans


def _public_job(job: Dict[str, Any]) -> Dict[str, Any]:
    public = {key: value for key, value in job.items() if key != "span"}
    public["steps"] = [dict(item) for item in job.get("steps", [])]
    public["progress_percent"] = round(max(0.0, min(1.0, float(job.get("progress") or 0.0))) * 100.0, 1)
    public["completed_bytes_human"] = format_bytes(job.get("completed_bytes") or 0)
    public["total_bytes_human"] = format_bytes(job.get("total_bytes") or 0)
    return public


__all__ = [
    "LocalAISetup",
    "STATE_NEEDS_MODEL",
    "STATE_NEEDS_OLLAMA",
    "STATE_NOT_USED",
    "STATE_READY",
    "STATE_SETTING_UP",
    "STATE_STOPPED",
    "STATE_UNREACHABLE",
    "SetupFailed",
    "SetupSettings",
    "format_bytes",
    "pull_model",
]
