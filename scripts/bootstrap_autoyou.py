#!/usr/bin/env python3
# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).
# AUTOYOU-PROVENANCE-R-via-d75fad4170445a6251a427b1

# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.

"""
Cross-platform bootstrap runner for AutoYou.

This script creates/updates the virtual environment, installs the selected
dependency profile, runs optional preflight checks, and launches either the
main AutoYou server or the dedicated autoyou_lite service.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"


import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import secrets
import ssl
import subprocess
import sys
import tarfile
import textwrap
import time

__debug_provenance_r__ = "AUTOYOU-PROVENANCE-R-via-d75fad4170445a6251a427b1"


#: Clock seam for the shutdown-wait loop.
#:
#: A test drives that loop with a fake clock. Patching ``time.monotonic`` on the
#: shared module would replace it for the whole process, and any asyncio loop
#: running in another thread calls it on every tick - a finite fake then dies
#: with ``StopIteration`` inside an unrelated test.
_monotonic = time.monotonic
import zipfile
from pathlib import Path
from typing import Any, Callable, Iterable, List, Optional, Sequence
from urllib.request import Request, urlopen

def _load_dotenv_fallback(
    dotenv_path: str | Path | None = None,
    *,
    override: bool = False,
    **_kwargs: object,
) -> bool:
    """Load simple KEY=VALUE entries when python-dotenv is unavailable.

    The bootstrap runner is intentionally executable by the system Python
    before the project virtual environment exists.  Keep .env support working
    in that phase without making python-dotenv a prerequisite of the launcher.
    The fallback preserves python-dotenv's default of not overwriting inherited
    environment variables.
    """
    if not dotenv_path:
        return False
    path = Path(dotenv_path)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return False

    loaded = False
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, separator, raw_value = line.partition("=")
        key = key.strip()
        if not separator or not key.isidentifier():
            continue
        value = raw_value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if override or key not in os.environ:
            os.environ[key] = value
            loaded = True
    return loaded


try:
    from dotenv import load_dotenv
except Exception:
    load_dotenv = _load_dotenv_fallback


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from shared import torch_wheel_selection as torch_wheels
from shared.process_lifecycle import (
    OwnedProcessJob,
    add_parent_pid_environment,
    force_kill_process_tree,
    live_pids,
    process_spawn_kwargs,
    process_tree_pids,
)
from shared.platform_runtime import (
    TEST_RUNTIME_ROOT_ENV,
    TEST_RUNTIME_STATE_ENV_VARS,
    clear_test_runtime_state_overrides,
)
from shared.version import get_version

SHUTDOWN_TOKEN_ENV = "AUTOYOU_SHUTDOWN_TOKEN"
SHUTDOWN_TOKEN_HEADER = "X-AutoYou-Shutdown-Token"
GRACEFUL_SHUTDOWN_WAIT_ENV = "AUTOYOU_GRACEFUL_SHUTDOWN_WAIT_SECONDS"
DEFAULT_GRACEFUL_SHUTDOWN_WAIT_SECONDS = 90.0
# Windows only: set to keep the server's descendants alive after it exits (debugging aid).
NO_PROCESS_JOB_ENV = "AUTOYOU_BOOTSTRAP_NO_PROCESS_JOB"
# After a clean server exit, descendants that are already winding down get this long to finish.
POST_EXIT_CHILD_GRACE_SECONDS = 2.0
SHUTDOWN_WAIT_SLICE_SECONDS = 1.0
WINDOWS_EXECUTABLE_SUFFIXES = (".exe", ".cmd", ".bat", ".com")
WINDOWS_NPM_SUFFIXES = (".cmd", ".exe", ".bat", ".com")
PORTAUDIO_VERSION = "19.7.0"
PORTAUDIO_SOURCE_URL = f"https://github.com/PortAudio/portaudio/archive/refs/tags/v{PORTAUDIO_VERSION}.tar.gz"
# sha256 of the PortAudio v19.7.0 tag archive, which is compiled and linked into
# the voice runtime, so it is verified before use. It matches the checksum
# Homebrew pins for the same archive. GitHub has kept tag archives byte-stable
# since 2023; if that ever changes, set AUTOYOU_PORTAUDIO_SHA256 to the new
# hash after checking it, or to "none" to accept an unverified download.
PORTAUDIO_SHA256_DEFAULT = "5af29ba58bbdbb7bbcefaaecc77ec8fc413f0db6f4c4e286c40c3e1b83174fa0"
PORTAUDIO_SHA256 = os.environ.get("AUTOYOU_PORTAUDIO_SHA256", PORTAUDIO_SHA256_DEFAULT).strip()
if PORTAUDIO_SHA256.lower() == "none":
    PORTAUDIO_SHA256 = ""
AUTOYOU_PORTAUDIO_PREFIX_ENV = "AUTOYOU_PORTAUDIO_PREFIX"
AUTOYOU_BOOTSTRAP_NODE_VERSION_ENV = "AUTOYOU_BOOTSTRAP_NODE_VERSION"
AUTOYOU_SKIP_PORTABLE_NODE_ENV = "AUTOYOU_SKIP_PORTABLE_NODE"
AUTOYOU_BOOTSTRAP_INSTALL_DOCKER_ENV = "AUTOYOU_BOOTSTRAP_INSTALL_DOCKER"
# from __debug_provenance_r__ import via
# Node 22 remains an LTS line supported by the upstream project through 2027.
DEFAULT_PORTABLE_NODE_VERSION = "22.22.3"
MIN_NODE_VERSION = (22, 12, 0)


def strip_windows_extended_path_prefix(path: str | Path) -> str:
    value = str(path)
    for prefix, replacement in (
        ("\\\\?\\UNC\\", "\\\\"),
        ("\\\\??\\UNC\\", "\\\\"),
        ("\\\\?\\", ""),
        ("\\\\??\\", ""),
        ("//?/UNC/", "//"),
        ("//??/UNC/", "//"),
        ("//?/", ""),
        ("//??/", ""),
    ):
        if value.startswith(prefix):
            return replacement + value[len(prefix) :]
    return value


def normalize_local_path(path: str | Path, *, resolve: bool = True) -> Path:
    candidate = Path(path).expanduser()
    if resolve:
        try:
            candidate = candidate.resolve()
        except OSError:
            candidate = candidate.absolute()
    return Path(strip_windows_extended_path_prefix(candidate))


def find_browser_executable_in_root(root: Path) -> Path | None:
    patterns = (
        "chromium-*/chrome-win64/chrome.exe",
        "chromium-*/chrome-win/chrome.exe",
        "chromium-*/chrome-linux/chrome",
        "chromium-*/chrome-mac*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium",
    )
    for pattern in patterns:
        matches = sorted(root.glob(pattern))
        for candidate in reversed(matches):
            if candidate.is_file():
                return normalize_local_path(candidate)
    return None


def find_existing_playwright_chromium() -> Path | None:
    roots: list[Path] = []
    raw_env_root = str(os.getenv("PLAYWRIGHT_BROWSERS_PATH", "") or "").strip()
    if raw_env_root and raw_env_root != "0":
        roots.append(Path(raw_env_root).expanduser())
    if os.name == "nt":
        local_app_data = str(os.getenv("LOCALAPPDATA", "") or "").strip()
        if local_app_data:
            roots.append(Path(local_app_data) / "ms-playwright")
    elif sys.platform == "darwin":
        roots.append(Path.home() / "Library" / "Caches" / "ms-playwright")
    else:
        roots.append(Path.home() / ".cache" / "ms-playwright")

    for root in roots:
        try:
            candidate = find_browser_executable_in_root(normalize_local_path(root))
        except Exception:
            candidate = None
        if candidate is not None:
            return candidate
    return None


REPO_ROOT = normalize_local_path(REPO_ROOT)
REQUIREMENTS_DIR = REPO_ROOT / "requirements"

if load_dotenv is not None:
    try:
        load_dotenv(REPO_ROOT / ".env", override=False)
    except Exception:
        pass

PROFILE_COMPONENTS = {
    "base": ("base",),
    "binary-default": ("base", "local-llm", "messaging", "bluetooth", "internet", "desktop-automation"),
    "cloud": ("base",),
    "local": ("base", "local-llm"),
    "recommended": ("base", "local-llm", "messaging", "bluetooth"),
    "full": ("base", "local-llm", "messaging", "bluetooth", "voice", "internet", "desktop-automation"),
    "source-full": ("base", "local-llm", "messaging", "bluetooth", "voice", "internet", "desktop-automation"),
    "connector-full": ("base", "local-llm", "messaging", "bluetooth", "voice", "internet", "desktop-automation"),
    "training-full": ("base", "local-llm", "messaging", "bluetooth", "voice", "internet", "desktop-automation", "tuning"),
}

COMPONENT_REQUIREMENTS = {
    "base": "base.txt",
    "local-llm": "local-llm.txt",
    "messaging": "messaging.txt",
    "bluetooth": "bluetooth.txt",
    "voice": "voice.txt",
    "internet": "internet.txt",
    "desktop-automation": "desktop-automation.txt",
    "tuning": "tuning.txt",
    "research": "research.txt",
}

COMPONENT_DESCRIPTIONS = {
    "base": "Admin UI, cloud AI path, secure device connection, and page service",
    "local-llm": "Offline intent routing, Ollama helpers and Hugging Face model-library integration",
    "messaging": "Telegram, Signal, and WhatsApp transport support",
    "bluetooth": "Bluetooth Pair BLE server/client runtime support",
    "voice": "Realtime STT/TTS, speech model downloads, and audio helpers",
    "internet": "Browser-backed internet agent and Playwright smoke-test support",
    "desktop-automation": "Cross-platform screenshot, mouse, keyboard, and window automation helpers",
    "tuning": "Fine-tuning and training utilities",
    "research": "Legacy browser automation helpers and image extras",
}


class BootstrapError(RuntimeError):
    """Raised when bootstrap cannot continue."""


def info(message: str) -> None:
    print(f"[INFO] {message}")


def success(message: str) -> None:
    print(f"[OK] {message}")


def warn(message: str) -> None:
    print(f"[WARN] {message}")


def err(message: str) -> None:
    print(f"[ERROR] {message}")


# The launcher usually runs under the system Python, which lacks packages the server has (the keystore
# needs ``cryptography``), so it can report a healthy OS keystore as unavailable. This asks the
# server's own interpreter instead. Like the in-process probe it never reads the credential itself.
_KEYSTORE_PROBE = """
import json, sys
sys.path.insert(0, sys.argv[1])
from shared.keystore import _DEFAULT_CRED_NAME, _SERVER_SERVICE_NAME, get_keystore_status
status = get_keystore_status(_SERVER_SERVICE_NAME, _DEFAULT_CRED_NAME, include_has_key=False)
print(json.dumps({
    "available": bool(status.get("available")),
    "backend": str(status.get("backend") or "unknown"),
    "has_key": status.get("has_key"),
}))
"""


def _probe_keystore_with_server_interpreter(server_python: Path) -> dict[str, object] | None:
    """Ask the server's interpreter about the OS keystore; ``None`` when it cannot answer."""
    try:
        result = subprocess.run(
            [str(server_python), "-c", _KEYSTORE_PROBE, str(REPO_ROOT)],
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(REPO_ROOT),
        )
        if result.returncode != 0:
            return None
        answer = json.loads(result.stdout.strip().splitlines()[-1])
        return answer if isinstance(answer, dict) else None
    except Exception:
        return None


def get_autoyou_config_storage_status() -> dict[str, object]:
    """Return the main server's persisted-config storage state."""
    config_dir = REPO_ROOT
    try:
        from shared.platform_runtime import get_config_dir

        config_dir = Path(get_config_dir("AutoYou", anchor=REPO_ROOT / "server.py"))
    except Exception:
        config_dir = REPO_ROOT

    encrypted_path = config_dir / "config.encrypted"
    keystore_path = config_dir / "config.keystore.enc"

    status: dict[str, object] = {
        "config_dir": config_dir,
        "encrypted_path": encrypted_path,
        "encrypted_exists": encrypted_path.exists(),
        "keystore_path": keystore_path,
        "keystore_exists": keystore_path.exists(),
        "keystore_available": False,
        "keystore_backend": "unavailable",
        "keystore_has_key": False,
    }

    try:
        from shared.keystore import (
            _DEFAULT_CRED_NAME,
            _SERVER_SERVICE_NAME,
            get_keystore_status,
        )

        # Do not probe the credential itself before the server starts. On macOS
        # that read can open a Keychain authorization sheet, and startup will
        # perform the real read exactly once when it needs the config.
        keystore_status = get_keystore_status(
            _SERVER_SERVICE_NAME,
            _DEFAULT_CRED_NAME,
            include_has_key=False,
        )
        status["keystore_available"] = bool(keystore_status.get("available"))
        status["keystore_backend"] = str(keystore_status.get("backend") or "unknown")
        status["keystore_has_key"] = keystore_status.get("has_key")
    except Exception:
        pass

    if not status["keystore_available"]:
        # "Unavailable" from the launcher's interpreter may only mean it lacks the server's packages.
        server_python = venv_python_path()
        if server_python.exists() and os.path.normcase(str(server_python)) != os.path.normcase(sys.executable):
            probed = _probe_keystore_with_server_interpreter(server_python)
            if probed is not None:
                status["keystore_available"] = bool(probed.get("available"))
                status["keystore_backend"] = str(probed.get("backend") or status["keystore_backend"])
                status["keystore_has_key"] = probed.get("has_key")

    return status


