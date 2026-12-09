# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Find, download and install Ollama for this user, without administrator rights.

Only ``shared.local_ai_setup`` calls the download and install steps, and only
after the person agreed to them.

- macOS: Ollama's signed app goes to ``~/Applications``; its own ``ollama``
  binary inside the bundle is the one AutoYou runs (``ollama serve``). The
  bundle's code signature must verify and carry a Developer ID team.
- Windows: Ollama's signed per-user installer runs silently and installs to
  ``%LOCALAPPDATA%\\Programs\\Ollama``. Its Authenticode signature must be valid.
- Linux: Ollama's release archive is unpacked into AutoYou's data folder,
  after its SHA-256 is checked against the release's checksum list.

A sandboxed app cannot install software, so there the plan is ``manual``: the
page links to Ollama's download and the setup continues once Ollama answers.
Under pytest (``AUTOYOU_TEST_ROOT``) every install location is inside the test
root.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import hashlib
import logging
import os
import platform as _platform
import shutil
import subprocess
import sys
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Optional

import httpx

logger = logging.getLogger(__name__)

OLLAMA_DOWNLOAD_PAGE = "https://ollama.com/download"
DOWNLOAD_URL_ENV = "AUTOYOU_OLLAMA_DOWNLOAD_URL"
_DOWNLOADS = {
    "darwin": "https://ollama.com/download/Ollama-darwin.zip",
    "windows": "https://ollama.com/download/OllamaSetup.exe",
    "linux-amd64": "https://ollama.com/download/ollama-linux-amd64.tgz",
    "linux-arm64": "https://ollama.com/download/ollama-linux-arm64.tgz",
}
_LINUX_CHECKSUMS = "https://github.com/ollama/ollama/releases/latest/download/sha256sum.txt"
_CHUNK = 1024 * 256

ProgressFn = Callable[[int, int], None]
CancelledFn = Callable[[], bool]
Runner = Callable[..., "subprocess.CompletedProcess[str]"]


class InstallError(RuntimeError):
    """A failed step, worded for the person who started the setup."""


class InstallCancelled(InstallError):
    pass


@dataclass(frozen=True)
class InstallPlan:
    platform: str
    url: str
    filename: str
    install_root: Path
    executable: Path
    manual: bool = False

    def to_dict(self) -> dict:
        return {
            "platform": self.platform,
            "manual": self.manual,
            "download_page": OLLAMA_DOWNLOAD_PAGE,
        }


def _platform_name() -> str:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "darwin"
    return "linux"


def _test_root() -> Optional[Path]:
    raw = str(os.environ.get("AUTOYOU_TEST_ROOT") or "").strip()
    return Path(raw) / "ollama-install" if raw else None


def _sandboxed(environ: Mapping[str, str]) -> bool:
    return bool(environ.get("APP_SANDBOX_CONTAINER_ID"))