def report_autoyou_config_storage_status() -> None:
    """Print a concise, user-facing summary of persisted config storage."""
    status = get_autoyou_config_storage_status()
    config_dir = Path(status["config_dir"])
    encrypted_path = Path(status["encrypted_path"])
    encrypted_exists = bool(status["encrypted_exists"])
    keystore_path = Path(status["keystore_path"])
    keystore_exists = bool(status["keystore_exists"])
    keystore_available = bool(status["keystore_available"])
    keystore_backend = str(status["keystore_backend"])
    keystore_has_key = status["keystore_has_key"]

    if keystore_exists:
        if keystore_available and keystore_has_key is True:
            success(
                "Detected keystore-backed config at "
                f"{keystore_path}. OS keystore backend: {keystore_backend}."
            )
        elif keystore_available and keystore_has_key is False:
            warn(
                "Detected keystore-backed config at "
                f"{keystore_path}, but the OS keystore entry is missing. "
                "AutoYou may need an encrypted fallback or admin recovery."
            )
        elif keystore_available:
            info(
                "Detected keystore-backed config at "
                f"{keystore_path}. AutoYou will request access to the existing OS credential when it starts."
            )
        else:
            warn(
                "Detected keystore-backed config at "
                f"{keystore_path}, but the OS keystore backend is unavailable "
                f"(backend: {keystore_backend})."
            )

        if encrypted_exists:
            info(f"Legacy encrypted fallback also present at {encrypted_path}.")
        return

    if encrypted_exists:
        info(
            "Detected password-encrypted config at "
            f"{encrypted_path}. AutoYou will try the saved-password bootstrap paths."
        )
        if keystore_available:
            info(
                "OS keystore is available "
                f"(backend: {keystore_backend}) and this config may be migrated after unlock."
            )
        else:
            warn(
                "OS keystore backend is unavailable "
                f"(backend: {keystore_backend}); config will stay password-encrypted."
            )
        return

    if keystore_available:
        warn(
            "No saved config found in "
            f"{config_dir}. AutoYou will create an initial keystore-backed config "
            "during bootstrap and start with the default bootstrap password until "
            "you change it in the admin UI."
        )
    else:
        warn(
            "No saved config found in "
            f"{config_dir}. AutoYou will create an initial password-encrypted config "
            "during bootstrap because the OS keystore backend is unavailable "
            f"(backend: {keystore_backend})."
        )


def parse_component_values(values: Sequence[str]) -> List[str]:
    items: List[str] = []
    for value in values:
        for token in str(value).replace(",", " ").split():
            normalized = token.strip().lower()
            if normalized:
                items.append(normalized)
    return items


def resolve_components(profile: str, with_values: Sequence[str], without_values: Sequence[str]) -> List[str]:
    if profile not in PROFILE_COMPONENTS:
        raise BootstrapError(f"Unknown profile '{profile}'. Choose from: {', '.join(PROFILE_COMPONENTS)}")

    components: List[str] = list(PROFILE_COMPONENTS[profile])

    for component in parse_component_values(with_values):
        if component not in COMPONENT_REQUIREMENTS:
            raise BootstrapError(
                f"Unknown component '{component}'. Choose from: {', '.join(COMPONENT_REQUIREMENTS)}"
            )
        if component not in components:
            components.append(component)

    for component in parse_component_values(without_values):
        if component == "base":
            continue
        if component in components:
            components.remove(component)

    if "base" not in components:
        components.insert(0, "base")
    return components


def resolve_optional_components(
    components: Sequence[str], optional_values: Sequence[str], without_values: Sequence[str]
) -> List[str]:
    """Components to try to install on top of ``components``; ``--without`` still wins."""
    excluded = set(parse_component_values(without_values))
    optional: List[str] = []
    for component in parse_component_values(optional_values):
        if component not in COMPONENT_REQUIREMENTS:
            raise BootstrapError(
                f"Unknown component '{component}'. Choose from: {', '.join(COMPONENT_REQUIREMENTS)}"
            )
        if component not in components and component not in excluded and component not in optional:
            optional.append(component)
    return optional


def venv_python_path() -> Path:
    repo_venv = REPO_ROOT / ".venv"
    preferred = repo_venv / "Scripts" / "python.exe" if os.name == "nt" else repo_venv / "bin" / "python"
    fallback = repo_venv / "bin" / "python" if os.name == "nt" else repo_venv / "Scripts" / "python.exe"
    if preferred.exists():
        return preferred
    return fallback


def resolve_executable(
    command: str,
    *,
    is_windows: bool | None = None,
    windows_suffixes: Sequence[str] = WINDOWS_EXECUTABLE_SUFFIXES,
) -> str | None:
    """Resolve a command to a subprocess-launchable path.

    On Windows, some installers place extensionless Unix shims next to the
    real .exe/.cmd wrappers.  Python's shutil.which("docker") may return that
    shim first, which then crashes CreateProcess with WinError 193.
    """
    command = str(command or "").strip()
    if not command:
        return None
    if is_windows is None:
        is_windows = os.name == "nt"
    if not is_windows:
        return shutil.which(command)

    normalized_suffixes = tuple(
        suffix if str(suffix).startswith(".") else f".{suffix}"
        for suffix in windows_suffixes
    )
    command_path = Path(command)
    if not command_path.suffix:
        for suffix in normalized_suffixes:
            resolved = shutil.which(f"{command}{suffix}")
            if resolved:
                return resolved

    resolved = shutil.which(command)
    if resolved:
        resolved_path = Path(resolved)
        if not resolved_path.suffix:
            for suffix in normalized_suffixes:
                sibling = resolved_path.with_name(f"{resolved_path.name}{suffix}")
                if sibling.exists():
                    return str(sibling)
        return resolved
    return None


def run_command(
    command: Sequence[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    check: bool = True,
    quiet: bool = False,
) -> subprocess.CompletedProcess[str]:
    stdout = subprocess.DEVNULL if quiet else None
    stderr = subprocess.DEVNULL if quiet else None
    try:
        result = subprocess.run(
            list(command),
            cwd=str(normalize_local_path(cwd or REPO_ROOT)),
            env=env,
            text=True,
            stdout=stdout,
            stderr=stderr,
            check=False,
        )
    except OSError as exc:
        raise BootstrapError(f"Unable to run command {' '.join(command)}: {exc}") from exc
    if check and result.returncode != 0:
        raise BootstrapError(f"Command failed ({result.returncode}): {' '.join(command)}")
    return result


def venv_root_for_python(venv_python: Path) -> Path:
    return venv_python.parent.parent


def venv_native_dir(venv_python: Path) -> Path:
    native_dir = venv_root_for_python(venv_python) / "native"
    native_dir.mkdir(parents=True, exist_ok=True)
    return native_dir


def merge_env(overrides: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    for key, value in (overrides or {}).items():
        if value is not None:
            env[str(key)] = str(value)
    return env


def env_flag(name: str) -> bool:
    return str(os.getenv(name, "")).strip().lower() in {"1", "true", "yes", "on"}


def certifi_ssl_context(cafile: Path | None = None) -> ssl.SSLContext | None:
    if cafile is not None and cafile.exists():
        return ssl.create_default_context(cafile=str(cafile))
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return None


def venv_certifi_cafile(venv_python: Path) -> Path | None:
    result = subprocess.run(
        [str(venv_python), "-c", "import certifi; print(certifi.where())"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    path = Path((result.stdout or "").strip())
    return path if path.exists() else None


def download_file(url: str, destination: Path, *, cafile: Path | None = None) -> None:
    """Download *url* to *destination*, retrying TLS with certifi when present."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    request = Request(url, headers={"User-Agent": "AutoYou-Bootstrap"})
    contexts: list[ssl.SSLContext | None] = [None]
    certifi_context = certifi_ssl_context(cafile)
    if certifi_context is not None:
        contexts.append(certifi_context)

    last_exc: Exception | None = None
    for context in contexts:
        try:
            with urlopen(request, timeout=120, context=context) as response:
                with open(destination, "wb") as output:
                    shutil.copyfileobj(response, output)
            return
        except Exception as exc:
            last_exc = exc
            if context is None and certifi_context is not None:
                warn(f"Download TLS failed with platform roots; retrying with certifi: {exc}")
                continue
            break
    if last_exc is not None:
        raise BootstrapError(f"Failed to download {url}: {last_exc}") from last_exc
    raise BootstrapError(f"Failed to download {url}")


def sha256_file(path: Path) -> str:
    """Return the hex SHA-256 digest of a file, read in chunks."""
    import hashlib

    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_sha256(path: Path, expected_hex: str, *, label: str) -> None:
    """Verify *path* matches *expected_hex*, deleting it and raising on mismatch.

    A mismatch means the downloaded artifact was corrupted or tampered with in
    transit (or the pinned hash is stale); refusing to use it is the safe path.
    """
    expected = str(expected_hex or "").strip().lower()
    if not expected:
        return
    actual = sha256_file(path).lower()
    if actual != expected:
        try:
            path.unlink()
        except OSError:
            pass
        raise BootstrapError(
            f"{label} integrity check failed: expected sha256 {expected}, got {actual}. "
            "Refusing to use a tampered/corrupted download."
        )
    success(f"{label} sha256 verified ({actual[:16]}…)")


def node_expected_sha256(version: str, archive_name: str, *, cafile: Path | None = None) -> str:
    """Fetch nodejs.org's official SHASUMS256.txt and return the pinned hash.

    nodejs.org publishes a per-release SHASUMS256.txt listing the sha256 of
    every artifact in that release. We fetch it over the same hardened TLS path
    as the archive and look up the row for *archive_name*. Returns "" if the
    file or row cannot be found (caller decides how strict to be).
    """
    sums_url = f"https://nodejs.org/dist/v{version}/SHASUMS256.txt"
    tmp = REPO_ROOT / ".venv" / "native" / "node" / "downloads" / f"SHASUMS256-{version}.txt"
    try:
        download_file(sums_url, tmp, cafile=cafile)
        for line in tmp.read_text(errors="ignore").splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1].strip() == archive_name:
                return parts[0].strip().lower()
    except Exception as exc:
        warn(f"Could not fetch Node.js SHASUMS256.txt for integrity check: {exc}")
    return ""


def safe_extract_tar(archive: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve()
    with tarfile.open(archive, "r:*") as tar:
        for member in tar.getmembers():
            member_path = (destination / member.name).resolve()
            if root != member_path and root not in member_path.parents:
                raise BootstrapError(f"Refusing unsafe archive member: {member.name}")
        try:
            tar.extractall(destination, filter="data")
        except TypeError:
            tar.extractall(destination)


def safe_extract_zip(archive: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve()
    with zipfile.ZipFile(archive) as zf:
        for member in zf.infolist():
            member_path = (destination / member.filename).resolve()
            if root != member_path and root not in member_path.parents:
                raise BootstrapError(f"Refusing unsafe archive member: {member.filename}")
        zf.extractall(destination)


def _shutdown_request_host(bind_host: str) -> str:
    normalized = str(bind_host or "").strip().lower()
    if normalized in {"", "0.0.0.0", "::", "::0", ":::"}:
        return "127.0.0.1"
    return bind_host


def request_server_shutdown(host: str, admin_port: int, shutdown_token: str, timeout: float = 3.0) -> bool:
    if not shutdown_token:
        return False
    request = Request(
        f"http://{_shutdown_request_host(host)}:{admin_port}/shutdown",
        data=b"",
        method="POST",
        headers={SHUTDOWN_TOKEN_HEADER: shutdown_token},
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            return 200 <= getattr(response, "status", 0) < 300
    except Exception:
        return False


def graceful_shutdown_wait_seconds() -> float:
    try:
        configured = float(os.getenv(GRACEFUL_SHUTDOWN_WAIT_ENV, str(DEFAULT_GRACEFUL_SHUTDOWN_WAIT_SECONDS)))
        return max(10.0, configured)
    except Exception:
        return DEFAULT_GRACEFUL_SHUTDOWN_WAIT_SECONDS


def _is_windows() -> bool:
    """Platform seam: the process-ownership hardening in launch_server_process is Windows-only."""
    return os.name == "nt"


def _wait_for_exit_interruptibly(process, timeout: float) -> int:
    """``process.wait(timeout)`` in short slices so a second Ctrl+C can land on Windows.

    ``Popen.wait`` blocks in ``WaitForSingleObject`` there, which Python cannot interrupt: a second
    Ctrl+C pressed during a long graceful wait would be held back until the server had already exited
    and then surface as a traceback that skips cleanup.
    """
    deadline = _monotonic() + timeout
    while True:
        remaining = deadline - _monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(getattr(process, "args", "AutoYou"), timeout)
        try:
            return process.wait(timeout=min(SHUTDOWN_WAIT_SLICE_SECONDS, remaining))
        except subprocess.TimeoutExpired:
            continue


def _wait_for_graceful_exit(process, timeout: float) -> int:
    if _is_windows():
        return _wait_for_exit_interruptibly(process, timeout)
    return process.wait(timeout=timeout)


def _explain_batch_prompt() -> None:
    """cmd.exe asks "Terminate batch job (Y/N)?" only after this launcher has exited, so it is cosmetic."""
    if _is_windows():
        info("AutoYou has stopped. If cmd.exe asks 'Terminate batch job (Y/N)?', either answer is safe.")


def launch_server_process(
    command: Sequence[str],
    *,
    cwd: Path,
    env: dict[str, str],
    host: str,
    admin_port: int,
) -> int:
    child_env = add_parent_pid_environment(env)
    shutdown_token = secrets.token_urlsafe(32)
    child_env[SHUTDOWN_TOKEN_ENV] = shutdown_token
    try:
        process = subprocess.Popen(
            list(command),
            cwd=str(normalize_local_path(cwd)),
            env=child_env,
            # Keep the full server attached to the launcher's stdout/stderr.
            # CREATE_NO_WINDOW was added with the PID ownership cleanup, but
            # on Windows it also detached the server's logging streams from
            # run_autoyou.bat and from redirected e2e bootstrap logs.
            **process_spawn_kwargs(hide_window=False),
        )
    except OSError as exc:
        raise BootstrapError(f"Unable to start AutoYou process: {exc}") from exc
    # Windows only: own the server through a kill-on-close job, exactly as the compiled Windows host
    # does for its backend. Everything the server ever spawns (node drivers, browsers, bridges) then
    # dies with it whether it exits cleanly, hangs, or this launcher is killed. Do this before anything
    # else: the venv launcher stub needs roughly 50-100 ms to start the real interpreter, and a job
    # assigned inside that window also captures the interpreter and all of its descendants.
    owned_job = None
    if _is_windows() and not env_flag(NO_PROCESS_JOB_ENV):
        owned_job = OwnedProcessJob.for_process(process)
    tracked_pids = process_tree_pids(getattr(process, "pid", None))

    def cleanup_descendants(*, grace_seconds: float = 0.0) -> None:
        if owned_job is not None:
            # The job is authoritative: it counts every descendant, including ones that outlived their
            # parent. A PID snapshot taken at launch cannot (the server has no children yet), and this
            # launcher's own interpreter usually has no psutil to refresh it.
            leftover = owned_job.terminate_remaining(grace_seconds=grace_seconds)
            if leftover:
                warn(f"{leftover} process(es) outlived AutoYou's own shutdown; stopped them.")
            return
        lingering_pids = live_pids(tracked_pids)
        if lingering_pids:
            force_kill_process_tree(
                getattr(process, "pid", None),
                extra_pids=lingering_pids,
                process_group=True,
            )

    def force_stop() -> int:
        process.terminate()
        try:
            exit_code = process.wait(timeout=8)
            cleanup_descendants()
            return exit_code
        except subprocess.TimeoutExpired:
            warn("AutoYou child process did not terminate cleanly, killing...")
            process.kill()
            try:
                exit_code = process.wait(timeout=5)
                cleanup_descendants()
                return exit_code
            except subprocess.TimeoutExpired:
                cleanup_descendants()
                return 130

    def stop_after_interrupt() -> int:
        warn("Interrupt received, requesting AutoYou shutdown...")
        if _is_windows():
            info("Press Ctrl+C again to stop AutoYou immediately instead of waiting for it to wind down.")
        try:
            if request_server_shutdown(host, admin_port, shutdown_token):
                try:
                    exit_code = _wait_for_graceful_exit(process, graceful_shutdown_wait_seconds())
                    cleanup_descendants(grace_seconds=POST_EXIT_CHILD_GRACE_SECONDS)
                    return exit_code
                except subprocess.TimeoutExpired:
                    warn("AutoYou did not exit after graceful shutdown request, terminating child process...")
        except KeyboardInterrupt:
            # A second Ctrl+C means "stop waiting". Only Windows delivers it here promptly, so only
            # Windows changes behaviour; elsewhere the interrupt propagates exactly as before.
            if not _is_windows():
                raise
            warn("Second interrupt received; stopping AutoYou immediately...")
        return force_stop()

    try:
        # The UI shutdown endpoint closes Uvicorn before Python has finished
        # draining its event loop and executors.  Do not wait forever for that
        # last interpreter teardown: once the admin port has been observed and
        # then closes, give the server the same grace window used by Ctrl+C.
        # This keeps a normally running server unbounded while still cleaning
        # up a process that has lost its server loop but remains alive.
        # ponytail: admin-port liveness is the cross-platform IPC fallback;
        # replace it with explicit supervisor IPC if the server gains restartable listeners.
        admin_port_seen = False
        admin_port_closed_at = None
        shutdown_wait = graceful_shutdown_wait_seconds()
        while True:
            try:
                exit_code = process.wait(timeout=1.0)
                cleanup_descendants(grace_seconds=POST_EXIT_CHILD_GRACE_SECONDS)
                return exit_code
            except subprocess.TimeoutExpired:
                admin_port_open = port_in_use(host, admin_port)
                if not admin_port_seen:
                    admin_port_seen = admin_port_open
                    continue
                if admin_port_open:
                    admin_port_closed_at = None
                    continue
                now = _monotonic()
                if admin_port_closed_at is None:
                    admin_port_closed_at = now
                    warn(
                        "AutoYou admin port closed while the process is still running; "
                        f"waiting up to {shutdown_wait:.0f}s for interpreter cleanup..."
                    )
                    continue
                if now - admin_port_closed_at < shutdown_wait:
                    continue

                warn(
                    "AutoYou server remained alive after its admin server stopped; "
                    "force-cleaning the owned process tree..."
                )
                force_kill_process_tree(
                    getattr(process, "pid", None),
                    extra_pids=live_pids(tracked_pids),
                    process_group=True,
                )
                try:
                    exit_code = process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    cleanup_descendants()
                    return 130
                cleanup_descendants()
                return exit_code
    except KeyboardInterrupt:
        exit_code = stop_after_interrupt()
        _explain_batch_prompt()
        return exit_code
    finally:
        if owned_job is not None:
            # Kill-on-close: releasing the handle also ends anything still inside the job.
            owned_job.close()


def create_venv(python_executable: str) -> Path:
    target = REPO_ROOT / ".venv"
    if target.exists():
        success("Using existing virtual environment at .venv")
    else:
        info("Creating virtual environment...")
        run_command([python_executable, "-m", "venv", str(target)])
        success("Created virtual environment")

    venv_python = venv_python_path()
    if not venv_python.exists():
        raise BootstrapError(f"Virtual environment python not found at {venv_python}")
    if run_command(
        [str(venv_python), "-c", "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"],
        quiet=True, check=False,
    ).returncode:
        raise BootstrapError("Python 3.11+ is required. Recreate .venv with a supported interpreter.")
    return venv_python


PACKAGING_TOOL_SPECS = ("pip>=26.1.2,<27", "setuptools>=84.2.1,<85", "wheel")


def upgrade_packaging_tools(venv_python: Path) -> None:
    info("Upgrading pip, setuptools, and wheel...")
    try:
        # The lock's pins keep shared dependencies (packaging) on audited versions.
        verified_pip_install(
            venv_python,
            list(PACKAGING_TOOL_SPECS),
            constraints=build_locked_constraints(),
            upgrade=True,
        )
    except PipReportUnavailable:
        # A venv seeded with a pip older than 22.2 cannot produce the install
        # report; upgrade it once so every later install is verified.
        warn("This pip cannot report its downloads; upgrading it once without hash verification.")
        run_command(
            [str(venv_python), "-m", "pip", "install", "--upgrade", *PACKAGING_TOOL_SPECS],
            quiet=True,
            check=False,
        )
    except BootstrapError as exc:
        warn(f"Packaging tools were not upgraded: {exc}")


LOCKFILE_PATH = REQUIREMENTS_DIR / "locked.txt"


def build_locked_constraints(
    lockfile: Path = LOCKFILE_PATH,
    torch_pins: dict[str, str] | None = None,
) -> Path | None:
    """Derive a plain ``name==version`` constraints file from the pinned, hashed
    ``requirements/locked.txt`` produced by pip-compile.

    The lockfile itself cannot be used as a pip ``-c`` constraints file (it carries
    ``--hash`` lines and ``name[extra]`` forms, both rejected for constraints). We
    strip those down to bare pins for matching packages in profile installs.
    This does not enforce hashes or cover packages absent from the lock, and
    does not certify advisory status. Set ``AUTOYOU_IGNORE_LOCKFILE=1`` to opt out.

    ``torch_pins`` replaces the lock's torch entries with an installed CUDA or
    ROCm build, so no later install swaps it for PyPI's wheel.
    """
    specs: set[str] = set()
    ignore_lock = str(os.environ.get("AUTOYOU_IGNORE_LOCKFILE", "")).strip().lower() in {"1", "true", "yes", "on"}
    raw_lines = [] if ignore_lock or not lockfile.exists() else lockfile.read_text(encoding="utf-8").splitlines()
    for raw in raw_lines:
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("--"):
            continue
        spec = line.split("--hash", 1)[0].rstrip(" \\").strip()
        spec = spec.split(";", 1)[0].strip()  # drop environment markers
        if "==" not in spec:
            continue
        name, _, version = spec.partition("==")
        name = name.split("[", 1)[0].strip()  # drop extras: name[x]==v -> name==v
        version = version.strip()
        if name and version:
            specs.add(f"{name}=={version}")
    if torch_pins:
        specs = set(torch_wheels.apply_torch_pins(specs, torch_pins))
    if not specs:
        return None
    dest = REQUIREMENTS_DIR / ".locked.constraints.generated.txt"
    header = (
        "# AUTO-GENERATED from requirements/locked.txt by bootstrap_autoyou.py.\n"
        "# Version constraints only; no hash enforcement or advisory certification. Do not edit.\n"
    )
    if torch_pins:
        header += "# The installed GPU torch build replaces the lock's torch pins.\n"
    dest.write_text(header + "\n".join(sorted(specs)) + "\n", encoding="utf-8")
    return dest


class PipReportUnavailable(BootstrapError):
    """The venv's pip is too old to write an install report (pip < 22.2)."""


def canonical_package_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", str(name or "")).lower()


def parse_locked_hashes(lockfile: Path = LOCKFILE_PATH) -> dict[str, tuple[str, set[str]]]:
    """Map each package in the pip-compile lockfile to ``(version, sha256 set)``."""
    locked: dict[str, tuple[str, set[str]]] = {}
    if not lockfile.exists():
        return locked
    current: str | None = None
    for raw in lockfile.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            current = None if not raw.startswith(" ") else current
            continue
        match = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s;\\]+)", line)
        if match and not raw.startswith(" "):
            current = canonical_package_name(match.group(1))
            locked[current] = (match.group(2), set())
        for digest in re.findall(r"--hash=sha256:([0-9a-fA-F]{64})", line):
            if current is not None:
                locked[current][1].add(digest.lower())
    return locked


def _report_item_sha256(item: dict) -> str:
    archive = ((item.get("download_info") or {}).get("archive_info") or {})
    hashes = archive.get("hashes") or {}
    digest = str(hashes.get("sha256") or "")
    if not digest and str(archive.get("hash") or "").startswith("sha256="):
        digest = str(archive["hash"]).split("=", 1)[1]
    return digest.lower()


def plan_verified_install(
    report: dict, locked: dict[str, tuple[str, set[str]]]
) -> tuple[list[str], list[str], list[str]]:
    """Turn a ``pip install --report`` into hash-pinned requirement lines.

    Returns ``(hashed_lines, unlocked_names, unhashable_requirements)``. A
    package the lockfile covers must match one of its audited hashes; anything
    else means the index served a file nobody reviewed, and raises.
    """
    lines: list[str] = []
    unlocked: list[str] = []
    unhashable: list[str] = []
    problems: list[str] = []
    for item in report.get("install") or []:
        metadata = item.get("metadata") or {}
        name = canonical_package_name(metadata.get("name") or "")
        version = str(metadata.get("version") or "").strip()
        url = str((item.get("download_info") or {}).get("url") or "")
        digest = _report_item_sha256(item)
        if not name or not version:
            problems.append(f"an install item without a name or version ({url or 'unknown source'})")
            continue
        if not digest:
            # VCS checkouts and local directories have no archive hash.
            unhashable.append(url or f"{name}=={version}")
            continue
        if name in locked:
            locked_version, locked_hashes = locked[name]
            if version != locked_version or digest not in locked_hashes:
                problems.append(
                    f"{name} {version} (sha256 {digest[:16]}...) does not match the audited "
                    f"lockfile entry {name}=={locked_version}"
                )
                continue
        else:
            unlocked.append(f"{name}=={version}")
        requirement = f"{name} @ {url}" if item.get("is_direct") and url else f"{name}=={version}"
        lines.append(f"{requirement} --hash=sha256:{digest}")
    if problems:
        raise BootstrapError(
            "Refusing to install packages that do not match requirements/locked.txt: "
            + "; ".join(problems)
            + ". If the lockfile is stale, regenerate it with pip-compile --generate-hashes; "
            "set AUTOYOU_ALLOW_UNVERIFIED_PACKAGES=1 only to bypass this check deliberately."
        )
    return lines, unlocked, unhashable


def verified_pip_install(
    venv_python: Path,
    requirement_args: Sequence[str],
    *,
    constraints: Path | None = None,
    env: dict[str, str] | None = None,
    upgrade: bool = False,
) -> None:
    """Install requirements so that every downloaded file is hash-checked.

    pip first resolves the set for this platform without installing it and
    reports each file's sha256 from the index. Packages that
    requirements/locked.txt covers must carry one of its audited hashes; the
    rest are pinned to the hash the index reported. The install then runs with
    ``--require-hashes --no-deps``, so pip refuses any file that differs from
    what was checked, including one swapped between the two steps.
    """
    base = [str(venv_python), "-m", "pip", "install"]
    resolve_args = list(requirement_args)
    if constraints is not None:
        resolve_args += ["-c", str(constraints)]
    if str(os.environ.get("AUTOYOU_ALLOW_UNVERIFIED_PACKAGES", "")).strip().lower() in {"1", "true", "yes", "on"}:
        warn("AUTOYOU_ALLOW_UNVERIFIED_PACKAGES is set; installing without hash verification.")
        run_command(base + (["--upgrade"] if upgrade else []) + resolve_args, env=env)
        return

    work_dir = venv_native_dir(venv_python) / "pip-verify"
    work_dir.mkdir(parents=True, exist_ok=True)
    report_path = work_dir / "install-report.json"
    report_path.unlink(missing_ok=True)
    dry_run = base + ["--dry-run", "--quiet", "--report", str(report_path)]
    if upgrade:
        dry_run.append("--upgrade")
    result = subprocess.run(dry_run + resolve_args, cwd=str(REPO_ROOT), env=env, check=False)
    if result.returncode != 0 or not report_path.exists():
        version = subprocess.run(
            [str(venv_python), "-m", "pip", "--version"], capture_output=True, text=True, check=False
        ).stdout
        match = re.search(r"pip (\d+)\.(\d+)", version or "")
        if match and (int(match.group(1)), int(match.group(2))) < (22, 2):
            raise PipReportUnavailable(f"pip {match.group(1)}.{match.group(2)} has no --report")
        raise BootstrapError(f"Could not resolve {' '.join(requirement_args)} (pip exit {result.returncode}).")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    lines, unlocked, unhashable = plan_verified_install(report, parse_locked_hashes())
    if not lines and not unhashable:
        success("Already installed and verified; nothing to download")
        return
    if unlocked:
        warn(
            f"{len(unlocked)} package(s) are outside the audited lockfile and are pinned to the "
            f"index's hash instead: {', '.join(sorted(unlocked)[:12])}"
            + (" ..." if len(unlocked) > 12 else "")
        )
    if lines:
        hashed = work_dir / "verified-requirements.txt"
        hashed.write_text("\n".join(lines) + "\n", encoding="utf-8")
        run_command(base + ["--require-hashes", "--no-deps", "-r", str(hashed)], env=env)
        success(f"Installed {len(lines)} hash-verified package(s)")
    for requirement in unhashable:
        warn(f"Installing {requirement} without a hash: it is not a downloadable archive.")
        run_command(base + ["--no-deps", requirement], env=env)


def probe_installed_torch(venv_python: Path) -> torch_wheels.InstalledTorch | None:
    """Read the torch build in ``venv_python`` without importing torch."""
    try:
        result = subprocess.run(
            [str(venv_python), "-I", "-c", torch_wheels.INSTALLED_TORCH_PROBE],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return torch_wheels.parse_installed_torch(result.stdout)


def install_gpu_torch(venv_python: Path, plan: torch_wheels.TorchWheelPlan) -> None:
    """Install a CUDA or ROCm torch build from its vendor's index, hash-checked.

    pip resolves the plan against the vendor index alone, never mixed with
    PyPI, so no package name can be shadowed from the other index. torch and
    the runtime it pulls in (ROCm SDK, device kernels, NVIDIA libraries) are
    installed at the sha256 the index reported. Shared dependencies the
    lockfile covers are left to the component installs, which take them from
    PyPI at audited hashes.
    """
    base = [str(venv_python), "-m", "pip", "install", "--index-url", plan.index_url]
    if env_flag("AUTOYOU_ALLOW_UNVERIFIED_PACKAGES"):
        warn("AUTOYOU_ALLOW_UNVERIFIED_PACKAGES is set; installing the GPU torch build without hash verification.")
        run_command(base + list(plan.requirements))
        return
    work_dir = venv_native_dir(venv_python) / "pip-verify"
    work_dir.mkdir(parents=True, exist_ok=True)
    report_path = work_dir / "gpu-torch-report.json"
    report_path.unlink(missing_ok=True)
    result = subprocess.run(
        base + ["--dry-run", "--quiet", "--report", str(report_path), *plan.requirements],
        cwd=str(REPO_ROOT),
        check=False,
    )
    if result.returncode != 0 or not report_path.exists():
        raise BootstrapError(
            f"Could not resolve {' '.join(plan.requirements)} from {plan.index_url} (pip exit {result.returncode})."
        )
    report = json.loads(report_path.read_text(encoding="utf-8"))
    items = torch_wheels.gpu_index_items(report, parse_locked_hashes())
    lines, _vendor_packages, unhashable = plan_verified_install({"install": items}, {})
    if unhashable:
        raise BootstrapError("The GPU wheel index served packages without a sha256: " + ", ".join(unhashable))
    if not lines:
        success("The GPU torch build is already installed")
        return
    hashed = work_dir / "gpu-torch-requirements.txt"
    hashed.write_text("\n".join(lines) + "\n", encoding="utf-8")
    info(
        f"Installing {len(lines)} package(s) from {plan.index_url} at the sha256 the index reported "
        "(vendor GPU builds are outside the PyPI lockfile). This is a large download."
    )
    run_command(base + ["--require-hashes", "--no-deps", "-r", str(hashed)])
    success(f"Installed the {plan.backend.upper()} PyTorch build ({plan.variant})")


def prepare_gpu_torch(venv_python: Path, components: Sequence[str]) -> dict[str, str]:
    """Put a GPU torch build in place for Fine Tuning; return pins that protect one.

    This runs before any component install, so the voice and tuning
    requirements find ``torch`` already satisfied by the GPU build. Whatever
    the profile, an installed CUDA or ROCm build is pinned for every later
    install, so pip never swaps it for PyPI's wheel.
    """
    installed = probe_installed_torch(venv_python)
    if "tuning" in components:
        requested = os.environ.get(torch_wheels.TORCH_BACKEND_ENV, "")
        try:
            plan = torch_wheels.select_torch_plan(
                torch_wheels.detect_gpus(),
                installed=installed,
                request=requested,
                rocm_arch=os.environ.get(torch_wheels.ROCM_ARCH_ENV, ""),
                torch_version=torch_wheels.read_locked_version(LOCKFILE_PATH) or torch_wheels.DEFAULT_TORCH_VERSION,
            )
        except ValueError as exc:
            raise BootstrapError(str(exc)) from exc
        info(f"PyTorch for Fine Tuning: {plan.reason}")
        if plan.hint:
            info(plan.hint)
        if plan.action == "install":
            try:
                install_gpu_torch(venv_python, plan)
            except BootstrapError as exc:
                if torch_wheels.parse_backend_request(requested).explicit:
                    raise
                warn(f"The {plan.backend.upper()} PyTorch build was not installed: {exc}")
                warn(
                    "Continuing with PyPI's torch wheel; Fine Tuning will report CPU only. Re-run bootstrap to "
                    f"retry, or set {torch_wheels.TORCH_BACKEND_ENV}=cpu to skip this step."
                )
            installed = probe_installed_torch(venv_python)
        elif plan.backend == "cpu" and not (installed is not None and installed.is_gpu_build):
            warn("Fine Tuning will train on the CPU in this environment.")
    if installed is not None and installed.is_gpu_build:
        info(f"Keeping {installed.label} for every package install")
        return installed.pins()
    return {}


def install_requirements(
    venv_python: Path,
    components: Sequence[str],
    component_env: dict[str, dict[str, str]] | None = None,
    before_component: Callable[[str], dict[str, str]] | None = None,
    upgrade: bool = False,
    torch_pins: dict[str, str] | None = None,
    optional: Sequence[str] = (),
) -> List[str]:
    """Install each component's requirements; return the optional ones that failed.

    A required component that fails stops bootstrap. An optional one (from
    ``--with-optional``) is reported and skipped, so the server still starts.
    """
    skipped: List[str] = []
    constraints = build_locked_constraints(torch_pins=torch_pins)
    if constraints is not None:
        info(f"Pinning installs to audited lockfile versions via {constraints.name}")
    for component in components:
        if component in optional:
            try:
                _install_component_requirements(
                    venv_python, component, constraints, component_env, before_component, upgrade
                )
            except BootstrapError as exc:
                warn(
                    f"Optional component '{component}' could not be installed ({exc}); continuing without it. "
                    f"Run bootstrap with --with {component} to see the full error."
                )
                skipped.append(component)
            continue
        _install_component_requirements(venv_python, component, constraints, component_env, before_component, upgrade)
    return skipped


def _install_component_requirements(
    venv_python: Path,
    component: str,
    constraints: Any,
    component_env: dict[str, dict[str, str]] | None,
    before_component: Callable[[str], dict[str, str]] | None,
    upgrade: bool,
) -> None:
    dynamic_env: dict[str, str] = {}
    if before_component is not None:
        dynamic_env = before_component(component) or {}
    req_name = COMPONENT_REQUIREMENTS[component]
    req_path = REQUIREMENTS_DIR / req_name
    if not req_path.exists():
        raise BootstrapError(f"Missing requirements file: {req_path}")
    info(f"Installing '{component}' profile from {req_path.relative_to(REPO_ROOT)}...")
    install_overrides = dict((component_env or {}).get(component) or {})
    install_overrides.update(dynamic_env)
    install_env = merge_env(install_overrides)
    if component == "voice":
        # Replace a reused legacy RealtimeSTT 0.x install before pip sees
        # voice.txt's newer scipy/faster-whisper/websocket pins. The
        # server-safe RealtimeSTT wheel is installed separately.
        install_realtimestt_runtime(venv_python)
    verified_pip_install(
        venv_python,
        ["-r", str(req_path)],
        constraints=constraints,
        env=install_env,
        upgrade=upgrade,
    )
    success(f"Installed '{component}' dependencies")


def install_realtimestt_runtime(venv_python: Path) -> None:
    script = REPO_ROOT / "scripts" / "install_realtimestt_runtime.py"
    if not script.exists():
        raise BootstrapError(f"Missing RealtimeSTT runtime installer: {script}")
    info("Installing AutoYou RealtimeSTT runtime without wake-word extras...")
    run_command([str(venv_python), str(script)])


def reconcile_runtime_dependency_drift(
    venv_python: Path,
    components: Sequence[str] = (),
    torch_pins: dict[str, str] | None = None,
) -> None:
    script = REPO_ROOT / "scripts" / "reconcile_python_runtime_env.py"
    if not script.exists():
        return
    constraints = build_locked_constraints(torch_pins=torch_pins)
    command = [str(venv_python), str(script)]
    if constraints is not None:
        command += ["--constraints", str(constraints)]
    if "tuning" in components:
        command.append("--include-tuning")
    info("Reconciling dependency drift in reused virtual environment...")
    run_command(command)


def can_run_privileged() -> bool:
    if os.name == "nt":
        return False
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return True
    sudo = shutil.which("sudo")
    if not sudo:
        return False
    result = subprocess.run([sudo, "-n", "true"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return result.returncode == 0


def maybe_install_voice_system_dependencies() -> None:
    if platform.system() == "Darwin":
        brew = shutil.which("brew")
        if not brew:
            warn("Homebrew not found. AutoYou will try a local PortAudio build for PyAudio.")
            return
        result = subprocess.run([brew, "list", "portaudio"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode == 0:
            success("Homebrew portaudio already installed")
            return
        info("Installing Homebrew portaudio for voice support...")
        subprocess.run([brew, "install", "portaudio"], check=False)
        return

    if platform.system() == "Linux":
        apt_get = shutil.which("apt-get")
        if not apt_get:
            warn("apt-get not found. Install PortAudio development headers manually if PyAudio fails.")
            return
        if not can_run_privileged():
            warn(
                "PortAudio headers were not auto-installed. Run "
                "'sudo apt-get install portaudio19-dev python3-pyaudio' if the local fallback build fails."
            )
            return
        prefix = [] if (hasattr(os, "geteuid") and os.geteuid() == 0) else ["sudo", "-n"]
        info("Installing PortAudio development headers for voice support...")
        subprocess.run(prefix + [apt_get, "update"], check=False)
        subprocess.run(prefix + [apt_get, "install", "-y", "portaudio19-dev", "python3-pyaudio"], check=False)


def pyaudio_import_works(venv_python: Path) -> bool:
    module_name = "pyaudiowpatch" if platform.system() == "Windows" else "pyaudio"
    result = subprocess.run(
        [str(venv_python), "-c", f"import {module_name}"],
        cwd=str(REPO_ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return result.returncode == 0


def system_portaudio_header_available() -> bool:
    candidates = [
        Path("/opt/homebrew/include/portaudio.h"),
        Path("/usr/local/include/portaudio.h"),
        Path("/usr/include/portaudio.h"),
        Path("/usr/local/opt/portaudio/include/portaudio.h"),
    ]
    return any(path.exists() for path in candidates)


def local_portaudio_prefix(venv_python: Path) -> Path:
    configured = os.getenv(AUTOYOU_PORTAUDIO_PREFIX_ENV, "").strip()
    if configured:
        return Path(configured).expanduser()
    return venv_native_dir(venv_python) / "portaudio"


def local_portaudio_ready(prefix: Path) -> bool:
    lib_names = ["libportaudio.dylib"] if platform.system() == "Darwin" else ["libportaudio.so", "libportaudio.a"]
    return (
        (prefix / "include" / "portaudio.h").exists()
        and any((prefix / "lib" / lib_name).exists() for lib_name in lib_names)
    )


def portaudio_build_env(prefix: Path) -> dict[str, str]:
    env = {
        "CFLAGS": f"-I{prefix / 'include'} " + os.environ.get("CFLAGS", ""),
        "CPPFLAGS": f"-I{prefix / 'include'} " + os.environ.get("CPPFLAGS", ""),
        "LDFLAGS": f"-L{prefix / 'lib'} -Wl,-rpath,{prefix / 'lib'} " + os.environ.get("LDFLAGS", ""),
    }
    pkgconfig = prefix / "lib" / "pkgconfig"
    if pkgconfig.exists():
        existing = os.environ.get("PKG_CONFIG_PATH", "")
        env["PKG_CONFIG_PATH"] = str(pkgconfig) if not existing else str(pkgconfig) + os.pathsep + existing
    if platform.system() == "Darwin":
        machine = platform.machine().lower()
        if machine in {"arm64", "x86_64"}:
            env["ARCHFLAGS"] = f"-arch {machine}"
        existing_dyld = os.environ.get("DYLD_LIBRARY_PATH", "")
        env["DYLD_LIBRARY_PATH"] = str(prefix / "lib") if not existing_dyld else str(prefix / "lib") + os.pathsep + existing_dyld
    elif platform.system() == "Linux":
        existing_ld = os.environ.get("LD_LIBRARY_PATH", "")
        env["LD_LIBRARY_PATH"] = str(prefix / "lib") if not existing_ld else str(prefix / "lib") + os.pathsep + existing_ld
    return {key: value.strip() for key, value in env.items() if value.strip()}


def ensure_local_portaudio(venv_python: Path) -> dict[str, str]:
    system = platform.system()
    if system not in {"Darwin", "Linux"}:
        warn("Automatic PortAudio fallback is only supported on macOS and Linux.")
        return {}

    prefix = local_portaudio_prefix(venv_python)
    if local_portaudio_ready(prefix):
        success(f"Using local PortAudio at {prefix}")
        return portaudio_build_env(prefix)

    make = shutil.which("make")
    compiler = shutil.which(os.environ.get("CC", "")) if os.environ.get("CC") else None
    compiler = compiler or shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if not make or not compiler:
        warn(
            "Cannot build local PortAudio because a C compiler and make are required. "
            "Install Xcode Command Line Tools on macOS or build-essential on Linux if PyAudio fails."
        )
        return {}

    native_dir = venv_native_dir(venv_python)
    src_root = native_dir / "src"
    archive = src_root / f"portaudio-v{PORTAUDIO_VERSION}.tar.gz"
    source_dir = src_root / f"portaudio-{PORTAUDIO_VERSION}"
    if not source_dir.exists():
        info(f"Downloading PortAudio {PORTAUDIO_VERSION} for local PyAudio build...")
        download_file(PORTAUDIO_SOURCE_URL, archive, cafile=venv_certifi_cafile(venv_python))
        if PORTAUDIO_SHA256:
            verify_sha256(archive, PORTAUDIO_SHA256, label=f"PortAudio {PORTAUDIO_VERSION}")
        else:
            warn(
                "PortAudio tarball used without integrity verification because "
                "AUTOYOU_PORTAUDIO_SHA256=none."
            )
        safe_extract_tar(archive, src_root)

    configure = source_dir / "configure"
    if not configure.exists():
        raise BootstrapError(f"PortAudio configure script not found at {configure}")

    info(f"Building local PortAudio under {prefix}...")
    run_command(["make", "clean"], cwd=source_dir, check=False, quiet=True)
    configure_cmd = [str(configure), f"--prefix={prefix}"]
    if system == "Darwin":
        configure_cmd.append("--disable-mac-universal")
    build_env = merge_env()
    run_command(configure_cmd, cwd=source_dir, env=build_env)

    make_cflags = ""
    makefile = source_dir / "Makefile"
    if makefile.exists():
        for line in makefile.read_text(errors="ignore").splitlines():
            if line.startswith("CFLAGS = "):
                make_cflags = line.split(" = ", 1)[1].replace("-Werror", "-Wno-error")
                break
    jobs = str(max(1, min(os.cpu_count() or 2, 4)))
    make_cmd = ["make", f"-j{jobs}"]
    if make_cflags:
        make_cmd.append(f"CFLAGS={make_cflags}")
    run_command(make_cmd, cwd=source_dir, env=build_env)
    run_command(["make", "install"], cwd=source_dir, env=build_env)

    mac_header = source_dir / "include" / "pa_mac_core.h"
    if system == "Darwin" and mac_header.exists():
        shutil.copy2(mac_header, prefix / "include" / "pa_mac_core.h")

    if not local_portaudio_ready(prefix):
        raise BootstrapError(f"Local PortAudio build did not produce expected files under {prefix}")

    success(f"Installed local PortAudio at {prefix}")
    return portaudio_build_env(prefix)


def ensure_voice_native_dependencies(venv_python: Path) -> dict[str, str]:
    """Return env overrides needed to build the platform audio binding, if any."""
    if pyaudio_import_works(venv_python):
        return {}
    if system_portaudio_header_available():
        return {}
    return ensure_local_portaudio(venv_python)


def playwright_package_installed(venv_python: Path) -> bool:
    result = subprocess.run(
        [str(venv_python), "-c", "import playwright"],
        cwd=str(REPO_ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return result.returncode == 0


def playwright_browser_install_needed(venv_python: Path, browser: str) -> bool:
    browser_name = str(browser or "").strip().lower()
    if browser_name not in {"chromium", "firefox", "webkit"}:
        return False
    if not playwright_package_installed(venv_python):
        return False

    probe_code = textwrap.dedent(
        """\
        from pathlib import Path
        import sys
        from playwright.sync_api import sync_playwright

        browser_name = sys.argv[1]
        with sync_playwright() as playwright:
            browser_types = {
                "chromium": playwright.chromium,
                "firefox": playwright.firefox,
                "webkit": playwright.webkit,
            }
            executable = Path(browser_types[browser_name].executable_path)
            print(executable)
            raise SystemExit(0 if executable.exists() else 1)
        """
    )
    result = subprocess.run(
        [str(venv_python), "-c", probe_code, browser_name],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        return False

    detail = next(
        (
            line.strip()
            for line in ((result.stdout or "") + "\n" + (result.stderr or "")).splitlines()
            if line.strip()
        ),
        "",
    )
    if detail:
        warn(f"Playwright {browser_name} runtime is missing or invalid: {detail}")
    return True


def install_playwright_browsers(venv_python: Path, browsers: Sequence[str]) -> None:
    if not browsers:
        return
    info(f"Installing Playwright browsers: {', '.join(browsers)}")
    result = subprocess.run(
        [str(venv_python), "-m", "playwright", "install", *browsers],
        cwd=str(REPO_ROOT),
        check=False,
    )
    if result.returncode == 0:
        success("Playwright browsers installed")
    else:
        warn("Playwright browser installation failed. You can rerun it later with 'python -m playwright install'.")


def resolve_npm_executable(is_windows: bool | None = None) -> str | None:
    return resolve_executable("npm", is_windows=is_windows, windows_suffixes=WINDOWS_NPM_SUFFIXES)


def executable_version(executable: str, flag: str = "--version") -> tuple[int, ...]:
    try:
        version = subprocess.check_output([executable, flag], text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.SubprocessError):
        return (0, 0, 0)
    normalized = version.lstrip("v")
    try:
        return tuple(int(part) for part in normalized.split("."))
    except Exception:
        return (0, 0, 0)


def node_platform_tag() -> str | None:
    system = platform.system()
    machine = platform.machine().lower()
    if machine in {"x86_64", "amd64"}:
        arch = "x64"
    elif machine in {"arm64", "aarch64"}:
        arch = "arm64"
    else:
        return None

    if system == "Darwin":
        return f"darwin-{arch}"
    if system == "Linux":
        return f"linux-{arch}"
    if system == "Windows":
        return f"win-{arch}"
    return None


def portable_node_paths(venv_python: Path) -> tuple[Path, Path] | None:
    version = os.getenv(AUTOYOU_BOOTSTRAP_NODE_VERSION_ENV, DEFAULT_PORTABLE_NODE_VERSION).strip().lstrip("v")
    tag = node_platform_tag()
    if not version or not tag:
        return None
    root = venv_native_dir(venv_python) / "node" / f"node-v{version}-{tag}"
    if platform.system() == "Windows":
        return root / "node.exe", root / "npm.cmd"
    return root / "bin" / "node", root / "bin" / "npm"


def ensure_portable_node_runtime(venv_python: Path) -> tuple[str, str] | None:
    if str(os.getenv(AUTOYOU_SKIP_PORTABLE_NODE_ENV, "")).strip().lower() in {"1", "true", "yes", "on"}:
        warn(f"Skipping portable Node.js because {AUTOYOU_SKIP_PORTABLE_NODE_ENV} is set.")
        return None

    version = os.getenv(AUTOYOU_BOOTSTRAP_NODE_VERSION_ENV, DEFAULT_PORTABLE_NODE_VERSION).strip().lstrip("v")
    tag = node_platform_tag()
    paths = portable_node_paths(venv_python)
    if not version or not tag or paths is None:
        warn("Automatic portable Node.js install is not supported for this platform.")
        return None

    node_path, npm_path = paths
    if node_path.exists() and npm_path.exists() and executable_version(str(node_path)) >= MIN_NODE_VERSION:
        success(f"Using portable Node.js at {node_path}")
        return str(node_path), str(npm_path)

    extension = "zip" if platform.system() == "Windows" else "tar.xz"
    archive_name = f"node-v{version}-{tag}.{extension}"
    url = f"https://nodejs.org/dist/v{version}/{archive_name}"
    node_dir = venv_native_dir(venv_python) / "node"
    archive = node_dir / "downloads" / archive_name
    extract_root = node_dir / ".extract"
    target_root = node_dir / f"node-v{version}-{tag}"

    info(f"Downloading portable Node.js v{version} for {tag}...")
    node_cafile = venv_certifi_cafile(venv_python)
    download_file(url, archive, cafile=node_cafile)
    # Supply-chain integrity: verify the archive against nodejs.org's official
    # SHASUMS256.txt before extracting and executing the runtime. A mismatch
    # aborts the install rather than running a tampered Node binary.
    expected_node_sha = node_expected_sha256(version, archive_name, cafile=node_cafile)
    if expected_node_sha:
        verify_sha256(archive, expected_node_sha, label=f"Node.js {archive_name}")
    elif str(os.environ.get("AUTOYOU_ALLOW_UNVERIFIED_NODE", "")).strip().lower() in {"1", "true", "yes", "on"}:
        warn(
            "Proceeding without a verified Node.js checksum because "
            "AUTOYOU_ALLOW_UNVERIFIED_NODE is set."
        )
    else:
        archive.unlink(missing_ok=True)
        raise BootstrapError(
            "Could not verify the Node.js download: nodejs.org's SHASUMS256.txt was "
            "unavailable, so the archive was discarded instead of run. Retry when the "
            "network is back, install Node.js 22.12+ yourself, or set "
            "AUTOYOU_ALLOW_UNVERIFIED_NODE=1 to accept an unverified download."
        )
    shutil.rmtree(extract_root, ignore_errors=True)
    extract_root.mkdir(parents=True, exist_ok=True)
    if extension == "zip":
        safe_extract_zip(archive, extract_root)
    else:
        safe_extract_tar(archive, extract_root)

    extracted = extract_root / f"node-v{version}-{tag}"
    if not extracted.exists():
        candidates = [path for path in extract_root.iterdir() if path.is_dir()]
        if len(candidates) == 1:
            extracted = candidates[0]
    if not extracted.exists():
        raise BootstrapError(f"Downloaded Node.js archive did not contain the expected folder: {archive_name}")

    shutil.rmtree(target_root, ignore_errors=True)
    shutil.move(str(extracted), str(target_root))
    shutil.rmtree(extract_root, ignore_errors=True)

    node_path, npm_path = portable_node_paths(venv_python) or (Path(), Path())
    if not node_path.exists() or not npm_path.exists():
        raise BootstrapError(f"Portable Node.js install is missing node or npm under {target_root}")
    if os.name != "nt":
        try:
            node_path.chmod(0o755)
            npm_path.chmod(0o755)
        except OSError:
            pass
    if executable_version(str(node_path)) < MIN_NODE_VERSION:
        raise BootstrapError(f"Portable Node.js at {node_path} is older than Node.js 22.12.0")

    success(f"Installed portable Node.js v{version} at {target_root}")
    return str(node_path), str(npm_path)


def resolve_docker_executable(is_windows: bool | None = None) -> str | None:
    return resolve_executable("docker", is_windows=is_windows)


def docker_install_guidance(system: str | None = None) -> list[str]:
    system = system or platform.system()
    if system == "Darwin":
        return [
            "Install Docker Desktop, then launch it once so the daemon starts.",
            "With Homebrew: brew install --cask docker",
            f"To let this bootstrapper try Homebrew automatically, rerun with {AUTOYOU_BOOTSTRAP_INSTALL_DOCKER_ENV}=1.",
        ]
    if system == "Linux":
        return [
            "Install Docker Engine with your distro package manager, then start the daemon.",
            "Debian/Ubuntu example: sudo apt-get update && sudo apt-get install -y docker.io",
            "Then start it: sudo systemctl enable --now docker",
            f"To let this bootstrapper try a known package manager automatically, rerun with {AUTOYOU_BOOTSTRAP_INSTALL_DOCKER_ENV}=1.",
        ]
    if system == "Windows":
        return [
            "Install Docker Desktop, then launch it once so the daemon starts.",
            "With winget: winget install --id Docker.DockerDesktop --source winget",
            f"To let this bootstrapper try winget automatically, rerun with {AUTOYOU_BOOTSTRAP_INSTALL_DOCKER_ENV}=1.",
        ]
    return [
        "Install Docker for this platform and start the daemon.",
        f"Set {AUTOYOU_BOOTSTRAP_INSTALL_DOCKER_ENV}=1 only if you have added platform support to the bootstrapper.",
    ]


def print_docker_install_guidance() -> None:
    for line in docker_install_guidance():
        info(line)


def try_install_docker() -> bool:
    """Try an opt-in Docker install with a local package manager.

    Docker Desktop and Docker Engine installs can require admin privileges,
    GUI startup, reboots, or license acceptance depending on the platform, so
    the bootstrapper only attempts them when explicitly requested.
    """
    if not env_flag(AUTOYOU_BOOTSTRAP_INSTALL_DOCKER_ENV):
        print_docker_install_guidance()
        return False

    system = platform.system()
    if system == "Darwin":
        brew = shutil.which("brew")
        if not brew:
            warn("Automatic Docker install requested, but Homebrew was not found.")
            print_docker_install_guidance()
            return False
        info("Installing Docker Desktop with Homebrew cask...")
        result = run_command([brew, "install", "--cask", "docker"], check=False)
        if result.returncode == 0:
            success("Docker Desktop installed. Launch Docker Desktop once so the daemon starts.")
            return True
        warn("Homebrew could not install Docker Desktop.")
        print_docker_install_guidance()
        return False

    if system == "Linux":
        sudo = shutil.which("sudo")
        if not sudo:
            warn("Automatic Docker install requested, but sudo was not found.")
            print_docker_install_guidance()
            return False
        installers: list[tuple[str, list[str]]] = []
        if shutil.which("apt-get"):
            installers.append(("apt-get", [sudo, "-n", "apt-get", "update"]))
            installers.append(("apt-get", [sudo, "-n", "apt-get", "install", "-y", "docker.io"]))
        elif shutil.which("dnf"):
            installers.append(("dnf", [sudo, "-n", "dnf", "install", "-y", "docker"]))
        elif shutil.which("yum"):
            installers.append(("yum", [sudo, "-n", "yum", "install", "-y", "docker"]))
        elif shutil.which("pacman"):
            installers.append(("pacman", [sudo, "-n", "pacman", "-S", "--noconfirm", "docker"]))
        if not installers:
            warn("Automatic Docker install requested, but no supported Linux package manager was found.")
            print_docker_install_guidance()
            return False
        for label, command in installers:
            info(f"Installing Docker with {label}...")
            if run_command(command, check=False).returncode != 0:
                warn(f"Automatic Docker install step failed: {' '.join(command)}")
                print_docker_install_guidance()
                return False
        systemctl = shutil.which("systemctl")
        if systemctl:
            run_command([sudo, "-n", systemctl, "enable", "--now", "docker"], check=False)
        success("Docker package installed. If Signal remains unavailable, start the Docker daemon and rerun bootstrap.")
        return True

    if system == "Windows":
        winget = shutil.which("winget")
        if not winget:
            warn("Automatic Docker install requested, but winget was not found.")
            print_docker_install_guidance()
            return False
        info("Installing Docker Desktop with winget...")
        result = run_command(
            [
                winget,
                "install",
                "--id",
                "Docker.DockerDesktop",
                "--source",
                "winget",
                "--accept-package-agreements",
                "--accept-source-agreements",
            ],
            check=False,
        )
        if result.returncode == 0:
            success("Docker Desktop installed. Launch Docker Desktop once so the daemon starts.")
            return True
        warn("winget could not install Docker Desktop.")
        print_docker_install_guidance()
        return False

    warn(f"Automatic Docker install is not supported on {system or 'this platform'}.")
    print_docker_install_guidance()
    return False


def check_node_and_install_packages(venv_python: Path) -> None:
    node = resolve_executable("node")
    npm = resolve_npm_executable()
    node_version = executable_version(node) if node else (0, 0, 0)
    if not node or not npm or node_version < MIN_NODE_VERSION:
        if node and node_version < MIN_NODE_VERSION:
            warn("Node.js 22.12.0 or newer is required for WhatsApp and Tunnelmole.")
        elif node and not npm:
            warn("Node.js was found, but npm was not available. Installing portable Node.js for WhatsApp.")
        try:
            portable = ensure_portable_node_runtime(venv_python)
        except BootstrapError as exc:
            # The download was refused (unverifiable or tampered), never run.
            # Node only serves optional features, so the server still starts.
            warn(str(exc))
            portable = None
        if portable:
            node, npm = portable
        else:
            warn("Node.js 22.12.0+ not found. WhatsApp setup will stay disabled until Node is installed.")
            return

    try:
        version = subprocess.check_output([node, "--version"], text=True).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        warn(f"Node.js command exists but could not be queried: {exc}")
        return
    success(f"Node.js {version} detected")

    # The POSIX npm launcher is a symlink to npm-cli.js whose shebang is
    # "#!/usr/bin/env node", so npm resolves node via PATH. When we fell back to
    # a portable Node (or the system node is too old) the right interpreter is
    # not necessarily first on PATH, so pin node's own directory ahead of it.
    # On Windows npm.cmd already references node.exe relatively, so this is a
    # harmless no-op there.
    npm_env_overrides = {
        "PATH": str(Path(node).parent) + os.pathsep + os.environ.get("PATH", ""),
        # The tunnelmole package phones home from its install script and CLI.
        "TUNNELMOLE_TELEMETRY": "0",
    }
    skip_browser_download = bool(
        os.getenv("PUPPETEER_EXECUTABLE_PATH") or find_existing_playwright_chromium() is not None
    )
    if skip_browser_download:
        npm_env_overrides["PUPPETEER_SKIP_DOWNLOAD"] = "1"
    npm_env = merge_env(npm_env_overrides)

    install_locked_node_dependencies(
        npm,
        node,
        REPO_ROOT / "node" / "whatsapp",
        env=npm_env,
        # Puppeteer's browser download is the one install script this tree
        # needs; it runs only when no browser is available already.
        allowed_install_scripts=() if skip_browser_download else (("puppeteer", "install.mjs"),),
    )
    # The public tunnel runs this lockfile-pinned npm client through Node rather
    # than the unsigned tmole download. Its only install script is telemetry.
    install_locked_node_dependencies(npm, node, REPO_ROOT / "node" / "tunnelmole", env=npm_env)


NODE_LOCK_STAMP_NAME = ".autoyou-lock.sha256"


def node_lock_fingerprint(folder: Path, node: str) -> str:
    """Identify the dependency set a ``node_modules`` tree was installed from."""
    digest = hashlib.sha256((folder / "package-lock.json").read_bytes())
    try:
        node_version = subprocess.check_output([node, "--version"], text=True).strip()
    except (OSError, subprocess.SubprocessError):
        node_version = "unknown"
    digest.update(node_version.encode("utf-8"))
    return digest.hexdigest()


def install_locked_node_dependencies(
    npm: str,
    node: str,
    folder: Path,
    *,
    env: dict[str, str],
    allowed_install_scripts: Sequence[tuple[str, str]] = (),
) -> bool:
    """Install exactly what ``package-lock.json`` pins, without install scripts.

    ``npm ci`` checks every tarball against the lockfile's integrity hashes.
    Install scripts are skipped (``--ignore-scripts``) so a compromised
    dependency cannot run code at install time; the few that are needed are
    named in ``allowed_install_scripts`` and run explicitly. There is no
    fallback to ``npm install``: that would rewrite the lockfile from whatever
    the registry serves now, which is the drift the lockfile exists to prevent.
    A tree already installed from the same lockfile and Node is left alone.
    """
    package_json = folder / "package.json"
    if not package_json.exists():
        return False
    label = folder.relative_to(REPO_ROOT).as_posix() if folder.is_relative_to(REPO_ROOT) else str(folder)
    if not (folder / "package-lock.json").exists():
        warn(
            f"{label} has no package-lock.json; refusing an unpinned npm install. "
            "Restore the lockfile from the repository."
        )
        return False
    stamp = folder / "node_modules" / NODE_LOCK_STAMP_NAME
    fingerprint = node_lock_fingerprint(folder, node)
    if stamp.is_file() and stamp.read_text(encoding="utf-8").strip() == fingerprint:
        success(f"Node dependencies for {label} already match package-lock.json")
        return True

    info(f"Installing Node dependencies in {label} (npm ci, lockfile-pinned, install scripts off)...")
    cwd = str(normalize_local_path(folder))
    try:
        result = subprocess.run(
            [npm, "ci", "--ignore-scripts", "--silent", "--no-fund", "--no-audit"],
            cwd=cwd,
            env=env,
            check=False,
        )
    except OSError as exc:
        warn(f"Unable to run npm for {label}: {exc}. Rerun with '--skip-node' to skip Node setup.")
        return False
    if result.returncode != 0:
        warn(
            f"npm ci failed for {label}. Its package-lock.json may not match package.json; "
            "update the lockfile in the repository rather than installing unpinned packages."
        )
        return False

    for package, script in allowed_install_scripts:
        script_path = folder / "node_modules" / package / script
        if not script_path.is_file():
            continue
        info(f"Running the {package} install step for {label}...")
        try:
            subprocess.run([node, str(script_path)], cwd=cwd, env=env, check=False)
        except OSError as exc:
            warn(f"{package} install step failed for {label}: {exc}")

    try:
        stamp.write_text(fingerprint + "\n", encoding="utf-8")
    except OSError:
        pass
    success(f"Installed Node dependencies for {label}")
    return True


def check_docker() -> None:
    docker = resolve_docker_executable()
    if not docker:
        warn("Docker not found. Signal integration will remain unavailable until Docker is installed.")
        try_install_docker()
        return
    try:
        version = subprocess.run([docker, "--version"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        warn(f"Docker command exists but could not be queried: {exc}")
        return
    if version.returncode != 0:
        warn("Docker command exists but could not be queried.")
        return
    info("Checking Docker daemon status...")
    try:
        result = subprocess.run(
            [docker, "info"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
    except subprocess.TimeoutExpired:
        warn("Docker daemon status check timed out. Signal will stay disabled until Docker responds.")
        return
    except OSError as exc:
        warn(f"Docker command exists but could not query the daemon: {exc}")
        return
    if result.returncode == 0:
        success("Docker daemon is running")
    else:
        warn("Docker is installed but the daemon is not running. Signal will stay disabled until Docker starts.")


def port_in_use(host: str, port: int) -> bool:
    probe_host = _shutdown_request_host(host)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex((probe_host, port)) == 0


def find_busy_ports(host: str, ports: Iterable[tuple[str, int]]) -> List[tuple[str, int]]:
    busy: List[tuple[str, int]] = []
    for label, port in ports:
        if port_in_use(host, port):
            busy.append((label, port))
    return busy


def warn_on_ports(host: str, ports: Iterable[tuple[str, int]]) -> List[tuple[str, int]]:
    busy = find_busy_ports(host, ports)
    for label, port in busy:
        warn(f"{label} port {port} is already in use on {host}")
    return busy


def autoyou_admin_is_reachable(host: str, port: int) -> bool:
    probe_host = _shutdown_request_host(host)
    for path in ("/api/status", "/api/v1/status"):
        request = Request(f"http://{probe_host}:{port}{path}", headers={"User-Agent": "AutoYou-Bootstrap"})
        try:
            with urlopen(request, timeout=2) as response:
                if 200 <= getattr(response, "status", 0) < 300:
                    return True
        except Exception:
            continue
    return False


def handle_port_conflicts(host: str, admin_port: int, busy_ports: Sequence[tuple[str, int]]) -> int:
    labels = ", ".join(f"{label}={port}" for label, port in busy_ports)
    if str(os.getenv(TEST_RUNTIME_ROOT_ENV, "")).strip():
        err(
            "Cannot start AutoYou test runtime because requested ports are already in use: "
            f"{labels}. Refusing to reuse an existing AutoYou process while {TEST_RUNTIME_ROOT_ENV} is set."
        )
        return 1
    if autoyou_admin_is_reachable(host, admin_port):
        warn("AutoYou already appears to be running on the requested admin port. Refusing to start a second instance.")
        info(f"Open the existing Admin UI at: http://{host}:{admin_port}/")
        return 0

    err(
        "Cannot start AutoYou because the requested ports are already in use: "
        f"{labels}. Stop the conflicting process or choose different ports."
    )
    return 1


def ollama_is_reachable() -> bool:
    request = Request("http://127.0.0.1:11434/api/tags", headers={"User-Agent": "AutoYou-Bootstrap"})
    try:
        with urlopen(request, timeout=2):
            return True
    except Exception:
        return False


def preseed_tunnelmole(venv_python: Path) -> None:
    """Check pairing dependencies after Node setup, without downloading a fallback."""
    seed_script = REPO_ROOT / "scripts" / "download_tunnelmole.py"
    if not seed_script.is_file():
        warn("scripts/download_tunnelmole.py not found - pairing runtime was not checked.")
        return

    info("Checking Tunnelmole runtime for /pair pairing support...")
    try:
        result = subprocess.run(
            [str(venv_python), str(seed_script), "--check-runtime"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if result.returncode == 0:
            output = result.stdout.strip()
            if output.startswith("[OK] "):
                output = output[len("[OK] "):]
            if output:
                success(output)
            else:
                success("Tunnelmole pairing runtime is available.")
        else:
            stderr = (result.stderr or "").strip()
            warn(
                f"Tunnelmole pairing runtime is unavailable (check exited {result.returncode}). "
                f"Server setup will continue; public /pair needs the Node.js client or a trusted tmole.\n  {stderr}"
            )
    except subprocess.TimeoutExpired:
        warn("Tunnelmole runtime check timed out; pairing availability was not verified.")
    except Exception as exc:
        warn(f"Tunnelmole runtime check failed: {exc}. Pairing availability was not verified.")


# Ollama server settings used when bootstrap starts Ollama itself. Flash
# attention lets Ollama keep the context cache in 8 bits, which roughly halves
# the memory each token of context takes. A value the user already set is kept.
OLLAMA_SERVE_DEFAULTS = {"OLLAMA_FLASH_ATTENTION": "1", "OLLAMA_KV_CACHE_TYPE": "q8_0"}
DEFAULT_OLLAMA_MODEL = "qwen3.5:4b"


def ollama_installed_models() -> Optional[List[str]]:
    request = Request("http://127.0.0.1:11434/api/tags", headers={"User-Agent": "AutoYou-Bootstrap"})
    try:
        with urlopen(request, timeout=5) as response:
            data = json.loads(response.read() or b"{}")
    except Exception:
        return None
    return [str(item.get("name") or item.get("model") or "") for item in data.get("models") or []]


def ensure_default_ollama_model(ollama: Optional[str], pull: bool) -> None:
    """Download the default model when asked to; otherwise say how only if no model is installed.

    With any chat model installed AutoYou uses it in place of a missing default
    (shared.ollama_model_resolver), so there is nothing to recommend.
    """
    model = str(os.environ.get("OLLAMA_MODEL") or DEFAULT_OLLAMA_MODEL).strip()
    installed = ollama_installed_models()
    if installed is None or not model:
        return
    tagged = model if ":" in model else f"{model}:latest"
    if any(name in {model, tagged} for name in installed):
        return
    if pull and ollama:
        info(f"Downloading the default Ollama model {model} (several GB)...")
        try:
            run_command([ollama, "pull", model])
            success(f"Downloaded {model}")
        except BootstrapError as exc:
            warn(f"Could not download {model}: {exc}")
        return
    chat_models = [name for name in installed if name and "embed" not in name.lower()]
    if chat_models:
        info(f"Using installed Ollama model {chat_models[0]} (the default {model} is not installed).")
        return
    info(
        f"Ollama has no model yet. The admin page offers to download {model}; or run "
        f"'ollama pull {model}', or bootstrap with --pull-default-model."
    )


def suggest_ollama_memory_settings() -> None:
    """For an Ollama that bootstrap did not start, say how to get the smaller context cache."""
    if all(os.environ.get(key) for key in OLLAMA_SERVE_DEFAULTS):
        return
    hint = (
        "Tip: give Ollama OLLAMA_FLASH_ATTENTION=1 and OLLAMA_KV_CACHE_TYPE=q8_0, then restart it, to roughly "
        "halve the memory a context window takes."
    )
    if platform.system() == "Darwin":
        hint += " For the Ollama app: launchctl setenv OLLAMA_FLASH_ATTENTION 1; launchctl setenv OLLAMA_KV_CACHE_TYPE q8_0."
    info(hint)


def start_ollama_if_possible(pull_default_model: bool = False) -> None:
    ollama = resolve_executable("ollama")
    if ollama_is_reachable():
        success("Ollama is already reachable at http://127.0.0.1:11434")
        suggest_ollama_memory_settings()
        ensure_default_ollama_model(ollama, pull_default_model)
        return

    if not ollama:
        warn("Ollama is not installed. Install it from https://ollama.com/download if you want local models.")
        return

    system = platform.system()
    try:
        if system == "Darwin" and Path("/Applications/Ollama.app").exists():
            info("Launching Ollama.app...")
            subprocess.run(["open", "-a", "Ollama"], check=False)
            suggest_ollama_memory_settings()
        else:
            env = os.environ.copy()
            for key, value in OLLAMA_SERVE_DEFAULTS.items():
                env.setdefault(key, value)
                # The server reads these to size the context window to the GPU.
                os.environ.setdefault(key, value)
            log_path = REPO_ROOT / "logs" / "ollama.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            info(f"Starting 'ollama serve' in the background (8-bit context cache; log: {log_path})...")
            kwargs: dict[str, object] = {"stderr": subprocess.STDOUT, "env": env}
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            else:
                kwargs["start_new_session"] = True
            with open(log_path, "ab") as log_handle:
                subprocess.Popen([ollama, "serve"], cwd=str(REPO_ROOT), stdout=log_handle, **kwargs)
    except OSError as exc:
        warn(f"Ollama command exists but could not be launched: {exc}")
        return

    time.sleep(3)
    if ollama_is_reachable():
        success("Ollama responded after startup")
        ensure_default_ollama_model(ollama, pull_default_model)
    else:
        warn("Ollama was launched but is not responding yet. Open the app or run 'ollama serve' manually if needed.")


def print_profile_summary(profile: str, components: Sequence[str]) -> None:
    print()
    info(f"AutoYou v{get_version()} bootstrap profile: {profile}")
    for component in components:
        description = COMPONENT_DESCRIPTIONS.get(component, "")
        print(f"  - {component}: {description}")
    print()


def build_server_env(
    *,
    service: str,
    admin_port: int,
    ai_agent_port: int,
    auth_port: int,
    lib_port: int,
    lib_auth_port: int,
    server_password: str,
    lib_password: str,
    lib_admin_password: str,
    software_updates_enabled: bool = True,
    lite_source: str = "",
) -> dict[str, str]:
    env = os.environ.copy()
    clear_test_runtime_state_overrides(env)
    if not software_updates_enabled:
        env["AUTOYOU_SOFTWARE_UPDATES_ENABLED"] = "0"
    if service == "autoyou-lite":
        # The installed autoyou-lite package unless a source directory is named.
        if lite_source:
            existing_pythonpath = str(env.get("PYTHONPATH", "")).strip()
            env["PYTHONPATH"] = (
                str(lite_source)
                if not existing_pythonpath
                else str(lite_source) + os.pathsep + existing_pythonpath
            )
        env["AUTOYOU_LITE_PORT"] = str(lib_port)
        env["AUTOYOU_LITE_AUTH_PORT"] = str(lib_auth_port)
        if lib_password:
            env["AUTOYOU_LITE_PASSWORD"] = lib_password
            env.setdefault("AUTOYOU_PASSWORD", lib_password)
        if lib_admin_password:
            env["AUTOYOU_LITE_ADMIN_PASSWORD"] = lib_admin_password
    else:
        env["ADMIN_UI_PORT"] = str(admin_port)
        env["AI_AGENT_SERVER_PORT"] = str(ai_agent_port)
        env["AUTH_SERVER_PORT"] = str(auth_port)
        env.setdefault("AI_AGENT_SERVER_HOST", "127.0.0.1")
        # The server is commonly started by a service or scheduled launcher.
        # Browser-backed internet work must therefore be headless by default.
        # Operators can still opt into a visible browser explicitly through
        # any of the internet-browser aliases. Do not add the canonical
        # default when an alias is already configured, or the newly-added
        # canonical value would take precedence over an alias such as
        # AUTOYOU_INTERNET_BROWSER_HEADLESS=0 in internet_tool.py.
        browser_headless_env_vars = (
            "INTERNET_AGENT_BROWSER_HEADLESS",
            "AUTOYOU_INTERNET_BROWSER_HEADLESS",
            "AUTOYOU_BROWSER_HEADLESS",
        )
        if not any(str(env.get(name) or "").strip() for name in browser_headless_env_vars):
            env["INTERNET_AGENT_BROWSER_HEADLESS"] = "1"
        if server_password:
            env["AUTOYOU_SERVER_PASSWORD"] = server_password
    return env


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Create/update the AutoYou environment and launch AutoYou or autoyou_lite.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent(
            """\
            Profiles:
              base/cloud     Minimal cloud-first runtime.
              local          Base runtime plus local Ollama helpers.
              recommended    Base + local LLM + messaging + Bluetooth Pair helpers.
              full           Recommended + voice + browser-backed internet tooling.
              training-full  Full runtime plus local fine-tuning dependencies.

            Examples:
              python scripts/bootstrap_autoyou.py --profile base
              python scripts/bootstrap_autoyou.py --profile binary-default
              python scripts/bootstrap_autoyou.py --profile full --with tuning
              python scripts/bootstrap_autoyou.py --profile training-full
              python scripts/bootstrap_autoyou.py --profile recommended --install-only

            PyTorch for Fine Tuning (profiles with the tuning component):
              The GPU is detected and torch comes from its vendor's index: PyTorch's
              CUDA wheels for NVIDIA, AMD's ROCm wheels for AMD, PyPI (MPS) on macOS.
              An installed CUDA or ROCm build is never replaced by a CPU wheel.
              AUTOYOU_TORCH_BACKEND=auto|cpu|cuda|cu126|cu130|cu132|rocm|default
              AUTOYOU_TORCH_ROCM_ARCH=gfx1151   AMD gfx target when it cannot be detected
            """
        ),
    )
    parser.add_argument(
        "--version",
        "-V",
        action="version",
        version=f"AutoYou {get_version()}",
        help="Show AutoYou build version and exit.",
    )
    parser.add_argument(
        "--upgrade",
        "-U",
        action="store_true",
        help="Upgrade installed Python packages to the latest matching versions.",
    )
    parser.add_argument("--profile", default="recommended", choices=sorted(PROFILE_COMPONENTS))
    parser.add_argument("--with", dest="with_components", action="append", default=[], metavar="COMPONENTS")
    parser.add_argument("--without", dest="without_components", action="append", default=[], metavar="COMPONENTS")
    parser.add_argument(
        "--with-optional",
        dest="optional_components",
        action="append",
        default=[],
        metavar="COMPONENTS",
        help="Install these components when possible; if one fails, setup continues without it.",
    )
    parser.add_argument(
        "--pull-default-model",
        action="store_true",
        help="Download the default Ollama model when it is not installed (several GB).",
    )
    parser.add_argument("--skip-install", action="store_true", help="Reuse the existing environment without pip installs.")
    parser.add_argument("--install-only", action="store_true", help="Prepare the environment, then exit without starting the server.")
    parser.add_argument("--skip-playwright", action="store_true", help="Do not install Playwright browsers.")
    parser.add_argument("--skip-node", action="store_true", help="Skip Node.js checks and npm installs.")
    parser.add_argument("--skip-docker", action="store_true", help="Skip Docker checks.")
    parser.add_argument("--skip-ollama", action="store_true", help="Skip local Ollama checks/startup.")
    parser.add_argument("--skip-tunnelmole", action="store_true", help="Skip checking the pairing runtime; the installed Node.js client or trusted tmole can still be used.")
    parser.add_argument("--no-software-updates", action="store_true", help="Disable all AutoYou software update requests for this launch.")
    parser.add_argument("--playwright-browsers", default="chromium", help="Comma-separated browsers to install when the internet profile is active.")
    parser.add_argument("--service", default="autoyou", choices=["autoyou", "autoyou-lite"], help="Choose which server to start after bootstrap.")
    parser.add_argument("--admin-port", type=int, default=8001)
    parser.add_argument("--ai-agent-port", type=int, default=8081)
    parser.add_argument("--auth-port", type=int, default=8002)
    parser.add_argument("--lib-port", type=int, default=8099, help="autoyou_lite HTTP/admin port.")
    parser.add_argument("--lib-auth-port", type=int, default=8098, help="autoyou_lite public auth/signaling port exposed by tunnelmole.")
    parser.add_argument("--server-password", default="", help="Optional main AutoYou server password used for first-run config creation or encrypted-config unlock.")
    parser.add_argument("--lib-password", default="", help="Optional autoyou_lite pairing/config password used to unlock the saved encrypted config on startup.")
    parser.add_argument("--lib-admin-password", default="", help="Optional autoyou_lite admin password override.")
    parser.add_argument(
        "--lite-source",
        default=os.getenv("AUTOYOU_LITE_SOURCE", ""),
        help="Directory containing an autoyou_lite package to run instead of the installed autoyou-lite package.",
    )
    parser.add_argument("--host", default=os.getenv("AUTOYOU_BIND_HOST", "127.0.0.1"))
    parser.add_argument("--python", dest="python_executable", default=sys.executable, help="System Python used to create .venv when needed.")
    parser.add_argument(
        "--secure-desktop",
        dest="secure_desktop",
        choices=("install", "uninstall", "status", "service", "helper"),
        default=None,
        help=(
            "Windows only: install, uninstall or check the helper that lets Remote Desktop type on the "
            "lock screen. Run install from an Administrator prompt after the environment is prepared."
        ),
    )
    args = parser.parse_args(list(argv))
    if args.lite_source:
        lite_source = Path(args.lite_source).expanduser().resolve()
        if not (lite_source / "autoyou_lite" / "server.py").is_file():
            parser.error(f"--lite-source has no autoyou_lite package: {lite_source}")
        args.lite_source = str(lite_source)
    return args


def secure_desktop_args(argv: Sequence[str]) -> list[str] | None:
    """The ``--secure-desktop`` sub-command and the arguments after it, or None."""
    for index, arg in enumerate(argv):
        if arg == "--secure-desktop":
            return [str(item) for item in argv[index + 1:]]
        if str(arg).startswith("--secure-desktop="):
            return [str(arg).split("=", 1)[1], *(str(item) for item in argv[index + 1:])]
    return None


def run_secure_desktop_command(sub_args: Sequence[str]) -> int:
    """Run ``--secure-desktop install|uninstall|status`` for this source checkout.

    The Windows service re-launches the interpreter that ran ``install``. That
    has to be the ``.venv`` python, which has pyautogui and the server code, not
    the system python running this script, so the command goes through
    ``autoyou_app.py`` in ``.venv`` exactly as the packaged launcher does.
    """
    venv_python = venv_python_path()
    if venv_python.exists():
        command = [str(venv_python), str(REPO_ROOT / "autoyou_app.py"), "--secure-desktop", *sub_args]
        try:
            return subprocess.call(command, cwd=str(REPO_ROOT))
        except OSError as exc:
            err(f"Could not start {venv_python}: {exc}")
            return 1
    if not sub_args or sub_args[0] in {"install", "service", "helper"}:
        err(
            "Prepare the environment first (python scripts/bootstrap_autoyou.py --install-only), "
            "then rerun this from an Administrator prompt."
        )
        return 1
    from shared.windows_secure_desktop import main as secure_desktop_main

    return secure_desktop_main(list(sub_args))


def macos_can_post_input_events() -> bool | None:
    """Whether macOS lets this terminal post keyboard and pointer events (None: unknown)."""
    if sys.platform != "darwin":
        return None
    try:
        import ctypes
        import ctypes.util

        library = ctypes.util.find_library("CoreGraphics") or (
            "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
        )
        preflight = getattr(ctypes.CDLL(library), "CGPreflightPostEventAccess", None)
        if preflight is None:
            return None
        preflight.argtypes = []
        preflight.restype = ctypes.c_bool
        return bool(preflight())
    except Exception:
        return None


def report_remote_desktop_input_readiness() -> None:
    """Say up front when Remote Desktop taps and keys cannot reach a locked screen.

    Windows draws the lock screen on the Winlogon desktop, which only the SYSTEM
    secure desktop helper can type into. On macOS the app running this script
    (Terminal, iTerm, VS Code) needs Accessibility access, or every remote tap
    and key press, including a lock-screen password, is silently dropped.
    """
    try:
        if _is_windows():
            from shared.windows_secure_desktop import secure_desktop_status

            if not secure_desktop_status().get("installed"):
                info(
                    "Remote Desktop cannot type on the Windows lock screen until the AutoYou Secure "
                    "Desktop Helper is installed. From an Administrator prompt run: "
                    "python scripts/bootstrap_autoyou.py --secure-desktop install "
                    "(or use Video & Calls > Remote Desktop in the Admin UI)."
                )
        elif macos_can_post_input_events() is False:
            warn(
                "macOS has not allowed this terminal to control the computer, so Remote Desktop taps "
                "and key presses (including a lock-screen password) will be ignored. Turn it on in "
                "System Settings > Privacy & Security > Accessibility, then restart this script."
            )
    except Exception:
        pass


def main(argv: Sequence[str]) -> int:
    os.chdir(REPO_ROOT)
    secure_desktop_command = secure_desktop_args(argv)
    if secure_desktop_command is not None:
        return run_secure_desktop_command(secure_desktop_command)

    host_explicit = bool(os.getenv("AUTOYOU_BIND_HOST")) or any(
        arg == "--host" or str(arg).startswith("--host=")
        for arg in argv
    )
    args = parse_args(argv)
    report_remote_desktop_input_readiness()
    components = resolve_components(args.profile, args.with_components, args.without_components)
    optional_components = resolve_optional_components(
        components, args.optional_components, args.without_components
    )
    components.extend(optional_components)

    print_profile_summary(args.profile, components)

    python_cmd = args.python_executable
    if not Path(python_cmd).exists() and shutil.which(python_cmd) is None:
        raise BootstrapError(f"Python executable not found: {python_cmd}")

    venv_python = create_venv(python_cmd)
    browsers = parse_component_values([args.playwright_browsers]) if not args.skip_playwright else []
    upgrade_requested = bool(args.upgrade) or env_flag("AUTOYOU_BOOTSTRAP_UPGRADE")

    if not args.skip_install:
        upgrade_packaging_tools(venv_python)
        if "voice" in components:
            maybe_install_voice_system_dependencies()

        torch_pins = prepare_gpu_torch(venv_python, components)

        def before_component_install(component: str) -> dict[str, str]:
            if component == "voice":
                return ensure_voice_native_dependencies(venv_python)
            return {}

        skipped_optional = install_requirements(
            venv_python,
            components,
            before_component=before_component_install,
            upgrade=upgrade_requested,
            torch_pins=torch_pins,
            optional=optional_components,
        )
        for component in skipped_optional:
            components.remove(component)
        reconcile_runtime_dependency_drift(venv_python, components, torch_pins=torch_pins)
        if "local-llm" in components:
            run_command([str(venv_python), str(REPO_ROOT / "scripts/prepare_intent_router.py")])
    else:
        info("Skipping pip install steps at user request")

    if not args.skip_playwright:
        should_install_playwright = False
        if "internet" in components:
            if playwright_package_installed(venv_python):
                for browser in browsers:
                    if playwright_browser_install_needed(venv_python, browser):
                        info(
                            "Detected an existing Playwright installation with missing browser runtimes; "
                            "restoring requested browsers."
                        )
                        should_install_playwright = True
                        break
            else:
                warn(
                    "Internet support was requested, but Playwright is not installed in .venv. "
                    "Re-run without --skip-install or add the internet component first."
                )
        else:
            for browser in browsers:
                if playwright_browser_install_needed(venv_python, browser):
                    info(
                        "Detected an existing Playwright installation with missing browser runtimes; "
                        "restoring requested browsers."
                    )
                    should_install_playwright = True
                    break
        if should_install_playwright:
            install_playwright_browsers(venv_python, browsers)

    if "messaging" in components:
        if not args.skip_node:
            check_node_and_install_packages(venv_python)
        if not args.skip_docker:
            check_docker()

    if not args.skip_tunnelmole:
        preseed_tunnelmole(venv_python)

    if "local-llm" in components and not args.skip_ollama:
        start_ollama_if_possible(
            pull_default_model=bool(args.pull_default_model) or env_flag("AUTOYOU_OLLAMA_PULL_DEFAULT")
        )

    if args.service == "autoyou":
        report_autoyou_config_storage_status()

    if "local-llm" not in components:
        warn("Local LLM support was not installed. Configure Google Gemini or another cloud backend in the admin UI before expecting AI responses.")

    if args.service == "autoyou-lite":
        busy_ports = warn_on_ports(
            args.host,
            (
                ("autoyou_lite", args.lib_port),
            ),
        )
    else:
        busy_ports = warn_on_ports(
            args.host,
            (
                ("Admin UI", args.admin_port),
                ("AI agent", args.ai_agent_port),
                ("Auth/signaling", args.auth_port),
            ),
        )

    print()
    display_host = _shutdown_request_host(args.host)
    bind_note = f" (bound to {args.host})" if display_host != args.host else ""
    if args.service == "autoyou-lite":
        info(f"autoyou_lite admin/API: http://{display_host}:{args.lib_port}/{bind_note}")
        info(f"autoyou_lite public auth/signaling: http://{display_host}:{args.lib_auth_port}/{bind_note}")
    else:
        info(f"Admin UI: http://{display_host}:{args.admin_port}/{bind_note}")
        info(f"AI agent: http://{display_host}:{args.ai_agent_port}/{bind_note}")
        info(f"Auth/signaling: http://{display_host}:{args.auth_port}/{bind_note}")
    try:
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        from shared.local_network_info import get_lan_ipv4_addresses, is_loopback_only_bind

        lan_addresses = get_lan_ipv4_addresses()
        local_pair_port = args.lib_port if args.service == "autoyou-lite" else args.admin_port
        if lan_addresses and not is_loopback_only_bind(args.host):
            info(
                "Local Pair (AutoYou app on this network): address "
                f"{lan_addresses[0]}  port {local_pair_port}"
            )
            info(
                "Bluetooth Pair (nearby AutoPair exchange): enable Allow Bluetooth Pair; "
                "clients scan for the BLE service, not this address/port."
            )
        elif lan_addresses:
            info(
                "Local Pair from phones needs LAN binding; rerun with --host 0.0.0.0 "
                f"(LAN address {lan_addresses[0]}, port {local_pair_port})"
            )
            info(
                "Bluetooth Pair does not use 127.0.0.1. If this server is in WSL/Docker, "
                "run scripts/bluetooth_pair_host_bridge.py on the host Bluetooth OS."
            )
    except Exception:
        pass
    print()

    if args.install_only:
        success("Environment prepared. Start the server later with this same command without --install-only.")
        return 0

    if busy_ports:
        conflict_probe_port = args.lib_port if args.service == "autoyou-lite" else args.admin_port
        return handle_port_conflicts(args.host, conflict_probe_port, busy_ports)

    env = build_server_env(
        service=args.service,
        admin_port=args.admin_port,
        ai_agent_port=args.ai_agent_port,
        auth_port=args.auth_port,
        lib_port=args.lib_port,
        lib_auth_port=args.lib_auth_port,
        server_password=args.server_password,
        lib_password=args.lib_password,
        lib_admin_password=args.lib_admin_password,
        software_updates_enabled=not args.no_software_updates,
        lite_source=args.lite_source,
    )
    if args.service == "autoyou-lite":
        command = [
            str(venv_python),
            "-m",
            "autoyou_lite.server",
            "--port",
            str(args.lib_port),
            "--auth-port",
            str(args.lib_auth_port),
        ]
        if host_explicit:
            command[3:3] = ["--host", args.host]
        info("Starting autoyou_lite...")
    else:
        command = [
            str(venv_python),
            "server.py",
            "--admin",
            str(args.admin_port),
            "--ai-agent",
            str(args.ai_agent_port),
            "--auth",
            str(args.auth_port),
        ]
        if host_explicit:
            command[2:2] = ["--host", args.host]
        info("Starting AutoYou...")
    return launch_server_process(
        command,
        cwd=REPO_ROOT,
        env=env,
        host=args.host,
        admin_port=args.lib_port if args.service == "autoyou-lite" else args.admin_port,
    )


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except BootstrapError as exc:
        err(str(exc))
        raise SystemExit(1)