def install_plan(
    *,
    platform: Optional[str] = None,
    machine: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> InstallPlan:
    """Where Ollama comes from and where it goes on this computer."""
    env = os.environ if environ is None else environ
    name = platform or _platform_name()
    arch = str(machine or _platform.machine() or "").lower()
    test_root = _test_root()
    home_dir = Path(home) if home is not None else Path.home()
    override = str(env.get(DOWNLOAD_URL_ENV) or "").strip()

    if name == "darwin":
        root = test_root / "Applications" if test_root else home_dir / "Applications"
        url = override or _DOWNLOADS["darwin"]
        executable = root / "Ollama.app" / "Contents" / "Resources" / "ollama"
        return InstallPlan("darwin", url, "Ollama-darwin.zip", root, executable, manual=_sandboxed(env))
    if name == "windows":
        local = str(env.get("LOCALAPPDATA") or (home_dir / "AppData" / "Local"))
        root = test_root / "Programs" / "Ollama" if test_root else Path(local) / "Programs" / "Ollama"
        url = override or _DOWNLOADS["windows"]
        return InstallPlan("windows", url, "OllamaSetup.exe", root, root / "ollama.exe")
    key = "linux-arm64" if arch in {"aarch64", "arm64"} else "linux-amd64"
    if test_root:
        root = test_root / "runtime" / "ollama"
    else:
        from shared.platform_runtime import get_user_data_dir

        root = get_user_data_dir() / "runtime" / "ollama"
    url = override or _DOWNLOADS[key]
    supported = arch in {"x86_64", "amd64", "aarch64", "arm64", ""}
    return InstallPlan("linux", url, url.rsplit("/", 1)[-1], root, root / "bin" / "ollama", manual=not supported)


def find_ollama_executable(*, anchor: Optional[str] = None, plan: Optional[InstallPlan] = None) -> Optional[str]:
    """The ``ollama`` binary AutoYou can start, wherever it was installed."""
    found = shutil.which("ollama")
    if found:
        return found
    try:
        from shared.platform_runtime import find_bundled_ollama_executable

        bundled = find_bundled_ollama_executable(anchor or __file__)
        if bundled is not None:
            return str(bundled)
    except Exception:
        pass
    target = plan or install_plan()
    return str(target.executable) if target.executable.is_file() else None


def download_file(
    url: str,
    destination: Path,
    *,
    progress: Optional[ProgressFn] = None,
    cancelled: Optional[CancelledFn] = None,
    client: Optional[httpx.Client] = None,
) -> int:
    """Stream ``url`` to ``destination``; a partial file never takes its name."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(destination.name + ".part")
    owns_client = client is None
    http = client or httpx.Client(follow_redirects=True, timeout=httpx.Timeout(60.0, read=120.0))
    written = 0
    try:
        with http.stream("GET", url) as response:
            if response.status_code >= 400:
                raise InstallError(f"Ollama's download answered HTTP {response.status_code}. Try again in a moment.")
            total = int(response.headers.get("content-length") or 0)
            with partial.open("wb") as handle:
                for chunk in response.iter_bytes(_CHUNK):
                    if cancelled is not None and cancelled():
                        raise InstallCancelled("Setup was cancelled.")
                    handle.write(chunk)
                    written += len(chunk)
                    if progress is not None:
                        progress(written, total)
        if written <= 0:
            raise InstallError("Ollama's download was empty. Try again in a moment.")
        os.replace(partial, destination)
        return written
    except InstallError:
        raise
    except httpx.HTTPError as exc:
        raise InstallError("Ollama could not be downloaded. Check the internet connection and try again.") from exc
    finally:
        if owns_client:
            http.close()
        if partial.exists():
            partial.unlink(missing_ok=True)


def _run(runner: Runner, args: list, *, timeout: float) -> "subprocess.CompletedProcess[str]":
    return runner(args, capture_output=True, text=True, timeout=timeout, check=False)


def _verify_macos_app(app: Path, runner: Runner) -> None:
    check = _run(runner, ["codesign", "--verify", "--deep", "--strict", str(app)], timeout=120)
    if check.returncode != 0:
        raise InstallError("The downloaded Ollama app is not correctly signed, so it was not installed.")
    detail = _run(runner, ["codesign", "-dv", "--verbose=2", str(app)], timeout=60)
    text = f"{detail.stdout}\n{detail.stderr}"
    team = next((line.split("=", 1)[1].strip() for line in text.splitlines() if line.startswith("TeamIdentifier=")), "")
    if not team or team.lower() == "not set":
        raise InstallError("The downloaded Ollama app has no developer signature, so it was not installed.")


def _install_macos(plan: InstallPlan, archive: Path, runner: Runner) -> Path:
    staging = plan.install_root / ".autoyou-ollama-staging"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)
    try:
        unpack = _run(runner, ["ditto", "-x", "-k", str(archive), str(staging)], timeout=600)
        app = staging / "Ollama.app"
        if unpack.returncode != 0 or not app.is_dir():
            raise InstallError("The Ollama download could not be unpacked. Try again.")
        _verify_macos_app(app, runner)
        target = plan.install_root / "Ollama.app"
        if target.exists():
            shutil.rmtree(target)
        os.replace(app, target)
    except PermissionError as exc:
        raise InstallError(f"AutoYou may not write to {plan.install_root}. Install Ollama from {OLLAMA_DOWNLOAD_PAGE}.") from exc
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return plan.executable


def _install_windows(plan: InstallPlan, archive: Path, runner: Runner) -> Path:
    script = (
        "$s = Get-AuthenticodeSignature -LiteralPath $args[0]; "
        "if ($s.Status -ne 'Valid') { exit 3 }"
    )
    check = _run(runner, ["powershell", "-NoProfile", "-NonInteractive", "-Command", script, str(archive)], timeout=120)
    if check.returncode != 0:
        raise InstallError("The Ollama installer is not correctly signed, so it was not run.")
    install = _run(
        runner,
        # Ollama's per-user installer goes to %LOCALAPPDATA%\Programs\Ollama.
        [str(archive), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-"],
        timeout=1800,
    )
    if install.returncode != 0:
        raise InstallError(f"The Ollama installer stopped (code {install.returncode}). Try again.")
    return plan.executable


def _expected_sha256(filename: str, client: Optional[httpx.Client]) -> str:
    http = client or httpx.Client(follow_redirects=True, timeout=30.0)
    try:
        response = http.get(_LINUX_CHECKSUMS)
        response.raise_for_status()
        for line in response.text.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1].lstrip("*./") == filename:
                return parts[0].lower()
    except httpx.HTTPError as exc:
        raise InstallError("Ollama's checksum list could not be read, so the download was not installed.") from exc
    finally:
        if client is None:
            http.close()
    raise InstallError("Ollama's checksum list does not include this download, so it was not installed.")


def _install_linux(plan: InstallPlan, archive: Path, client: Optional[httpx.Client]) -> Path:
    digest = hashlib.sha256()
    with archive.open("rb") as handle:
        for block in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(block)
    if digest.hexdigest() != _expected_sha256(plan.filename, client):
        raise InstallError("The Ollama download did not match its published checksum, so it was not installed.")
    plan.install_root.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(archive, "r:*") as bundle:
            # The "data" filter refuses absolute paths, links out of the folder and devices.
            bundle.extractall(plan.install_root, filter="data")
    except (tarfile.TarError, OSError) as exc:
        raise InstallError("The Ollama download could not be unpacked. Try again.") from exc
    if plan.executable.exists():
        plan.executable.chmod(plan.executable.stat().st_mode | 0o111)
    return plan.executable


def install_downloaded(
    plan: InstallPlan,
    archive: Path,
    *,
    runner: Runner = subprocess.run,
    client: Optional[httpx.Client] = None,
) -> Path:
    """Install the verified download; returns the ``ollama`` executable."""
    if plan.platform == "darwin":
        executable = _install_macos(plan, archive, runner)
    elif plan.platform == "windows":
        executable = _install_windows(plan, archive, runner)
    else:
        executable = _install_linux(plan, archive, client)
    if not Path(executable).is_file():
        raise InstallError("Ollama was installed, but AutoYou cannot find it. Install it from ollama.com/download.")
    logger.info("Installed Ollama at %s", executable)
    return Path(executable)


def launch_ollama(executable: str) -> None:
    """Start ``ollama serve`` in the background, detached from AutoYou."""
    kwargs: dict = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen([executable, "serve"], **kwargs)  # nosec B603 - the installed Ollama binary


__all__ = [
    "InstallCancelled",
    "InstallError",
    "InstallPlan",
    "OLLAMA_DOWNLOAD_PAGE",
    "download_file",
    "find_ollama_executable",
    "install_downloaded",
    "install_plan",
    "launch_ollama",
]
