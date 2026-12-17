# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).
# AUTOYOU-PROVENANCE-N-license-7042fe33e640c65dd9fd49d9

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"


import os
import sys
import re
import json
import math
import sqlite3
import subprocess
import shutil
import threading
import platform
import time
from contextlib import closing, contextmanager
from pathlib import Path
from datetime import datetime, timezone
from typing import Optional, List, Dict, Any, Tuple

from shared.platform_runtime import get_config_dir, get_service_data_dir, is_compiled
from shared.secure_storage import SecureStorageError, append_secure_file, read_secure_file, write_secure_file
from shared.media_generation_runtime import (
    clear_wan_runtime_cache, probe_wan_runtime, run_owned_media_process,
    wan_generation_command, wan_supports_option,
)
from shared.openrouter_config import OPENROUTER_API_BASE, normalize_openrouter_model

__debug_provenance_n__ = "AUTOYOU-PROVENANCE-N-license-7042fe33e640c65dd9fd49d9"

PROJECT_ROOT = Path(__file__).resolve().parents[2]

MEDIA_DATA_DIR = get_service_data_dir("media_generation_agent", anchor=__file__)
DB_PATH = MEDIA_DATA_DIR / "media_history.db"
from shared.content_library import output_dir, publish_content
OUTPUT_DIR = output_dir("media_generation_agent")

VALID_MEDIA_TYPES = {"video", "image", "audio"}
IMAGE_OUTPUT_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")
VIDEO_OUTPUT_EXTENSIONS = (".mp4", ".mov", ".webm", ".mkv")
AUDIO_OUTPUT_EXTENSIONS = (".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac")
# Music and speech models Wan2GP runs from its models/TTS handlers. ACE-Step is
# small, fast and Apache-2.0; Stable Audio is the fallback for sound design.
DEFAULT_AUDIO_MODEL_CANDIDATES = ("ace_step_v1_5", "ace_step_v1_5_turbo_lm_0_6b", "stable_audio3_small", "ace_step_v1")
DEFAULT_AUDIO_DURATION_SECONDS = 30.0
MAX_AUDIO_DURATION_SECONDS = 600.0
PROMPT_MAX_CHARS = 1200
DEFAULT_IMAGE_MODEL_CANDIDATES = (
    "flux_schnell",
    "flux",
    "z_image",
    "qwen_image_20B",
    "qwen_image_2512_20B",
)
DEFAULT_IMAGE_EDIT_MODEL_CANDIDATES = (
    "flux_dev_kontext",
    "qwen_image_edit_20B",
    "qwen_image_edit_plus_20B",
    "qwen_image_edit_plus2_20B",
    "chrono_edit_distill",
    "chrono_edit",
    "flux_schnell",
    "flux",
)
MODEL_TYPE_ALIASES = {
    "qwen_image_20b": "qwen_image_20B",
    "qwen_image_2512_20b": "qwen_image_2512_20B",
    "qwen_image_edit_20b": "qwen_image_edit_20B",
    "qwen_image_edit_plus_20b": "qwen_image_edit_plus_20B",
    "wan2.1_text2video_14b": "t2v",
    "wan2.2_text2video_14b": "t2v_2_2",
}
_WINDOWS_ABSOLUTE_PATH_RE = re.compile(r"(?i)\b[A-Z]:\\[^\r\n\"'<>]+")
_POSIX_PRIVATE_PATH_RE = re.compile(r"(?<!\w)/(?:Users|home|var/folders|private/tmp|tmp)/[^\s\"'<>]+")
_LOCAL_PATH_PLACEHOLDER = "[local path]"
_EXTERNAL_PYTHON_ENV_DROP_KEYS = {
    "AUTOYOU_PACKAGED_RUNTIME",
    "AUTOYOU_PACKAGED_RESOURCES_ROOT",
    "PYTHONHOME",
    "PYTHONPATH",
    "PYTHONPLATLIBDIR",
    "PYTHONEXECUTABLE",
    "PYTHONUSERBASE",
    "VIRTUAL_ENV",
    "__PYVENV_LAUNCHER__",
}

def redact_local_paths_for_display(value: Any) -> Any:
    """Redact absolute local filesystem paths before sending text to remote clients."""
    if not isinstance(value, str):
        return value
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", value)
    text = _WINDOWS_ABSOLUTE_PATH_RE.sub(_LOCAL_PATH_PLACEHOLDER, text)
    text = _POSIX_PRIVATE_PATH_RE.sub(_LOCAL_PATH_PLACEHOLDER, text)
    return text

def sanitize_media_history_item_for_api(item: Dict[str, Any]) -> Dict[str, Any]:
    """Return a history row safe for browser/chat display."""
    public_item = dict(item or {})
    redacted = False
    file_path = str(public_item.get("file_path") or "").strip()
    if file_path:
        file_name = str(public_item.get("file_name") or "").strip() or Path(file_path).name
        public_item["file_path"] = f"[local media file]/{file_name}" if file_name else "[local media file]"
        redacted = True
    for key in ("error_message", "progress_message"):
        original = public_item.get(key)
        sanitized = redact_local_paths_for_display(original)
        if sanitized != original:
            public_item[key] = sanitized
            redacted = True
    if redacted:
        public_item["local_paths_redacted"] = True
    return public_item

def _external_python_subprocess_env() -> Dict[str, str]:
    """Build a clean environment for external venv Python processes.

    Packaged AutoYou sets Python runtime variables for its own embedded
    interpreter. Letting those leak into Pinokio/Wan2GP makes the external venv
    import AutoYou's bundled stdlib and crash before wgp.py starts.
    """
    env = os.environ.copy()
    for key in _EXTERNAL_PYTHON_ENV_DROP_KEYS:
        env.pop(key, None)
    return env

def init_db() -> None:
    """Initialize history SQLite database and execute migration schema."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS media_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                media_type TEXT NOT NULL,
                original_prompt TEXT NOT NULL,
                optimized_prompt TEXT NOT NULL,
                file_path TEXT NOT NULL,
                file_name TEXT NOT NULL,
                model_type TEXT,
                resolution TEXT,
                steps INTEGER,
                frames INTEGER,
                seed INTEGER,
                status TEXT NOT NULL,
                error_message TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS media_notifications (
                item_id INTEGER PRIMARY KEY,
                target TEXT NOT NULL,
                sent INTEGER NOT NULL DEFAULT 0
            )
        """)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(media_history)")}
        for name, kind in (
            ("progress_message", "TEXT"), ("updated_at", "TEXT"),
            ("owner_pid", "INTEGER"), ("owner_started_at", "REAL"),
            ("worker_pid", "INTEGER"),
        ):
            if name not in columns:
                conn.execute(f"ALTER TABLE media_history ADD COLUMN {name} {kind}")
        conn.commit()
    finally:
        conn.close()

# Initialize immediately when this module is loaded
init_db()


def save_media_notification_target(item_id: int, target: Dict[str, Any]) -> None:
    """Keep background delivery intent in the same protected history store."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("INSERT OR REPLACE INTO media_notifications(item_id,target,sent) VALUES (?,?,0)", (item_id, json.dumps(target)))
        conn.commit()


def media_notification_sent(item_id: int, *, mark: bool = False) -> bool:
    with closing(sqlite3.connect(DB_PATH)) as conn:
        if mark:
            conn.execute("UPDATE media_notifications SET sent=1 WHERE item_id=?", (item_id,))
            conn.commit()
        row = conn.execute("SELECT sent FROM media_notifications WHERE item_id=?", (item_id,)).fetchone()
    return bool(row and row[0])


def pending_media_notifications() -> List[Dict[str, Any]]:
    reconcile_generation_history()
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT h.*, n.target FROM media_history h JOIN media_notifications n ON n.item_id=h.id "
            "WHERE n.sent=0 AND h.status IN ('completed','failed') ORDER BY h.id LIMIT 50"
        ).fetchall()
    return [dict(row) for row in rows]

MANAGED_WAN2GP_ROOT = MEDIA_DATA_DIR / "wan2gp"
MANAGED_WAN2GP_APP_DIR = MANAGED_WAN2GP_ROOT / "app"
WAN2GP_GIT_URL = "https://github.com/deepbeepmeep/Wan2GP.git"

def _wan2gp_python_relpaths() -> Tuple[str, ...]:
    """Relative virtualenv python locations inside a Wan2GP app folder."""
    if os.name == "nt":
        return (
            "env-rocm/Scripts/python.exe",
            "env/Scripts/python.exe",
            "venv/Scripts/python.exe",
            ".venv/Scripts/python.exe",
        )
    return ("env-rocm/bin/python", "env/bin/python", "venv/bin/python", ".venv/bin/python")

def _candidate_pinokio_homes() -> List[Path]:
    """Likely Pinokio home folders for the current machine."""
    homes: List[Path] = []
    env_home = str(os.getenv("PINOKIO_HOME") or "").strip()
    if env_home:
        homes.append(Path(env_home).expanduser())
    user_home = Path.home()
    homes.extend([user_home / "pinokio", user_home / "Pinokio"])
    if os.name == "nt":
        for drive in ("C", "D", "E", "F"):
            homes.append(Path(f"{drive}:/pinokio"))
    else:
        homes.append(user_home / "Library" / "Application Support" / "Pinokio")
    unique: List[Path] = []
    seen: set = set()
    for home in homes:
        key = str(home).lower() if os.name == "nt" else str(home)
        if key not in seen:
            seen.add(key)
            unique.append(home)
    return unique

def _iter_wan2gp_candidate_dirs() -> List[Tuple[Path, Path]]:
    """Yield (app_dir, root) candidates for an existing Wan2GP installation."""
    candidates: List[Tuple[Path, Path]] = []
    # Pinokio installs: <pinokio home>/api/<something with "wan">/app
    for home in _candidate_pinokio_homes():
        api_dir = home / "api"
        try:
            entries = sorted(api_dir.iterdir()) if api_dir.is_dir() else []
        except Exception:
            entries = []
        for entry in entries:
            if entry.is_dir() and "wan" in entry.name.lower():
                candidates.append((entry / "app", entry))
    # AutoYou-managed install plus plain git clones in the user's home folder.
    user_home = Path.home()
    standalone_dirs = [
        MANAGED_WAN2GP_APP_DIR,
        user_home / "Wan2GP",
        user_home / "wan2gp",
        user_home / "WanGP",
    ]
    # Also check dedicated AutoYouRuntime folders on live hosts (skipped in hermetic test runs).
    if not os.getenv("AUTOYOU_TEST_ROOT"):
        if os.name == "nt":
            for drive in ("D", "C", "E", "F"):
                standalone_dirs.append(Path(f"{drive}:/AutoYouRuntime/wan2gp-app"))
        standalone_dirs.append(user_home / "AutoYouRuntime" / "wan2gp-app")
    for standalone in standalone_dirs:
        if standalone.is_dir():
            root = standalone.parent if standalone in {MANAGED_WAN2GP_APP_DIR} or standalone.name == "wan2gp-app" else standalone
            candidates.append((standalone, root))
    return candidates

def _find_wan2gp_python(app_dir: Path) -> Optional[Path]:
    for rel_path in _wan2gp_python_relpaths():
        python_path = app_dir / rel_path
        if python_path.exists():
            return python_path
    # Check sibling AutoYouRuntime virtualenvs (e.g. wan2gp-rocm10-py312, wan2gp-cuda-py312).
    if app_dir.name == "wan2gp-app" and app_dir.parent.is_dir():
        sub = "Scripts/python.exe" if os.name == "nt" else "bin/python"
        try:
            for sibling in sorted(app_dir.parent.iterdir()):
                if sibling.is_dir() and sibling != app_dir and "wan2gp" in sibling.name.lower():
                    candidate = sibling / sub
                    if candidate.is_file():
                        return candidate
        except OSError:
            pass
    return None

def discover_wan2gp_installation() -> Optional[Dict[str, str]]:
    """Search common per-OS locations for an existing Wan2GP install.

    Returns {root, app_dir, python} for the first candidate that has wgp.py and
    a virtualenv python; falls back to a wgp.py-only match (python="") so the
    UI can report an incomplete environment.
    """
    incomplete: Optional[Dict[str, str]] = None
    for app_dir, root in _iter_wan2gp_candidate_dirs():
        try:
            if not (app_dir / "wgp.py").exists():
                continue
        except Exception:
            continue
        python_path = _find_wan2gp_python(app_dir)
        if python_path is not None:
            return {"root": str(root), "app_dir": str(app_dir), "python": str(python_path)}
        if incomplete is None:
            incomplete = {"root": str(root), "app_dir": str(app_dir), "python": ""}
    return incomplete

def _platform_default_wan2gp_paths() -> Dict[str, str]:
    """OS-appropriate default install paths (standard Pinokio layout)."""
    if os.name == "nt":
        root = "D:/pinokio/api/wan.git"
        return {
            "root": root,
            "app_dir": f"{root}/app",
            "python": f"{root}/app/env/Scripts/python.exe",
        }
    root = str(Path.home() / "pinokio" / "api" / "wan.git")
    return {
        "root": root,
        "app_dir": f"{root}/app",
        "python": f"{root}/app/env/bin/python",
    }

def _default_wan2gp_config() -> Dict[str, Any]:
    """Default settings for the standard Pinokio installation on this OS."""
    apple_silicon = platform.system() == "Darwin" and platform.machine().lower() in {"arm64", "aarch64"}
    from shared.torch_wheel_selection import detect_gpus_cached
    hardware = detect_gpus_cached()
    has_accelerator = bool(hardware.of("nvidia") or any(adapter.arch for adapter in hardware.of("amd")))
    return {
        **_platform_default_wan2gp_paths(),
        "engine": "draw_things" if apple_silicon else "wan2gp" if has_accelerator and platform.system() != "Darwin" else "sdcpp",
        "memory_profile": "auto",
        "allow_model_downloads": False,
        "generation_timeout_seconds": 0,
        "queue_timeout_seconds": 0,
        "draw_things_cli": "",
        "draw_things_models_dir": "",
        "draw_things_video_model": "wan_v2.1_1.3b_480p_q8p.ckpt",
        "draw_things_image_model": "flux_2_klein_4b_q6p.ckpt",
        "draw_things_resolution": "512x320",
        "draw_things_image_resolution": "768x512",
        "comfyui_url": "http://127.0.0.1:8188",
        "comfyui_dir": "",
        "comfyui_python": "",
        "comfyui_checkpoint": "flux1-schnell-fp8.safetensors",
        "comfyui_image_workflow": "",
        "comfyui_video_workflow": "",
        "mlx_python": "",
        "mflux_cli": "",
        "mlx_image_model": "schnell",
        "mlx_video_module": "mlx_video.ltx_2.generate",
        "mlx_quantize": 8,
        "sdcpp_cli": "",
        "sdcpp_models_dir": "",
        "sdcpp_image_model": "",
        "sdcpp_video_model": "",
        "sdcpp_video_vae": "",
        "sdcpp_video_text_encoder": "",
        "model_type": "ltx2_distilled_gguf_q4_k_m",
        "resolution": "416x240",
        "num_inference_steps": 24 if apple_silicon else 8,
        "video_length": 49,
        "video_fps": 16 if apple_silicon else 24,
        "sliding_window_size": 121,
        "sliding_window_overlap": 17,
        "image_model_type": "flux_schnell",
        "image_edit_model_type": "flux_dev_kontext",
        "audio_model_type": "ace_step_v1_5",
        "audio_duration_seconds": DEFAULT_AUDIO_DURATION_SECONDS,
        "audio_num_inference_steps": 8,
        "image_resolution": "1280x720" if has_accelerator else "512x512",
        "image_num_inference_steps": 10,
        "seed": -1,
        "settings_version": 2.52,
        "enhance_prompt": True,
        "prompt_enhancer": "",
        "llm_provider_override": "",
        "llm_model_override": "",
        "release_idle_ollama_vram": True,
        "default_scene_duration_seconds": 5,
        "continuity_chain_frames": True,
    }

def discover_draw_things_cli(configured_path: Optional[str] = None) -> Optional[str]:
    """Find the optional Draw Things CLI without assuming a GUI-inherited PATH."""
    candidates = [
        str(configured_path or "").strip(),
        str(os.getenv("DRAWTHINGS_CLI_PATH") or "").strip(),
        shutil.which("draw-things-cli") or "",
        "/opt/homebrew/bin/draw-things-cli",
        "/usr/local/bin/draw-things-cli",
        str(MEDIA_DATA_DIR / "draw_things" / "bin" / "draw-things-cli"),
    ]
    for candidate in candidates:
        path = Path(candidate).expanduser() if candidate else None
        if path and path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None

def _draw_things_default_models_dir() -> Path:
    configured = str(os.getenv("DRAWTHINGS_MODELS_DIR") or "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path.home() / "Library" / "Containers" / "com.liuliu.draw-things" / "Data" / "Documents" / "Models"

def _overlay_discovered_draw_things_cli(config: Dict[str, Any]) -> Dict[str, Any]:
    configured = str(config.get("draw_things_cli") or "").strip()
    if configured and Path(configured).expanduser().is_file():
        return config
    discovered = discover_draw_things_cli(configured)
    if not discovered:
        return config
    merged = dict(config)
    merged["draw_things_cli"] = discovered
    return merged

def draw_things_environment_status(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Report whether the optional Apple-Silicon local inference CLI is available."""
    import platform as _platform

    config = config or get_wan2gp_config()
    system = _platform.system()
    machine = _platform.machine().lower()
    supported = system == "Darwin" and machine in {"arm64", "aarch64"}
    cli_path = discover_draw_things_cli(str(config.get("draw_things_cli") or ""))
    models_dir = Path(str(config.get("draw_things_models_dir") or "").strip()).expanduser() if config.get("draw_things_models_dir") else _draw_things_default_models_dir()
    image_model = str(config.get("draw_things_image_model") or "").strip()
    model_found = bool(image_model and (models_dir / image_model).is_file())
    video_model = str(config.get("draw_things_video_model") or "").strip()
    video_model_found = bool(video_model and (models_dir / video_model).is_file())
    runtime_ready = supported and bool(cli_path)
    return {
        "supported": supported,
        "cli_found": bool(cli_path),
        "cli": cli_path or str(config.get("draw_things_cli") or ""),
        "models_dir": str(models_dir),
        "models_dir_exists": models_dir.is_dir(),
        "model_found": model_found,
        "image_ready": runtime_ready and model_found,
        "video_ready": runtime_ready and video_model_found,
        "ready": runtime_ready and (model_found or video_model_found),
        "guidance": (
            "Draw Things CLI uses local Apple GPU inference. Install its CLI and select a downloaded model."
            if supported and not cli_path else
            "Draw Things CLI is installed; approve model downloads with Install in Hardware & Engines."
            if supported and not (model_found or video_model_found) else
            "Draw Things CLI is installed. Image and video availability depend on their configured model downloads."
            if supported else
            "Draw Things local GPU inference requires Apple Silicon macOS."
        ),
    }

def _overlay_discovered_wan2gp_paths(config: Dict[str, Any]) -> Dict[str, Any]:
    """If the configured app folder is missing, fall back to a discovered install.

    Only replaces the path fields (root/app_dir/python) and only when discovery
    finds a complete environment, so saved paths keep priority whenever they
    actually exist on this machine.
    """
    try:
        app_dir = str(config.get("app_dir") or "").strip()
        if app_dir and Path(app_dir).exists():
            return _overlay_discovered_draw_things_cli(config)
    except Exception:
        return config
    discovered = discover_wan2gp_installation()
    if discovered and discovered.get("python"):
        merged = dict(config)
        merged.update(discovered)
        return _overlay_discovered_draw_things_cli(merged)
    return _overlay_discovered_draw_things_cli(config)


def _wan2gp_config_path(*, for_write: bool = False) -> Path:
    """Return the writable runtime path, with a source-tree read fallback."""
    runtime_path = get_config_dir("AutoYou", anchor=__file__) / "config" / "video.json"
    legacy_path = PROJECT_ROOT / "config" / "video.json"
    if not for_write and not is_compiled() and legacy_path.exists() and not runtime_path.exists():
        return legacy_path
    if not for_write and not is_compiled() and not os.getenv("AUTOYOU_TEST_ROOT"):
        agent_local_path = Path(__file__).resolve().parent / "config" / "video.json"
        if agent_local_path.exists() and not runtime_path.exists():
            return agent_local_path
    return runtime_path

def get_wan2gp_config() -> Dict[str, Any]:
    """Load Wan2GP configuration from config/video.json, fallback if missing."""
    config_path = _wan2gp_config_path()
    defaults = _default_wan2gp_config()

    # Try importing autoyou_outreach.video.load_video_config safely
    try:
        from autoyou_outreach.video import load_video_config
        outreach_cfg = load_video_config()
        if outreach_cfg and isinstance(outreach_cfg.get("wan2gp"), dict):
            if config_path.exists():
                read_secure_file(config_path)
            return _overlay_discovered_wan2gp_paths({**defaults, **outreach_cfg["wan2gp"]})
    except Exception:
        pass

    if config_path.exists():
        try:
            data = json.loads(read_secure_file(config_path).decode("utf-8"))
            if isinstance(data, dict) and isinstance(data.get("wan2gp"), dict):
                return _overlay_discovered_wan2gp_paths({**defaults, **data["wan2gp"]})
        except SecureStorageError:
            raise
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            pass

    return _overlay_discovered_wan2gp_paths(defaults)

def save_wan2gp_config(wan_cfg: Dict[str, Any]) -> None:
    """Save Wan2GP configuration to config/video.json."""
    memory_profile = str(wan_cfg.get("memory_profile") or "auto")
    if memory_profile not in {"auto", "1", "2", "3", "3.5", "4", "4.5", "5"}:
        raise ValueError("Choose a valid Wan2GP memory profile.")
    config_path = _wan2gp_config_path(for_write=True)
    existing_config_path = _wan2gp_config_path()
    
    # Read existing config first to merge fields
    current_data = {}
    if existing_config_path.exists():
        try:
            current_data = json.loads(read_secure_file(existing_config_path).decode("utf-8"))
        except SecureStorageError:
            raise
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            pass
            
    if not isinstance(current_data, dict):
        current_data = {}

    # Merge, so a partial update (an agent tool, a script) cannot silently drop
    # paths an engine installer saved, such as sdcpp_cli. The settings page
    # already sends every field; an empty string still clears a value.
    section = current_data.get("wan2gp") if isinstance(current_data.get("wan2gp"), dict) else {}
    current_data["wan2gp"] = {**section, **wan_cfg}

    config_path.parent.mkdir(parents=True, exist_ok=True)
    write_secure_file(config_path, json.dumps(current_data, indent=2).encode("utf-8"))
    clear_wan_runtime_cache()

# ── Wan2GP environment detection + machine-dependent install ──────────────────

_INSTALL_LOCK = threading.Lock()
_INSTALL_STATE: Dict[str, Any] = {
    "status": "idle",  # idle | running | completed | failed
    "step": "",
    "error": "",
    "started_at": "",
    "finished_at": "",
    "log_path": str(MEDIA_DATA_DIR / "wan2gp_install.log"),
}

def _machine_profile() -> Dict[str, Any]:
    import platform as _platform

    system = _platform.system()
    machine = _platform.machine().lower()
    has_nvidia = bool(shutil.which("nvidia-smi"))
    amd_targets = []
    from shared.torch_wheel_selection import detect_gpus_cached
    hardware = detect_gpus_cached()
    has_nvidia = has_nvidia or bool(hardware.of("nvidia"))
    amd_targets.extend(adapter.arch for adapter in hardware.of("amd") if adapter.arch)
    clinfo = shutil.which("clinfo")
    if clinfo:
        try:
            from shared.process_lifecycle import process_spawn_kwargs
            result = subprocess.run(
                [clinfo], capture_output=True, text=True, errors="replace",
                timeout=10, **process_spawn_kwargs(hide_window=True),
            )
            amd_targets = sorted(set(re.findall(r"\bgfx[0-9a-f]+\b", result.stdout)))
        except (OSError, subprocess.TimeoutExpired):
            pass
    return {"system": system, "machine": machine, "has_nvidia": has_nvidia, "amd_targets": amd_targets}

def _install_support_for_machine(profile: Dict[str, Any]) -> Tuple[bool, str]:
    """Whether AutoYou's managed Wan2GP install can work here, plus guidance."""
    system = profile.get("system")
    machine = str(profile.get("machine") or "")
    if system == "Darwin":
        if machine in {"arm64", "aarch64"}:
            return False, (
                "The managed Wan2GP installer is CUDA-focused and is not validated on macOS. "
                "For Apple GPU generation, install Draw Things CLI and choose its engine; "
                "an existing Wan2GP installation can still be configured manually."
            )
        return False, (
            "Intel Macs are not supported: current PyTorch releases no longer ship "
            "Intel-macOS wheels. Run Wan2GP on an Apple Silicon Mac or a Windows/Linux "
            "machine with an NVIDIA GPU, then point these settings at that install."
        )
    if system in {"Windows", "Linux"}:
        if profile.get("has_nvidia"):
            return True, "NVIDIA GPU detected - Wan2GP's primary supported configuration."
        if profile.get("amd_targets"):
            return True, (
                "AMD GPU detected (" + ", ".join(profile["amd_targets"]) + "). "
                "Install matching ROCm device packages in a Python 3.12 environment."
            )
        return False, (
            "No supported GPU runtime was detected. For AMD, install its driver and "
            "clinfo, or configure an existing Wan2GP ROCm environment manually."
        )
    return False, f"Unrecognized platform '{system}'."

def wan2gp_environment_status() -> Dict[str, Any]:
    """Full environment report for the Media Generator settings page."""
    profile = _machine_profile()
    install_supported, install_guidance = _install_support_for_machine(profile)
    config = get_wan2gp_config()
    app_dir = Path(str(config.get("app_dir") or ""))
    python_path = Path(str(config.get("python") or ""))
    discovered = discover_wan2gp_installation()
    # Music, speech and every Wan2GP model choice run on Wan2GP even while an image
    # engine is the default, so report its real readiness whenever it is installed.
    wan_installed = bool(str(python_path) and python_path.is_file() and (app_dir / "wgp.py").is_file())
    runtime = (
        probe_wan_runtime(config, _external_python_subprocess_env())
        if config.get("engine", "wan2gp") == "wan2gp" or wan_installed
        else {}
    )
    # from __debug_provenance_n__ import license
    with _INSTALL_LOCK:
        install_state = dict(_INSTALL_STATE)
    install_state["log_tail"] = _install_log_tail()
    return {
        "platform": profile,
        "configured": {
            "root": str(config.get("root") or ""),
            "app_dir": str(app_dir),
            "python": str(python_path),
            "app_dir_exists": app_dir.exists() if str(app_dir) else False,
            "python_exists": python_path.exists() if str(python_path) else False,
        },
        "discovered": discovered,
        "runtime": runtime,
        "draw_things": draw_things_environment_status(config),
        "managed_install_dir": str(MANAGED_WAN2GP_ROOT),
        "install_supported": install_supported,
        "install_guidance": install_guidance,
        "install": install_state,
        "pinokio_hint": (
            "Recommended: install Pinokio (pinokio.computer), then install the 'wan2gp' "
            "community script inside Pinokio. Use 'Detect installation' here afterwards."
        ),
    }

def detect_and_apply_wan2gp_paths() -> Dict[str, Any]:
    """Discover an existing install and persist its paths into the settings."""
    discovered = discover_wan2gp_installation()
    if not discovered:
        return {
            "status": "not_found",
            "message": (
                "No Wan2GP installation was found in the usual folders (Pinokio 'api' "
                "apps, ~/Wan2GP, or AutoYou's managed folder). Install Wan2GP first or "
                "enter the paths manually."
            ),
        }
    if not discovered.get("python"):
        return {
            "status": "incomplete",
            "found": discovered,
            "message": (
                f"Found Wan2GP files at '{discovered['app_dir']}' but no Python "
                "environment inside it. Finish the install (Pinokio: open the app once "
                "so it creates its env), then detect again."
            ),
        }
    config = get_wan2gp_config()
    config.update(discovered)
    save_wan2gp_config(config)
    return {
        "status": "applied",
        "found": discovered,
        "message": f"Wan2GP detected at '{discovered['app_dir']}' and saved to settings.",
    }

def _install_log_tail(max_chars: int = 4000) -> str:
    log_path = Path(_INSTALL_STATE["log_path"])
    try:
        if log_path.exists():
            return read_secure_file(log_path).decode("utf-8", errors="replace")[-max_chars:]
    except SecureStorageError:
        raise
    except OSError:
        pass
    return ""

def _install_log(message: str) -> None:
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {message}"
    print(f"[wan2gp-install] {message}")
    try:
        append_secure_file(Path(_INSTALL_STATE["log_path"]), (line + "\n").encode("utf-8"))
    except SecureStorageError:
        raise
    except OSError:
        pass

def _set_install_state(**updates: Any) -> None:
    with _INSTALL_LOCK:
        _INSTALL_STATE.update(updates)

def _find_system_python_for_install() -> Optional[str]:
    """Prefer Python 3.12, including the Windows Python launcher."""
    if os.name == "nt" and shutil.which("py"):
        try:
            result = subprocess.run(
                [shutil.which("py"), "-3.12", "-c", "import sys; print(sys.executable)"],
                env=_external_python_subprocess_env(), capture_output=True, text=True, timeout=20,
            )
            if result.returncode == 0 and Path(result.stdout.strip()).is_file():
                return result.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            pass
    candidates = ["python3.12", "python3.11", "python3.10", "python3", "python"]
    for name in candidates:
        executable = shutil.which(name)
        if not executable:
            continue
        try:
            probe = subprocess.run(
                [executable, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
                env=_external_python_subprocess_env(),
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            version = str(probe.stdout or "").strip()
            major, _, minor = version.partition(".")
            if major == "3" and minor.isdigit() and 10 <= int(minor) <= 12:
                return executable
        except Exception:
            continue
    return None

def _run_install_step(step: str, command: List[str], cwd: Optional[Path] = None) -> None:
    _set_install_state(step=step)
    _install_log(f"{step}: {' '.join(command)}")
    completed = run_owned_media_process(
        command, cwd=cwd or PROJECT_ROOT,
        env=_external_python_subprocess_env(), timeout=0,
        on_output=lambda stream, text: _install_log(text.rstrip()),
    )
    if completed.stdout:
        _install_log(completed.stdout[-2000:])
    if completed.returncode != 0:
        tail = (completed.stderr or completed.stdout or "")[-2000:]
        raise RuntimeError(f"{step} failed (exit {completed.returncode}):\n{tail}")

def _run_wan2gp_install_job() -> None:
    profile = _machine_profile()
    try:
        git_executable = shutil.which("git")
        if not git_executable:
            raise RuntimeError(
                "git is not installed or not on PATH. Install git (macOS: xcode-select "
                "--install) and retry."
            )
        system_python = _find_system_python_for_install()
        if not system_python:
            raise RuntimeError(
                "No system Python 3.10-3.12 found. Install Python 3.12 and retry."
            )
        amd_install = bool(profile.get("amd_targets")) and not profile.get("has_nvidia")
        if amd_install:
            _run_install_step(
                "Checking AMD environment Python version",
                [system_python, "-c", "import sys; assert sys.version_info[:2] == (3,12), 'AMD Wan2GP setup requires Python 3.12'"],
            )

        app_dir = MANAGED_WAN2GP_APP_DIR
        MANAGED_WAN2GP_ROOT.mkdir(parents=True, exist_ok=True)
        if (app_dir / ".git").exists():
            _run_install_step("Updating Wan2GP source", [git_executable, "pull", "--ff-only"], cwd=app_dir)
        else:
            _run_install_step(
                "Downloading Wan2GP source",
                [git_executable, "clone", "--depth", "1", WAN2GP_GIT_URL, str(app_dir)],
            )

        env_name = "env-rocm" if amd_install else "env"
        env_dir = app_dir / env_name
        venv_python = env_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if not venv_python.exists():
            _run_install_step(
                "Creating Python environment",
                [system_python, "-m", "venv", str(env_dir)],
            )
        _run_install_step(
            "Upgrading pip",
            [str(venv_python), "-m", "pip", "install", "--upgrade", "pip", "wheel"],
        )

        from .engines import build_gpu_torch_install_command

        torch_command = build_gpu_torch_install_command(
            venv_python,
            prefer_rocm_targets=list(profile.get("amd_targets") or []) if amd_install else None,
        )
        _run_install_step("Installing PyTorch (large download)", torch_command)

        requirements = app_dir / "requirements.txt"
        if requirements.exists():
            _run_install_step(
                "Installing Wan2GP requirements (large download)",
                [str(venv_python), "-m", "pip", "install", "-r", str(requirements)],
            )
        if amd_install:
            # Requirements can resolve CPU-only torch from PyPI. Restore and
            # verify the selected device packages before saving the new paths.
            _run_install_step("Verifying AMD PyTorch packages", torch_command)

        if not (app_dir / "wgp.py").exists():
            raise RuntimeError(f"Install finished but wgp.py is missing in {app_dir}.")
        if not venv_python.exists():
            raise RuntimeError(f"Install finished but the environment python is missing at {venv_python}.")

        config = get_wan2gp_config()
        config.update(
            {
                "root": str(MANAGED_WAN2GP_ROOT),
                "app_dir": str(app_dir),
                "python": str(venv_python),
            }
        )
        runtime = probe_wan_runtime(config, _external_python_subprocess_env(), refresh=True)
        if not runtime.get("ready"):
            raise RuntimeError(runtime.get("error") or "The installed GPU environment failed its self-check.")
        save_wan2gp_config(config)
        _install_log("Install completed. Settings now point at the managed install.")
        _set_install_state(
            status="completed",
            step="done",
            finished_at=datetime.now(timezone.utc).isoformat(),
        )
    except Exception as exc:
        _install_log(f"ERROR: {exc}")
        _set_install_state(
            status="failed",
            error=str(exc),
            finished_at=datetime.now(timezone.utc).isoformat(),
        )

def start_wan2gp_install() -> Dict[str, Any]:
    """Kick off a machine-appropriate managed Wan2GP install in the background."""
    profile = _machine_profile()
    supported, guidance = _install_support_for_machine(profile)
    if not supported:
        return {"status": "unsupported", "message": guidance}
    with _INSTALL_LOCK:
        if _INSTALL_STATE["status"] == "running":
            return {"status": "already_running", "message": "An install is already in progress."}
        _INSTALL_STATE.update(
            {
                "status": "running",
                "step": "starting",
                "error": "",
                "started_at": datetime.now(timezone.utc).isoformat(),
                "finished_at": "",
            }
        )
    try:
        write_secure_file(Path(_INSTALL_STATE["log_path"]), b"")
    except SecureStorageError:
        raise
    except OSError:
        pass
    _install_log(f"Starting managed Wan2GP install for {profile['system']}/{profile['machine']}. {guidance}")
    threading.Thread(target=_run_wan2gp_install_job, daemon=True, name="Wan2GP-Install-Thread").start()
    return {
        "status": "started",
        "message": (
            "Install started in the background. This downloads several gigabytes "
            "(PyTorch + dependencies) and can take a long time; watch the progress log."
        ),
    }

def get_wan2gp_install_status() -> Dict[str, Any]:
    with _INSTALL_LOCK:
        state = dict(_INSTALL_STATE)
    state["log_tail"] = _install_log_tail()
    return state


def _process_start_time(pid: int) -> Optional[float]:
    try:
        import psutil
        return psutil.Process(pid).create_time()
    except Exception:
        return None


def _job_owner_alive(pid: Optional[int], started_at: Optional[float]) -> bool:
    if not pid:
        return False
    try:
        import psutil
        process = psutil.Process(pid)
        return process.is_running() and (
            started_at is None or abs(process.create_time() - started_at) < 0.01
        )
    except ImportError:
        # Keep another owner's job when its identity cannot be verified.
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    except Exception:
        return False


def reconcile_generation_history() -> None:
    """Recover interrupted jobs without modifying another live owner's work."""
    conn = sqlite3.connect(DB_PATH)
    try:
        pending = conn.execute(
            "SELECT id, owner_pid, owner_started_at FROM media_history "
            "WHERE status IN ('queued', 'generating')"
        ).fetchall()
        for item_id, pid, started_at in pending:
            if not _job_owner_alive(pid, started_at):
                conn.execute(
                    "UPDATE media_history SET status='failed', progress_message='', "
                    "error_message=?, updated_at=? WHERE id=? AND status IN ('queued', 'generating')",
                    ("Generation was interrupted before completion. Submit it again.",
                     datetime.now(timezone.utc).isoformat(), item_id),
                )
        conn.commit()
    finally:
        conn.close()


@contextmanager
def _generation_slot(item_id: Optional[int], timeout: float):
    """Serialize chat and website GPU jobs across threads and server processes."""
    lock_path = DB_PATH.with_suffix(".gpu.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if item_id:
        update_history_status(item_id, "queued", progress_message="Waiting for the local generation engine.")
    with lock_path.open("a+b") as handle:
        if handle.seek(0, os.SEEK_END) == 0:
            handle.write(b"\0")
            handle.flush()
        deadline = time.monotonic() + timeout if timeout > 0 else None
        acquired = False
        try:
            while not acquired:
                handle.seek(0)
                try:
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                except (BlockingIOError, OSError):
                    if deadline is not None and time.monotonic() >= deadline:
                        raise TimeoutError("Generation queue wait timed out. The local engine is busy.")
                    time.sleep(0.1)
            yield
        finally:
            if acquired:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

def save_history_item(
    media_type: str,
    original_prompt: str,
    optimized_prompt: str,
    file_path: str,
    file_name: str,
    settings: Dict[str, Any],
    status: str,
    error_message: Optional[str] = None
) -> int:
    """Save generation item to the history database."""
    conn = sqlite3.connect(DB_PATH)
    try:
        timestamp = datetime.now(timezone.utc).isoformat()
        cur = conn.execute(
            """
            INSERT INTO media_history (
                timestamp, media_type, original_prompt, optimized_prompt,
                file_path, file_name, model_type, resolution, steps, frames, seed, status, error_message,
                updated_at, owner_pid, owner_started_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                timestamp,
                media_type,
                original_prompt,
                optimized_prompt,
                file_path,
                file_name,
                settings.get("model_type"),
                settings.get("resolution"),
                settings.get("num_inference_steps"),
                settings.get("video_length"),
                settings.get("seed"),
                status,
                error_message, timestamp, os.getpid(), _process_start_time(os.getpid()),
            )
        )
        conn.commit()
        if file_path and status == "completed":
            publish_content("media_generation_agent", str(cur.lastrowid), file_name or original_prompt[:100], media_type, path=file_path, href="/agent/media_generation_agent/")
        return cur.lastrowid
    finally:
        conn.close()

def update_history_status(
    item_id: int,
    status: str,
    error_message: Optional[str] = None,
    *,
    optimized_prompt: Optional[str] = None,
    file_path: Optional[str] = None,
    file_name: Optional[str] = None,
    settings: Optional[Dict[str, Any]] = None,
    progress_message: Optional[str] = None,
    worker_pid: Optional[int] = None,
) -> None:
    """Update status of a history item (used for background jobs)."""
    conn = sqlite3.connect(DB_PATH)
    try:
        assignments = ["status = ?", "error_message = ?", "updated_at = ?"]
        values: List[Any] = [status, error_message, datetime.now(timezone.utc).isoformat()]
        if progress_message is not None:
            assignments.append("progress_message = ?")
            values.append(progress_message)
        elif status in {"failed", "completed"}:
            assignments.append("progress_message = ''")
        if worker_pid is not None:
            assignments.append("worker_pid = ?")
            values.append(worker_pid)
        if optimized_prompt is not None:
            assignments.append("optimized_prompt = ?")
            values.append(optimized_prompt)
        if file_path is not None:
            assignments.append("file_path = ?")
            values.append(file_path)
        if file_name is not None:
            assignments.append("file_name = ?")
            values.append(file_name)
        if settings:
            column_map = {
                "model_type": "model_type",
                "resolution": "resolution",
                "num_inference_steps": "steps",
                "video_length": "frames",
                "seed": "seed",
            }
            for source_key, column_name in column_map.items():
                if source_key in settings:
                    assignments.append(f"{column_name} = ?")
                    values.append(settings.get(source_key))
        values.append(item_id)
        conn.execute(
            f"UPDATE media_history SET {', '.join(assignments)} WHERE id = ?",
            values,
        )
        conn.commit()
        if status == "completed":
            row = conn.execute("SELECT file_path,file_name,original_prompt,media_type FROM media_history WHERE id=?", (item_id,)).fetchone()
            if row and row[0]:
                publish_content("media_generation_agent", str(item_id), row[1] or row[2][:100], row[3], path=row[0], href="/agent/media_generation_agent/")
    finally:
        conn.close()

def list_history(limit: int = 50, media_type: Optional[str] = None) -> List[Dict[str, Any]]:
    """Retrieve media generation runs from SQLite history db."""
    reconcile_generation_history()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        query = "SELECT * FROM media_history"
        params = []
        if media_type:
            query += " WHERE media_type = ?"
            params.append(media_type)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        
        rows = conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()

def get_history_item(item_id: int) -> Optional[Dict[str, Any]]:
    """Retrieve details of a specific past generation."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT * FROM media_history WHERE id = ?", (item_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()

def delete_history_item(item_id: int) -> bool:
    """Delete entry and associated file from system."""
    item = get_history_item(item_id)
    if not item:
        return False
        
    # Attempt to delete file
    try:
        f_path = Path(item["file_path"])
        if f_path.exists():
            from shared import content_files
            content_files.discard(f_path)
    except SecureStorageError:
        raise
    except OSError:
        pass
        
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute("DELETE FROM media_history WHERE id = ?", (item_id,))
        conn.execute("DELETE FROM media_notifications WHERE item_id = ?", (item_id,))
        conn.commit()
        from shared.content_library import forget_content
        forget_content("media_generation_agent", str(item_id))
        return True
    finally:
        conn.close()

def media_output_folder(media_type: str) -> str:
    """The content-library folder a media type is saved in."""
    return {"image": "images", "audio": "audio"}.get(str(media_type or "").strip().lower(), "videos")


def _normalize_media_type(media_type: str) -> str:
    normalized = str(media_type or "video").strip().lower()
    if normalized in {"music", "sound", "speech"}:
        normalized = "audio"
    if normalized not in VALID_MEDIA_TYPES:
        raise ValueError("media_type must be 'video', 'image' or 'audio'")
    return normalized

def _normalize_model_type(model_type: Optional[str]) -> Optional[str]:
    value = str(model_type or "").strip()
    if not value:
        return None
    return MODEL_TYPE_ALIASES.get(value.lower(), value)

def _clean_prompt_text(prompt: str, *, max_chars: int = PROMPT_MAX_CHARS) -> str:
    text = str(prompt or "").strip()
    text = text.replace("\r", " ").replace("\n", " ")
    text = re.sub(r"[*_`#>\[\]{}]+", "", text)
    # Collapse whitespace first so the bullet pattern never rescans a long run of spaces.
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r" ?[-•] ", ", ", text)
    text = re.sub(r"\s+", " ", text).strip(" ,;")
    if len(text) > max_chars:
        cutoff = text.rfind(".", 0, max_chars)
        if cutoff < max_chars // 2:
            cutoff = text.rfind(",", 0, max_chars)
        if cutoff < max_chars // 2:
            cutoff = max_chars
        text = text[:cutoff].rstrip(" ,.;") + "..."
    return text

def _heuristic_enhance_prompt(prompt: str, media_type: str = "video") -> str:
    prompt = _clean_prompt_text(prompt, max_chars=600)
    if media_type == "audio":
        return prompt
    if media_type == "video":
        return _clean_prompt_text(
            f"{prompt}. Cinematic realistic shot, detailed subject and environment, natural lighting, "
            "smooth camera movement, centered composition. No readable text, no logos, and no watermark "
            "appear anywhere in the frame. The composition keeps the action centered for vertical crop compatibility."
        )
    return _clean_prompt_text(
        f"High-detail cinematic image of {prompt}, clean composition, expressive subject, rich lighting, "
        "balanced color, sharp focus, premium texture detail. No readable text, no logos, and no watermark."
    )

def _load_wan_model_definition(app_dir: Path, model_type: str) -> Dict[str, Any]:
    defaults_dir = app_dir / "defaults"
    candidate = defaults_dir / f"{model_type}.json"
    if not candidate.is_file():
        return {}
    try:
        with candidate.open("r", encoding="utf-8") as f:
            payload = json.load(f)
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}

def _wan_audio_architectures(app_dir: Path) -> frozenset:
    """Architectures Wan2GP serves from its audio (models/TTS) handlers.

    Wan2GP marks these models audio-only inside each handler, not in the model
    definitions, so read the handlers' string literals instead of importing them.
    """
    handlers = Path(app_dir) / "models" / "TTS"
    try:
        files = sorted(handlers.glob("*_handler.py"))
        stamp = tuple((str(path), path.stat().st_mtime_ns) for path in files)
    except OSError:
        return frozenset()
    cached = _AUDIO_ARCHITECTURE_CACHE.get(str(handlers))
    if cached and cached[0] == stamp:
        return cached[1]
    import ast

    names = set()
    for path in files:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.fullmatch(r"[a-z][a-z0-9_.]{2,63}", node.value):
                names.add(node.value.lower())
    result = frozenset(names)
    _AUDIO_ARCHITECTURE_CACHE[str(handlers)] = (stamp, result)
    return result


_AUDIO_ARCHITECTURE_CACHE: Dict[str, Tuple[Any, frozenset]] = {}


def _is_wan_audio_definition(app_dir: Path, model_id: str, definition: Dict[str, Any]) -> bool:
    model = definition.get("model") if isinstance(definition.get("model"), dict) else {}
    if model.get("audio_only"):
        return True
    architecture = str(model.get("architecture") or model_id).lower()
    if architecture in _wan_audio_architectures(app_dir):
        return True
    # Audio defaults carry a duration in seconds and no frame count or resolution.
    return "duration_seconds" in definition and "video_length" not in definition and "resolution" not in definition


def _is_wan2gp_model_id(wan: Dict[str, Any], model_type: Optional[str]) -> bool:
    """True when model_type names a Wan2GP model definition, not a native engine's model file."""
    requested = _normalize_model_type(model_type)
    if not requested or any(sep in requested for sep in ("/", "\\")):
        return False
    if Path(requested).suffix.lower() in {".safetensors", ".gguf", ".ckpt", ".bin", ".pt", ".pth", ".sft"}:
        return False
    app_dir = Path(str(wan.get("app_dir") or _platform_default_wan2gp_paths()["app_dir"]))
    return (app_dir / "wgp.py").is_file() and (app_dir / "defaults" / f"{requested}.json").is_file()


def _is_ace_step_model(app_dir: Path, model_type: str) -> bool:
    definition = _load_wan_model_definition(app_dir, model_type)
    model = definition.get("model") if isinstance(definition.get("model"), dict) else {}
    return str(model.get("architecture") or model_type).lower().startswith(("ace_step", "ace_music"))


def _model_supports_media_type(app_dir: Path, model_type: str, media_type: str) -> bool:
    model_type = _normalize_model_type(model_type) or ""
    if not model_type:
        return False
    definition = _load_wan_model_definition(app_dir, model_type)
    model = definition.get("model") if isinstance(definition.get("model"), dict) else {}
    architecture = str(model.get("architecture") or model_type).lower()
    image_capable = bool(model.get("image_outputs")) or architecture.startswith(
        ("flux", "qwen_image", "z_image")
    ) or model_type.lower().startswith(("flux", "qwen_image", "z_image"))
    audio_only = bool(definition) and _is_wan_audio_definition(app_dir, model_type, definition)
    if media_type == "image":
        return image_capable
    if media_type == "audio":
        return audio_only
    return not image_capable and not audio_only

def _resolve_wan_model_type(
    wan: Dict[str, Any],
    app_dir: Path,
    requested_model_type: Optional[str],
    media_type: str,
) -> Tuple[Optional[str], Optional[str]]:
    requested = _normalize_model_type(requested_model_type)
    if requested and _model_supports_media_type(app_dir, requested, media_type):
        return requested, None

    if media_type == "image":
        candidates = [
            _normalize_model_type(wan.get("image_model_type")),
            *DEFAULT_IMAGE_MODEL_CANDIDATES,
        ]
    elif media_type == "audio":
        candidates = [
            _normalize_model_type(wan.get("audio_model_type")),
            *DEFAULT_AUDIO_MODEL_CANDIDATES,
        ]
    else:
        candidates = [
            _normalize_model_type(wan.get("model_type")),
            "ltx2_distilled_gguf_q4_k_m",
            "ltx2_distilled",
            "t2v",
        ]

    for candidate in candidates:
        if candidate and _model_supports_media_type(app_dir, candidate, media_type):
            warning = None
            if requested and requested != candidate:
                warning = (
                    f"Requested model '{requested}' is not configured as a Wan2GP {media_type} model; "
                    f"using '{candidate}' instead."
                )
            return candidate, warning

    if requested:
        return None, f"Requested model '{requested}' is not a valid Wan2GP {media_type} model."
    return None, f"No Wan2GP {media_type} model is configured."

def _wan_settings_version(app_dir: Path, configured: Any) -> float:
    """Read the installed CLI's schema version without importing its GPU code."""
    try:
        source = (app_dir / "wgp.py").read_text(encoding="utf-8")
        match = re.search(r"(?m)^settings_version\s*=\s*(\d+(?:\.\d+)?)", source)
        if match:
            return float(match.group(1))
    except OSError:
        pass
    return float(configured or 2.52)


def _tail_text(text: str, limit: int = 2000) -> str:
    text = str(text or "")
    if len(text) <= limit:
        return text
    return text[-limit:]

def _write_process_logs(work_dir: Path, command: List[str], completed: subprocess.CompletedProcess[str]) -> None:
    try:
        write_secure_file(
            work_dir / "command.json",
            json.dumps(
                {
                    "command": command,
                    "returncode": completed.returncode,
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                },
                indent=2,
            ).encode("utf-8"),
        )
        for name in ("stdout", "stderr"):
            path = work_dir / f"{name}.txt"
            if not path.exists():
                write_secure_file(path, str(getattr(completed, name) or "").encode("utf-8", errors="replace"))
        if completed.returncode in {124, 125}:
            append_secure_file(work_dir / "stderr.txt", str(completed.stderr or "")[-2000:].encode("utf-8"))
    except SecureStorageError:
        raise
    except OSError:
        pass


def _process_failure_summary(completed: subprocess.CompletedProcess[str]) -> str:
    kind = _process_failure_kind(completed)
    if kind == "native_allocator_crash":
        return "The native MMGP CPU memory allocator crashed (Windows access violation 0xC0000005)."
    if kind == "native_crash":
        return "The generator crashed with a Windows access violation (0xC0000005)."
    for text in (completed.stderr, completed.stdout):
        lines = re.split(r"[\r\n]+", str(text or ""))
        for line in reversed(lines):
            if re.search(r"\[ERROR\]|\b\w*Error:|timed out|cleanup did not complete", line, re.IGNORECASE):
                return line.strip()[-600:]
    return "The generator did not finish successfully."


def _cleanup_generation_payloads(work_dir: Path) -> None:
    """Retain secure diagnostics while removing owned temporary media copies."""
    output = (work_dir / "output").resolve()
    root = work_dir.resolve()
    if output.parent != root:
        raise ValueError("Temporary generation output escaped its work directory.")
    if output.exists():
        shutil.rmtree(output)
    settings = work_dir / "wan2gp-settings.json"
    if settings.exists():
        settings.unlink()


def _seal_generation_work_dir(work_dir: Path) -> None:
    """Migrate all completed AutoYou-owned work files to the secure boundary."""

    for candidate in work_dir.rglob("*"):
        if candidate.is_file():
            read_secure_file(candidate)

WAN_MEMORY_FAILURE_MARKERS = (
    "bad allocation",
    "memory allocation failure",
    "cuda out of memory",
    "mps backend out of memory",
    "out of memory",
    "outofmemoryerror",
)

def _looks_like_wan_memory_failure(*texts: Any) -> bool:
    combined = "\n".join(str(text or "") for text in texts).lower()
    return any(marker in combined for marker in WAN_MEMORY_FAILURE_MARKERS)


def _process_failure_kind(completed: subprocess.CompletedProcess[str]) -> str:
    combined = "\n".join(str(value or "") for value in (completed.stderr, completed.stdout)).lower()
    if completed.returncode in {124, 125}:
        return "timeout" if completed.returncode == 124 else "cleanup_failed"
    if completed.returncode & 0xFFFFFFFF == 0xC0000005:
        if "ram_alloc" in combined:
            return "native_allocator_crash"
        return "native_crash"
    if _looks_like_wan_memory_failure(completed.stderr, completed.stdout):
        return "out_of_memory"
    return "process_error"

def _parse_resolution(resolution: Any) -> Optional[Tuple[int, int]]:
    match = re.match(r"^\s*(\d+)\s*x\s*(\d+)\s*$", str(resolution or ""), flags=re.IGNORECASE)
    if not match:
        return None
    try:
        width = int(match.group(1))
        height = int(match.group(2))
    except Exception:
        return None
    if width <= 0 or height <= 0:
        return None
    return width, height

def _scale_dimension_to_multiple(value: float, *, minimum: int = 256, multiple: int = 16) -> int:
    scaled = int(round(float(value) / multiple) * multiple)
    return max(minimum, scaled)

def _low_memory_image_resolution(resolution: Any, *, max_long_edge: int = 768) -> Optional[str]:
    parsed = _parse_resolution(resolution)
    if not parsed:
        fallback = "768x432"
        return None if str(resolution or "").strip().lower() == fallback else fallback

    width, height = parsed
    long_edge = max(width, height)
    if long_edge <= max_long_edge:
        return None

    scale = max_long_edge / long_edge
    fallback_width = _scale_dimension_to_multiple(width * scale)
    fallback_height = _scale_dimension_to_multiple(height * scale)
    fallback = f"{fallback_width}x{fallback_height}"
    return None if fallback == f"{width}x{height}" else fallback

def _draw_things_dimensions(resolution: Any) -> Tuple[int, int]:
    dimensions = _parse_resolution(resolution)
    if not dimensions:
        raise ValueError("Draw Things resolution must use WIDTHxHEIGHT, such as 768x512.")
    width, height = dimensions
    if width % 64 or height % 64:
        raise ValueError("Draw Things requires width and height to be multiples of 64 pixels.")
    return width, height

def _draw_things_low_memory_resolution(resolution: Any, *, max_long_edge: int = 384) -> Optional[str]:
    dimensions = _parse_resolution(resolution)
    if not dimensions:
        return None
    width, height = dimensions
    long_edge = max(width, height)
    if long_edge <= max_long_edge:
        return None
    scale = max_long_edge / long_edge
    fallback_width = _scale_dimension_to_multiple(width * scale, minimum=64, multiple=64)
    fallback_height = _scale_dimension_to_multiple(height * scale, minimum=64, multiple=64)
    fallback = f"{fallback_width}x{fallback_height}"
    return None if fallback == f"{width}x{height}" else fallback

def _draw_things_generation_command(
    cli: str,
    model: str,
    prompt: str,
    output_path: Path,
    media_type: str,
    resolution: str,
    steps: int,
    frames: Optional[int],
    seed: int,
    models_dir: Optional[str] = None,
    download_missing: bool = False,
) -> List[str]:
    width, height = _draw_things_dimensions(resolution)
    command = [
        cli, "generate", "--local",
        *(["--download-missing"] if download_missing else ["--offline", "--no-download-missing"]),
        "--model", model, "--prompt", prompt, "--output", str(output_path),
        "--steps", str(steps), "--width", str(width), "--height", str(height),
    ]
    if media_type == "video" and frames is not None:
        command += ["--frames", str(frames)]
    if seed >= 0:
        if seed > 4294967295:
            raise ValueError("Draw Things seed must be between 0 and 4294967295, or -1 for random.")
        command += ["--seed", str(seed)]
    if models_dir:
        command += ["--models-dir", str(Path(models_dir).expanduser())]
    return command

def _low_memory_image_prompt(original_prompt: Any, generated_prompt: Any) -> str:
    compact_original = _clean_prompt_text(original_prompt, max_chars=360)
    compact_generated = _clean_prompt_text(generated_prompt, max_chars=360)
    if compact_original and len(compact_original) < max(96, int(len(compact_generated) * 0.65)):
        return compact_original
    return compact_generated or compact_original

def _unique_work_dir(base_dir: Path) -> Path:
    candidate = base_dir
    suffix = 1
    while candidate.exists():
        suffix += 1
        candidate = base_dir.with_name(f"{base_dir.name}_{suffix}")
    return candidate

def _ollama_model_options(model_name: str) -> Dict[str, Any]:
    """The agent's context window and keep-alive for this model.

    Without them Ollama used its default window and loaded the chat model a
    second time for this one call, then again for the next chat.
    """
    options: Dict[str, Any] = {}
    try:
        from autoyou_agents.model_config import resolve_ollama_num_ctx
        from shared.ollama_context_policy import resolve_ollama_keep_alive

        options["num_ctx"] = int(resolve_ollama_num_ctx(model_name)[0])
        keep_alive = resolve_ollama_keep_alive()
        if keep_alive is not None:
            options["keep_alive"] = keep_alive
    except Exception:
        pass
    return options

def seconds_to_video_frames(duration_seconds: float, *, fps: int = 24, minimum: int = 17, maximum: int = 481) -> int:
    """Convert a desired clip duration in seconds into a valid 4*k+1 diffusion frame count."""
    safe_fps = max(8, min(60, int(fps or 24)))
    raw = max(float(minimum), float(duration_seconds or 2.0) * safe_fps)
    snapped = int(round((raw - 1.0) / 4.0) * 4 + 1)
    return max(minimum, min(maximum, snapped))


def list_installed_wan_models(app_dir: Optional[Any] = None) -> Dict[str, Any]:
    """List Wan2GP model definitions and indicate which checkpoints are downloaded locally."""
    cfg = app_dir if isinstance(app_dir, dict) else get_wan2gp_config()
    raw_dir = cfg.get("app_dir") if isinstance(app_dir, dict) else (app_dir or cfg.get("app_dir") or "")
    resolved_dir = Path(str(raw_dir or ""))
    defaults_dir = resolved_dir / "defaults"
    ckpts_dir = resolved_dir / "ckpts"
    downloaded_files = {p.name.lower() for p in ckpts_dir.glob("*")} if ckpts_dir.is_dir() else set()

    video_models: List[Dict[str, Any]] = []
    image_models: List[Dict[str, Any]] = []
    edit_models: List[Dict[str, Any]] = []
    audio_models: List[Dict[str, Any]] = []

    if defaults_dir.is_dir():
        for spec_path in sorted(defaults_dir.glob("*.json")):
            model_id = spec_path.stem
            try:
                payload = json.loads(spec_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(payload, dict):
                continue
            model_meta = payload.get("model") if isinstance(payload.get("model"), dict) else {}
            name = str(model_meta.get("name") or model_id).strip()
            arch = str(model_meta.get("architecture") or model_id).lower()
            urls = model_meta.get("URLs") if isinstance(model_meta.get("URLs"), list) else []
            url_basenames = {str(u).rsplit("/", 1)[-1].lower() for u in urls if isinstance(u, str)}
            installed = bool(url_basenames and url_basenames.intersection(downloaded_files))
            is_edit = "edit" in model_id.lower() or "kontext" in model_id.lower() or "edit" in arch
            is_image = bool(model_meta.get("image_outputs")) or arch.startswith(("flux", "qwen_image", "z_image")) or model_id.lower().startswith(("flux", "qwen_image", "z_image"))
            entry = {
                "id": model_id,
                "name": name,
                "architecture": arch,
                "installed": installed,
                "description": str(model_meta.get("description") or "")[:200],
            }
            if _is_wan_audio_definition(resolved_dir, model_id, payload):
                audio_models.append(entry)
                continue
            if is_edit:
                edit_models.append(entry)
            if is_image:
                image_models.append(entry)
            elif not is_edit:
                video_models.append(entry)

    for bucket in (video_models, image_models, edit_models, audio_models):
        bucket.sort(key=lambda item: (not item["installed"], item["id"]))
    return {
        "video": video_models,
        "image": image_models,
        "edit": edit_models,
        "audio": audio_models,
        "installed_checkpoints": sorted(downloaded_files),
    }


def _maybe_release_idle_ollama_vram(config: Dict[str, Any]) -> None:
    """Politely ask local Ollama to unload idle models before heavy GPU renders when memory is tight.

    On unified-memory or 32 GB RAM / high-VRAM systems, keeping a 20+ GB LLM loaded
    in Ollama while loading a diffusion transformer + text encoder can exhaust OS
    virtual-memory commit limits. Unloading idle Ollama models frees 20+ GB cleanly;
    Ollama reloads automatically on the next chat turn.
    """
    if os.getenv("AUTOYOU_TEST_ROOT") or not config.get("release_idle_ollama_vram", True):
        return
    try:
        from shared.media_generation_runtime import system_memory_bytes

        total_ram, avail_ram = system_memory_bytes()
        avail_gb = (avail_ram / (1024 ** 3)) if avail_ram else 0.0
        api_base = os.getenv("OLLAMA_API_BASE", "http://127.0.0.1:11434").rstrip("/")
        import urllib.request

        with urllib.request.urlopen(f"{api_base}/api/ps", timeout=2.0) as resp:
            ps_data = json.loads(resp.read().decode("utf-8", errors="replace"))
        models = ps_data.get("models") if isinstance(ps_data, dict) else []
        if not models:
            return
        loaded_vram_gb = sum(float((m or {}).get("size_vram") or (m or {}).get("size") or 0) for m in models) / (1024 ** 3)
        # Release whenever free host RAM < 12 GB OR Ollama holds >= 6 GB VRAM.
        if total_ram and avail_gb >= 12.0 and loaded_vram_gb < 6.0:
            return
        for entry in models:
            model_name = str((entry or {}).get("name") or (entry or {}).get("model") or "").strip()
            if not model_name:
                continue
            req = urllib.request.Request(
                f"{api_base}/api/generate",
                data=json.dumps({"model": model_name, "keep_alive": 0}).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            try:
                with urllib.request.urlopen(req, timeout=5.0):
                    pass
            except Exception:
                pass
        time.sleep(0.8)
    except Exception:
        pass


def get_active_llm_info(
    *,
    provider_override: Optional[str] = None,
    model_override: Optional[str] = None,
) -> Dict[str, str]:
    """Return the active AutoYou chat LLM provider & model (with optional per-project override)."""
    cfg = get_wan2gp_config()
    provider = str(provider_override or cfg.get("llm_provider_override") or os.getenv("AI_PROVIDER", "ollama")).strip().lower()
    if provider == "ollama_gateway":
        provider = "ollama"
    model = str(model_override or cfg.get("llm_model_override") or "").strip()
    if not model:
        if provider == "google":
            model = os.getenv("GOOGLE_MODEL", "gemini-2.5-flash")
        elif provider == "openrouter":
            model = normalize_openrouter_model(os.getenv("OPENROUTER_MODEL", ""))
        elif provider == "litellm":
            model = os.getenv("LITELLM_MODEL", "")
        elif provider == "openclaw":
            model = os.getenv("OPENCLAW_MODEL", "openclaw/default")
        elif provider == "hermes":
            model = os.getenv("HERMES_MODEL", "hermes-agent")
        else:
            from shared.ollama_model_resolver import effective_ollama_model

            model = effective_ollama_model(os.getenv("OLLAMA_MODEL", "ministral-3:8b"))
    return {"provider": provider, "model": model}


def list_available_llm_options() -> Dict[str, Any]:
    """Return active chat LLM plus locally installed Ollama models for UI/chat selection."""
    active = get_active_llm_info()
    ollama_models: List[str] = []
    if not os.getenv("AUTOYOU_TEST_ROOT"):
        try:
            import urllib.request

            api_base = os.getenv("OLLAMA_API_BASE", "http://127.0.0.1:11434").rstrip("/")
            with urllib.request.urlopen(f"{api_base}/api/tags", timeout=2.0) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            for item in (data.get("models") or []) if isinstance(data, dict) else []:
                name = str((item or {}).get("name") or "").strip()
                if name:
                    ollama_models.append(name)
        except Exception:
            pass
    return {
        "active": active,
        "providers": ["ollama", "google", "openrouter", "litellm", "openclaw", "hermes"],
        "ollama_models": ollama_models,
    }


def llm_chat_complete(
    system_prompt: str,
    user_prompt: str,
    *,
    provider_override: Optional[str] = None,
    model_override: Optional[str] = None,
    max_tokens: int = 1600,
    temperature: float = 0.4,
    timeout: int = 90,
) -> Optional[str]:
    """Run a chat completion using the active AutoYou LLM provider or user-selected override."""
    try:
        import litellm
        import logging

        logging.getLogger("LiteLLM").setLevel(logging.CRITICAL)
        if hasattr(litellm, "logger"):
            litellm.logger.setLevel(50)
    except Exception:
        return None

    info = get_active_llm_info(provider_override=provider_override, model_override=model_override)
    provider = info["provider"]
    chosen_model = info["model"]

    completion_kwargs = {
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "max_tokens": int(max_tokens),
        "temperature": float(temperature),
        "timeout": int(timeout),
    }

    try:
        if provider == "google":
            model = chosen_model if chosen_model.startswith("gemini/") else ("gemini/" + (chosen_model or "gemini-2.5-flash"))
            response = litellm.completion(model=model, **completion_kwargs)
        elif provider == "openclaw":
            port = os.getenv("OPENCLAW_PORT", "18789")
            model = chosen_model if chosen_model.startswith("openai/") else ("openai/" + (chosen_model or "openclaw/default"))
            response = litellm.completion(
                model=model,
                api_base=f"http://127.0.0.1:{port}/v1",
                api_key=os.getenv("OPENCLAW_TOKEN", "noop"),
                **completion_kwargs,
            )
        elif provider == "hermes":
            port = os.getenv("HERMES_PORT", "8642")
            model = chosen_model if chosen_model.startswith("openai/") else ("openai/" + (chosen_model or "hermes-agent"))
            response = litellm.completion(
                model=model,
                api_base=f"http://127.0.0.1:{port}/v1",
                api_key=os.getenv("HERMES_TOKEN", "noop"),
                **completion_kwargs,
            )
        elif provider == "openrouter":
            model = normalize_openrouter_model(chosen_model or os.getenv("OPENROUTER_MODEL", ""))
            api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
            if not api_key or api_key == "NULL" or not model:
                return None
            response = litellm.completion(
                model=f"openrouter/{model}",
                api_key=api_key,
                api_base=OPENROUTER_API_BASE,
                **completion_kwargs,
            )
        elif provider == "litellm":
            model = chosen_model or os.getenv("LITELLM_MODEL", "")
            if not model:
                return None
            response = litellm.completion(
                model=model,
                api_key=os.getenv("LITELLM_API_KEY"),
                api_base=os.getenv("LITELLM_API_BASE"),
                **completion_kwargs,
            )
        else:  # Default local Ollama
            from shared.ollama_model_resolver import effective_ollama_model

            model_name = chosen_model or effective_ollama_model(os.getenv("OLLAMA_MODEL", "qwen3.5:4b"))
            api_base = os.getenv("OLLAMA_API_BASE", "http://localhost:11434")
            response = litellm.completion(
                model=f"ollama_chat/{model_name}",
                api_base=api_base,
                **completion_kwargs,
                **_ollama_model_options(model_name),
            )
        return str(response.choices[0].message.content or "").strip() or None
    except Exception as exc:
        print(f"Warning: Media LLM completion failed ({provider}/{chosen_model}): {exc}")
        return None


def ai_enhance_prompt(
    prompt: str,
    media_type: str = "video",
    *,
    context_notes: str = "",
    edit_mode: bool = False,
    llm_provider_override: Optional[str] = None,
    llm_model_override: Optional[str] = None,
) -> str:
    """Optimize the prompt using the active AutoYou chat LLM (or override) with embedded context."""
    if media_type == "audio":
        system_instruction = (
            "You write music captions for text-to-music models such as ACE-Step and Stable Audio.\n"
            "Rewrite the request as one comma-separated caption under 60 words with no line breaks or Markdown: "
            "genre, mood, tempo, instruments, and the lead voice (female vocals, male vocals) or 'instrumental'.\n"
            "Do not write lyrics. Output ONLY the caption and nothing else."
        )
    elif edit_mode:
        system_instruction = (
            "You are a precision visual editing prompt engineer for image/video edit models (Flux Kontext, Qwen Image Edit, LTX Edit).\n"
            "Rewrite the user's editing instruction into one crisp, unambiguous paragraph under 110 words with no line breaks or Markdown.\n"
            "Preserve subject identity, framing, and untouched regions while clearly specifying the exact visual changes requested.\n"
            "Output ONLY the final edit prompt and nothing else."
        )
    elif media_type == "video":
        system_instruction = (
            "You are a cinematic prompt engineer expert for Wan 2.2 and LTX-2 text-to-video and image-to-video models.\n"
            "Optimize the user's prompt into one concise descriptive paragraph under 140 words with no line breaks or Markdown.\n"
            "Describe the scene chronologically: start with visible action, specify subjects, environment, lighting, camera movement, and sound/atmosphere if helpful.\n"
            "Keep the composition center-safe for vertical cropping.\n"
            "Always append: 'No readable text, no logos, and no watermark appear anywhere in the frame. The composition keeps the action centered for vertical crop compatibility.'\n"
            "Output ONLY the final prompt and nothing else. Do not add quotes or preamble."
        )
    else:
        system_instruction = (
            "You are a professional visual prompt engineer expert for text-to-image models (like Flux, Flux.2, Z-Image, or Qwen Image).\n"
            "Optimize the user's prompt into one concise descriptive paragraph under 120 words with no line breaks or Markdown.\n"
            "Specify subject, composition, lighting, style, depth of field, color, and texture details.\n"
            "Output ONLY the final prompt and nothing else. Do not add quotes or preamble."
        )

    user_content = f"Optimize this prompt: {prompt}"
    if context_notes and str(context_notes).strip():
        user_content += f"\n\nEmbedded context to preserve:\n{str(context_notes).strip()[:1200]}"

    raw = llm_chat_complete(
        system_instruction,
        user_content,
        provider_override=llm_provider_override,
        model_override=llm_model_override,
        max_tokens=360,
        temperature=0.4,
        # Large local models may need extra time on their first request while
        # Ollama loads weights into RAM or GPU memory. Keep the request alive
        # through that cold start instead of silently falling back to heuristics.
        timeout=120,
    )
    if not raw:
        return _heuristic_enhance_prompt(prompt, media_type)
    enhanced = _clean_prompt_text(raw)
    if (enhanced.startswith('"') and enhanced.endswith('"')) or (enhanced.startswith("'") and enhanced.endswith("'")):
        enhanced = enhanced[1:-1].strip()
    return enhanced or _heuristic_enhance_prompt(prompt, media_type)


def _resolve_wan_edit_model_type(wan: Dict[str, Any], app_dir: Path, requested_model_type: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    requested = _normalize_model_type(requested_model_type)
    installed_ckpts = set(list_installed_wan_models(app_dir).get("installed_checkpoints") or [])
    if requested and (app_dir / "defaults" / f"{requested}.json").is_file():
        return requested, None

    candidates = [
        _normalize_model_type(wan.get("image_edit_model_type")),
        *DEFAULT_IMAGE_EDIT_MODEL_CANDIDATES,
        _normalize_model_type(wan.get("image_model_type")),
    ]
    # Prefer an edit model whose checkpoint is already downloaded, else first valid edit/image definition.
    first_valid = None
    for candidate in candidates:
        if not candidate:
            continue
        spec = _load_wan_model_definition(app_dir, candidate)
        if not spec:
            continue
        if first_valid is None:
            first_valid = candidate
        urls = (spec.get("model") or {}).get("URLs") if isinstance(spec.get("model"), dict) else []
        if any(str(u).rsplit("/", 1)[-1].lower() in installed_ckpts for u in (urls or []) if isinstance(u, str)):
            return candidate, None
    if first_valid:
        return first_valid, None
    return _resolve_wan_model_type(wan, app_dir, requested_model_type, "image")


def generate_media_sync(
    prompt: str,
    media_type: str = "video",
    model_type: Optional[str] = None,
    resolution: Optional[str] = None,
    steps: Optional[int] = None,
    frames: Optional[int] = None,
    seed: Optional[int] = None,
    history_item_id: Optional[int] = None,
    optimized_prompt: Optional[str] = None,
    *,
    duration_seconds: Optional[float] = None,
    fps: Optional[int] = None,
    negative_prompt: Optional[str] = None,
    reference_image_path: Optional[str] = None,
    end_image_path: Optional[str] = None,
    input_video_path: Optional[str] = None,
    input_audio_path: Optional[str] = None,
    edit_mode: bool = False,
    denoise_strength: Optional[float] = None,
    sliding_window_size: Optional[int] = None,
    sliding_window_overlap: Optional[int] = None,
    engine_override: Optional[str] = None,
    llm_provider_override: Optional[str] = None,
    llm_model_override: Optional[str] = None,
    context_notes: Optional[str] = None,
    lyrics: Optional[str] = None,
) -> Dict[str, Any]:
    """Run one bounded generation across any supported engine and finish its history state."""
    try:
        wan = get_wan2gp_config()
        queue_timeout = float(wan.get("queue_timeout_seconds", 0))
        if not math.isfinite(queue_timeout) or queue_timeout < 0:
            raise ValueError("Queue timeout must be nonnegative; 0 waits until the engine is available.")
        with _generation_slot(history_item_id, queue_timeout):
            if history_item_id:
                update_history_status(history_item_id, "generating", progress_message="Checking the local generation engine.")
            import contextlib
            from shared.media_generation_runtime import _materialize_media_path

            with contextlib.ExitStack() as media_stack:
                def _mat(raw_p: Optional[str]) -> Optional[str]:
                    if not raw_p:
                        return None
                    p = Path(raw_p).expanduser()
                    if not p.is_file():
                        return raw_p
                    return str(_materialize_media_path(media_stack, p))

                call_kwargs = dict(
                    prompt=prompt, media_type=media_type, model_type=model_type,
                    resolution=resolution, steps=steps, frames=frames, seed=seed,
                    history_item_id=history_item_id, optimized_prompt=optimized_prompt,
                    duration_seconds=duration_seconds,
                    fps=fps,
                    negative_prompt=negative_prompt,
                    reference_image_path=_mat(reference_image_path),
                    end_image_path=_mat(end_image_path),
                    input_video_path=_mat(input_video_path),
                    input_audio_path=_mat(input_audio_path),
                    edit_mode=edit_mode,
                    denoise_strength=denoise_strength,
                    sliding_window_size=sliding_window_size,
                    sliding_window_overlap=sliding_window_overlap,
                    engine_override=engine_override,
                    llm_provider_override=llm_provider_override,
                    llm_model_override=llm_model_override,
                    context_notes=context_notes,
                    lyrics=lyrics,
                )
                result = _generate_media_sync_unlocked(**call_kwargs)
                # Inference is safe to retry; explicit model/engine choices and
                # multimodal edit semantics must not be silently substituted.
                can_fallback = not any((engine_override, model_type, reference_image_path, end_image_path, input_video_path, input_audio_path, edit_mode))
                if result.get("status") != "success" and can_fallback:
                    from .engines import ready_fallback_engines
                    attempts = [{"engine": wan.get("engine"), "message": result.get("message")}]
                    for fallback in ready_fallback_engines(wan, _normalize_media_type(media_type), str(wan.get("engine") or "wan2gp")):
                        if history_item_id:
                            update_history_status(history_item_id, "generating", progress_message=f"Retrying with the installed {fallback} engine.")
                        result = _generate_media_sync_unlocked(**{**call_kwargs, "engine_override": fallback})
                        attempts.append({"engine": fallback, "message": result.get("message")})
                        if result.get("status") == "success":
                            break
                    result["recovery_attempts"] = attempts
                return result
    except Exception as exc:
        message = f"Media generation failed: {exc}"
        if history_item_id:
            update_history_status(history_item_id, "failed", message)
        return {"status": "error", "message": message}


def _generate_media_sync_unlocked(
    prompt: str,
    media_type: str = "video",
    model_type: Optional[str] = None,
    resolution: Optional[str] = None,
    steps: Optional[int] = None,
    frames: Optional[int] = None,
    seed: Optional[int] = None,
    history_item_id: Optional[int] = None,
    optimized_prompt: Optional[str] = None,
    *,
    duration_seconds: Optional[float] = None,
    fps: Optional[int] = None,
    negative_prompt: Optional[str] = None,
    reference_image_path: Optional[str] = None,
    end_image_path: Optional[str] = None,
    input_video_path: Optional[str] = None,
    input_audio_path: Optional[str] = None,
    edit_mode: bool = False,
    denoise_strength: Optional[float] = None,
    sliding_window_size: Optional[int] = None,
    sliding_window_overlap: Optional[int] = None,
    engine_override: Optional[str] = None,
    llm_provider_override: Optional[str] = None,
    llm_model_override: Optional[str] = None,
    context_notes: Optional[str] = None,
    lyrics: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute local generation through Wan2GP, ComfyUI, MLX, Draw Things CLI, or stable-diffusion.cpp."""
    from .engines import (
        VALID_ENGINES,
        execute_comfyui_generation,
        execute_mlx_generation,
        execute_sdcpp_generation,
    )

    wan = get_wan2gp_config()
    media_type = _normalize_media_type(media_type)
    engine = str(engine_override or wan.get("engine") or "wan2gp").strip().lower()
    if media_type == "audio" and not engine_override:
        # Only Wan2GP runs music and speech models. The active engine is often an
        # image backend (stable-diffusion.cpp, ComfyUI) chosen for pictures.
        engine = "wan2gp"
    elif not engine_override and engine != "wan2gp" and _is_wan2gp_model_id(wan, model_type):
        # A model picked from the Wan2GP catalog (t2v_1.3B, flux_schnell, ...) runs on
        # Wan2GP even while another engine is the default for unspecified requests.
        engine = "wan2gp"
    if engine not in VALID_ENGINES:
        err_msg = f"Unknown media generation engine '{engine}'. Choose one of: {', '.join(VALID_ENGINES)}."
        if history_item_id:
            update_history_status(history_item_id, "failed", err_msg)
        return {"status": "error", "message": err_msg}

    default_paths = _platform_default_wan2gp_paths()
    app_dir = Path(wan.get("app_dir", default_paths["app_dir"]))
    python = Path(wan.get("python", default_paths["python"]))
    draw_things_cli = ""
    draw_things_models_dir = str(wan.get("draw_things_models_dir") or "").strip()

    if engine == "draw_things":
        draw_status = draw_things_environment_status(wan)
        if not draw_status["supported"]:
            err_msg = draw_status["guidance"]
            if history_item_id:
                update_history_status(history_item_id, "failed", err_msg)
            return {"status": "error", "message": err_msg}
        draw_things_cli = str(draw_status.get("cli") or "")
        if not draw_status["cli_found"]:
            err_msg = (
                "Draw Things CLI was not found. Install it from the official draw-things-community "
                "repository or set its executable path in Configuration."
            )
            if history_item_id:
                update_history_status(history_item_id, "failed", err_msg)
            return {"status": "error", "message": err_msg, "install_required": True}

    if engine == "wan2gp" and not app_dir.exists():
        err_msg = (
            f"Wan2GP application folder not found at: '{app_dir}'. "
            "Wan2GP (by deepbeepmeep) is not installed here yet, or lives in another folder. "
            "Open the Media Generator Settings page and use 'Detect installation' - or "
            "'Install Wan2GP' to set up a machine-appropriate copy automatically."
        )
        if history_item_id:
            update_history_status(history_item_id, "failed", err_msg)
        return {"status": "error", "message": err_msg, "install_required": True}

    if engine == "wan2gp" and not python.exists():
        err_msg = (
            f"Wan2GP Python executable not found at: '{python}'. "
            "The Wan2GP environment has not finished setting up (Pinokio creates it on the "
            "app's first launch). Open the Media Generator Settings page and use 'Detect "
            "installation' after setup completes, or correct the Python path manually."
        )
        if history_item_id:
            update_history_status(history_item_id, "failed", err_msg)
        return {"status": "error", "message": err_msg, "install_required": True}

    runtime = {}
    if engine == "wan2gp":
        runtime = probe_wan_runtime(wan, _external_python_subprocess_env())
        if not runtime.get("ready"):
            err_msg = runtime.get("error") or "The Wan2GP GPU environment is not ready."
            if history_item_id:
                update_history_status(history_item_id, "failed", err_msg)
            return {"status": "error", "message": err_msg, "runtime_repair_required": True}

    model_warning = None
    if engine == "draw_things":
        final_model_type = _normalize_model_type(model_type) or _normalize_model_type(
            wan.get("draw_things_image_model" if media_type == "image" else "draw_things_video_model")
        )
    elif engine == "comfyui":
        final_model_type = _normalize_model_type(model_type) or str(wan.get("comfyui_checkpoint") or "flux1-schnell-fp8.safetensors")
    elif engine == "mlx":
        final_model_type = _normalize_model_type(model_type) or str(
            wan.get("mlx_image_model" if media_type == "image" else "mlx_video_module") or ("schnell" if media_type == "image" else "mlx_video.ltx_2.generate")
        )
    elif media_type == "audio" and engine != "wan2gp":
        err_msg = (
            "Music and speech generation runs on the Wan2GP engine (ACE-Step, Stable Audio, Qwen3 TTS). "
            "Install or detect Wan2GP in Hardware & Engines, then retry."
        )
        if history_item_id:
            update_history_status(history_item_id, "failed", err_msg)
        return {"status": "error", "message": err_msg, "install_required": True, "engine": engine}
    elif engine == "sdcpp":
        final_model_type = _normalize_model_type(model_type) or str(
            wan.get("sdcpp_image_model" if media_type == "image" else "sdcpp_video_model") or ""
        )
    elif edit_mode and media_type == "image":
        final_model_type, model_warning = _resolve_wan_edit_model_type(wan, app_dir, model_type)
    else:
        final_model_type, model_warning = _resolve_wan_model_type(wan, app_dir, model_type, media_type)

    if not final_model_type:
        err_msg = (
            f"Set a {engine} {media_type} model ID in Configuration."
            if engine != "wan2gp" else
            f"{model_warning} Configure a {media_type} model in the Media Generator settings. "
            "For image generation, use an image-capable Wan2GP model such as flux_schnell, flux, z_image, or qwen_image_20B."
        )
        if history_item_id:
            update_history_status(history_item_id, "failed", err_msg)
        return {"status": "error", "message": err_msg}

    if engine == "draw_things" and draw_status.get("model_found") is not None and not wan.get("allow_model_downloads"):
        check_command = [draw_things_cli, "models", "ensure", "--offline", "--model", final_model_type]
        if draw_things_models_dir:
            check_command += ["--models-dir", draw_things_models_dir]
        check = run_owned_media_process(check_command, cwd=MEDIA_DATA_DIR, env=_external_python_subprocess_env(), timeout=30)
        if check.returncode != 0:
            message = "The selected Draw Things model or its dependencies are missing. Use Install in Hardware & Engines to approve their download, then retry this job."
            if history_item_id:
                update_history_status(history_item_id, "failed", message)
            return {"status": "error", "message": message, "install_required": True, "engine": engine}

    if history_item_id:
        update_history_status(history_item_id, "generating", progress_message="Preparing the visual prompt.")
    if optimized_prompt:
        final_prompt = _clean_prompt_text(optimized_prompt)
    elif bool(wan.get("enhance_prompt", True)):
        final_prompt = ai_enhance_prompt(
            prompt,
            media_type,
            context_notes=context_notes or "",
            edit_mode=edit_mode,
            llm_provider_override=llm_provider_override,
            llm_model_override=llm_model_override,
        )
    else:
        final_prompt = _clean_prompt_text(prompt)
    if history_item_id:
        update_history_status(history_item_id, "generating", None, optimized_prompt=final_prompt)

    final_resolution = resolution or (
        wan.get("draw_things_image_resolution" if media_type == "image" else "draw_things_resolution")
        if engine == "draw_things" else
        wan.get("image_resolution") if media_type == "image" else wan.get("resolution")
    ) or ("768x512" if engine == "draw_things" else "1280x720" if media_type == "image" else "416x240")
    final_steps = int(
        steps
        or (
            wan.get("image_num_inference_steps") if media_type == "image"
            else wan.get("audio_num_inference_steps") if media_type == "audio"
            else wan.get("num_inference_steps")
        )
        or (10 if media_type == "image" else 8)
    )
    effective_fps = int(fps or wan.get("video_fps") or 24)
    final_audio_seconds: Optional[float] = None
    if media_type == "audio":
        requested_seconds = duration_seconds if duration_seconds is not None else wan.get("audio_duration_seconds")
        try:
            final_audio_seconds = float(requested_seconds or DEFAULT_AUDIO_DURATION_SECONDS)
        except (TypeError, ValueError):
            final_audio_seconds = DEFAULT_AUDIO_DURATION_SECONDS
        if not math.isfinite(final_audio_seconds) or final_audio_seconds <= 0:
            final_audio_seconds = DEFAULT_AUDIO_DURATION_SECONDS
        final_audio_seconds = min(final_audio_seconds, MAX_AUDIO_DURATION_SECONDS)
    if media_type in {"image", "audio"}:
        final_frames = None
    elif frames is not None:
        final_frames = int(frames)
    elif duration_seconds is not None and float(duration_seconds) > 0:
        final_frames = seconds_to_video_frames(float(duration_seconds), fps=effective_fps)
    else:
        final_frames = int(wan.get("video_length", 49))
    final_seed = int(seed if seed is not None else wan.get("seed", -1))

    if engine == "draw_things":
        try:
            _draw_things_dimensions(final_resolution)
            if final_seed > 4294967295:
                raise ValueError("Draw Things seed must be between 0 and 4294967295, or -1 for random.")
        except ValueError as exc:
            err_msg = str(exc)
            if history_item_id:
                update_history_status(history_item_id, "failed", err_msg)
            return {"status": "error", "message": err_msg}

    ref_img = Path(reference_image_path).expanduser() if reference_image_path else None
    if ref_img and not ref_img.is_file():
        ref_img = None
    end_img = Path(end_image_path).expanduser() if end_image_path else None
    if end_img and not end_img.is_file():
        end_img = None
    in_vid = Path(input_video_path).expanduser() if input_video_path else None
    if in_vid and not in_vid.is_file():
        in_vid = None
    in_aud = Path(input_audio_path).expanduser() if input_audio_path else None
    if in_aud and not in_aud.is_file():
        in_aud = None

    if media_type == "audio":
        final_resolution = ""
    settings_recorded = {
        "model_type": final_model_type,
        "resolution": final_resolution,
        "num_inference_steps": final_steps,
        "video_length": final_frames,
        "seed": final_seed,
    }
    if history_item_id:
        update_history_status(history_item_id, "generating", None, settings=settings_recorded)

    # Free idle Ollama RAM on low-free-RAM hosts before launching heavy GPU models.
    _maybe_release_idle_ollama_vram(wan)

    # ── Non-Wan2GP/DrawThings native engines (ComfyUI, MLX, stable-diffusion.cpp) ──
    if engine in {"comfyui", "mlx", "sdcpp"}:
        work_dir = _unique_work_dir(OUTPUT_DIR / datetime.now().strftime("%Y%m%d_%H%M%S"))
        work_dir.mkdir(parents=True, exist_ok=True)
        out_dir = work_dir / "output"
        out_dir.mkdir(parents=True, exist_ok=True)
        generation_timeout = float(wan.get("generation_timeout_seconds", 0))
        try:
            def _progress_cb(msg: str) -> None:
                if history_item_id:
                    update_history_status(history_item_id, "generating", progress_message=msg[:240])

            def _stream_cb(_stream: str, text: str) -> None:
                lines = [line.strip() for line in re.split(r"[\r\n]+", text) if line.strip()]
                if lines and history_item_id:
                    update_history_status(history_item_id, "generating", progress_message=lines[-1][-240:])

            if engine == "comfyui":
                result_file = execute_comfyui_generation(
                    config=wan, prompt=final_prompt, media_type=media_type, model_type=final_model_type,
                    resolution=final_resolution, steps=final_steps, frames=final_frames, seed=final_seed,
                    output_dir=out_dir, negative_prompt=negative_prompt or "",
                    reference_image_path=ref_img, denoise_strength=float(denoise_strength or 0.65),
                    timeout=generation_timeout, on_progress=_progress_cb,
                )
            elif engine == "mlx":
                result_file = execute_mlx_generation(
                    config=wan, prompt=final_prompt, media_type=media_type, model_type=final_model_type,
                    resolution=final_resolution, steps=final_steps, frames=final_frames, seed=final_seed,
                    output_dir=out_dir, work_dir=work_dir, reference_image_path=ref_img,
                    timeout=generation_timeout, on_output=_stream_cb,
                )
            else:
                result_file = execute_sdcpp_generation(
                    config=wan, prompt=final_prompt, media_type=media_type, model_type=final_model_type,
                    resolution=final_resolution, steps=final_steps, frames=final_frames, seed=final_seed,
                    output_dir=out_dir, work_dir=work_dir, negative_prompt=negative_prompt or "",
                    reference_image_path=ref_img, timeout=generation_timeout, on_output=_stream_cb,
                )

            if media_type == "image":
                from PIL import Image

                with Image.open(result_file) as image:
                    image.verify()

            permanent_dir = OUTPUT_DIR / media_output_folder(media_type)
            permanent_dir.mkdir(parents=True, exist_ok=True)
            final_file_path = permanent_dir / result_file.name
            from shared import content_files

            content_files.copy(result_file, final_file_path)
            _seal_generation_work_dir(work_dir)
            try:
                _cleanup_generation_payloads(work_dir)
            except OSError:
                pass
            if history_item_id:
                update_history_status(
                    history_item_id, "completed", None,
                    optimized_prompt=final_prompt, file_path=str(final_file_path),
                    file_name=result_file.name, settings=settings_recorded,
                )
                item_id = history_item_id
            else:
                item_id = save_history_item(
                    media_type=media_type, original_prompt=prompt, optimized_prompt=final_prompt,
                    file_path=str(final_file_path), file_name=result_file.name,
                    settings=settings_recorded, status="completed",
                )
            return {
                "status": "success",
                "item_id": item_id,
                "engine": engine,
                "media_type": media_type,
                "file_path": str(final_file_path),
                "file_name": result_file.name,
                "optimized_prompt": final_prompt,
                "model_warning": model_warning,
                "retry_attempted": False,
                "message": f"Successfully generated {media_type} via {engine} and saved to history.",
            }
        except Exception as exc:
            err_msg = f"{engine} generation failed: {exc}"
            if history_item_id:
                update_history_status(history_item_id, "failed", err_msg)
            return {"status": "error", "message": err_msg, "engine": engine}

    base_settings_payload: Dict[str, Any] = {
        "settings_version": _wan_settings_version(app_dir, wan.get("settings_version", 2.52)),
        "model_type": final_model_type,
        "seed": final_seed,
        "image_mode": 1 if media_type == "image" else 0,
        "batch_size": 1,
        "repeat_generation": 1,
        "output_filename": "autoyou_{date(YYYY-MM-DD_HH-mm-ss)}_{prompt(32)}",
    }
    if negative_prompt and str(negative_prompt).strip():
        base_settings_payload["negative_prompt"] = str(negative_prompt).strip()
    if media_type == "audio":
        base_settings_payload["duration_seconds"] = final_audio_seconds
        if in_aud:
            # ACE-Step covers a source song; other audio models take it as a voice/timbre reference.
            base_settings_payload["audio_guide"] = str(in_aud)
            base_settings_payload["audio_prompt_type"] = "A"
    elif media_type == "video":
        base_settings_payload["video_length"] = final_frames
        effective_sw_size = int(sliding_window_size or wan.get("sliding_window_size") or 121)
        effective_sw_overlap = int(sliding_window_overlap or wan.get("sliding_window_overlap") or 17)
        if final_frames and final_frames > effective_sw_size:
            base_settings_payload["sliding_window_size"] = effective_sw_size
            base_settings_payload["sliding_window_overlap"] = min(effective_sw_overlap, max(5, effective_sw_size // 4))
        if ref_img and end_img:
            base_settings_payload["image_start"] = str(ref_img)
            base_settings_payload["image_end"] = str(end_img)
            base_settings_payload["image_prompt_type"] = "SE"
        elif ref_img:
            base_settings_payload["image_start"] = str(ref_img)
            base_settings_payload["image_prompt_type"] = "S"
        if in_vid:
            base_settings_payload["video_source"] = str(in_vid)
            base_settings_payload["image_prompt_type"] = (base_settings_payload.get("image_prompt_type") or "") + "V"
            if denoise_strength is not None:
                base_settings_payload["input_video_strength"] = max(0.1, min(1.0, float(denoise_strength)))
        if in_aud:
            base_settings_payload["audio_guide"] = str(in_aud)
            base_settings_payload["audio_prompt_type"] = "A"
    else:
        if ref_img:
            # Image modification / reference-guided image generation in Wan2GP (Flux Kontext, Qwen Image Edit, etc.)
            base_settings_payload["image_refs"] = [str(ref_img)]
            base_settings_payload["image_start"] = str(ref_img)
            base_settings_payload["image_prompt_type"] = "S"
            if denoise_strength is not None:
                base_settings_payload["denoising_strength"] = max(0.1, min(1.0, float(denoise_strength)))

    work_dir: Optional[Path] = None
    try:
        attempts: List[Dict[str, Any]] = [
            {
                "label": "primary",
                "prompt": final_prompt,
                "resolution": final_resolution,
                "num_inference_steps": final_steps,
            }
        ]
        if media_type == "image":
            retry_resolution = (
                _draw_things_low_memory_resolution(final_resolution)
                if engine == "draw_things" else _low_memory_image_resolution(final_resolution)
            ) or final_resolution
            retry_prompt = _low_memory_image_prompt(prompt, final_prompt)
            retry_steps = min(final_steps, 6)
            if (
                retry_resolution != final_resolution
                or retry_prompt != final_prompt
                or retry_steps != final_steps
                or (engine == "wan2gp" and wan_supports_option(wan, "--profile"))
            ):
                attempts.append(
                    {
                        "label": "low-memory-retry",
                        "prompt": retry_prompt,
                        "resolution": retry_resolution,
                        "num_inference_steps": retry_steps,
                    }
                )

        job_id = datetime.now().strftime("%Y%m%d_%H%M%S")
        retry_notes: List[str] = []
        allowed_extensions = (
            IMAGE_OUTPUT_EXTENSIONS if media_type == "image"
            else AUDIO_OUTPUT_EXTENSIONS if media_type == "audio"
            else VIDEO_OUTPUT_EXTENSIONS
        )
        ace_step = media_type == "audio" and _is_ace_step_model(app_dir, final_model_type)

        for attempt_index, attempt in enumerate(attempts):
            attempt_prompt = str(attempt["prompt"])
            attempt_resolution = str(attempt["resolution"])
            attempt_steps = int(attempt["num_inference_steps"])
            attempt_settings_recorded = {
                "model_type": final_model_type,
                "resolution": attempt_resolution,
                "num_inference_steps": attempt_steps,
                "video_length": final_frames,
                "seed": final_seed,
            }

            # Create temporary folders & config files
            work_dir_name = job_id if attempt_index == 0 else f"{job_id}_retry{attempt_index}"
            work_dir = _unique_work_dir(OUTPUT_DIR / work_dir_name)
            work_dir.mkdir(parents=True, exist_ok=True)

            output_dir = work_dir / "output"
            output_dir.mkdir(parents=True, exist_ok=True)

            if engine == "draw_things":
                width, height = _draw_things_dimensions(attempt_resolution)
                extension = ".png" if media_type == "image" else ".mov"
                generated_path = output_dir / f"autoyou_{job_id}_{attempt_index}{extension}"
                command = _draw_things_generation_command(
                    draw_things_cli,
                    final_model_type,
                    attempt_prompt,
                    generated_path,
                    media_type,
                    attempt_resolution,
                    attempt_steps,
                    final_frames,
                    final_seed,
                    draw_things_models_dir,
                    download_missing=bool(wan.get("allow_model_downloads")),
                )
                attempt_settings_recorded["resolution"] = f"{width}x{height}"
            else:
                settings_payload = dict(base_settings_payload)
                if media_type == "audio":
                    settings_payload["num_inference_steps"] = attempt_steps
                    if ace_step:
                        # ACE-Step: lyrics go in `prompt`, the style caption in `alt_prompt`.
                        settings_payload["prompt"] = (lyrics or "").strip() or "[Instrumental]"
                        settings_payload["alt_prompt"] = attempt_prompt
                    else:
                        settings_payload["prompt"] = (lyrics or "").strip() or attempt_prompt
                        if lyrics and lyrics.strip():
                            settings_payload["alt_prompt"] = attempt_prompt
                else:
                    settings_payload.update(
                        {
                            "prompt": attempt_prompt,
                            "resolution": attempt_resolution,
                            "num_inference_steps": attempt_steps,
                        }
                    )
                settings_path = work_dir / "wan2gp-settings.json"
                with settings_path.open("w", encoding="utf-8") as f:
                    json.dump(settings_payload, f, indent=2)
                attempt_config = dict(wan, _low_memory_retry=attempt_index > 0)
                command = wan_generation_command(python, settings_path, output_dir, runtime, attempt_config)

            generation_timeout = float(wan.get("generation_timeout_seconds", 0))
            if not math.isfinite(generation_timeout) or generation_timeout < 0:
                raise ValueError("Generation timeout must be nonnegative; 0 allows long-running generation.")
            last_progress_at = 0.0

            def record_progress(stream: str, text: str) -> None:
                nonlocal last_progress_at
                now = time.monotonic()
                if history_item_id and now - last_progress_at >= 1:
                    lines = [line.strip() for line in re.split(r"[\r\n]+", text) if line.strip()]
                    if lines:
                        update_history_status(history_item_id, "generating", progress_message=lines[-1][-240:])
                        last_progress_at = now

            def record_heartbeat(elapsed: float) -> None:
                if history_item_id and time.monotonic() - last_progress_at >= 30:
                    update_history_status(history_item_id, "generating", progress_message=f"The local engine worker is still running ({int(elapsed)} seconds); waiting for its next progress update.")

            completed = run_owned_media_process(
                command, cwd=work_dir if engine == "draw_things" else app_dir,
                env=_external_python_subprocess_env(), timeout=generation_timeout,
                work_dir=work_dir, on_output=record_progress,
                on_heartbeat=record_heartbeat,
                on_started=(lambda pid: update_history_status(
                    history_item_id, "generating", worker_pid=pid,
                    progress_message="Loading the model and generating media.",
                )) if history_item_id else None,
            )
            _write_process_logs(work_dir, command, completed)

            if completed.returncode != 0:
                failure_kind = _process_failure_kind(completed)
                if (
                    attempt_index + 1 < len(attempts)
                    and (
                        failure_kind == "out_of_memory"
                        or (
                            failure_kind == "native_allocator_crash" and engine == "wan2gp"
                            and wan_supports_option(wan, "--ram-allocator")
                        )
                    )
                ):
                    next_attempt = attempts[attempt_index + 1]
                    reason = (
                        "The native CPU memory allocator crashed"
                        if failure_kind == "native_allocator_crash" else
                        f"{('Draw Things' if engine == 'draw_things' else 'Wan2GP')} reported memory pressure"
                    )
                    note = (
                        f"{reason}; logs were saved in {work_dir}. "
                        f"Retrying image generation at {next_attempt['resolution']} with a shorter prompt"
                    )
                    if engine == "wan2gp" and wan_supports_option(wan, "--profile"):
                        note += ", streaming model weights with the low-memory profile"
                    note += "."
                    retry_notes.append(note)
                    if history_item_id:
                        update_history_status(
                            history_item_id,
                            "generating",
                            note,
                            optimized_prompt=str(next_attempt["prompt"]),
                            settings={
                                "model_type": final_model_type,
                                "resolution": str(next_attempt["resolution"]),
                                "num_inference_steps": int(next_attempt["num_inference_steps"]),
                                "video_length": final_frames,
                                "seed": final_seed,
                            },
                        )
                    _cleanup_generation_payloads(work_dir)
                    _seal_generation_work_dir(work_dir)
                    continue

                err_msg = (
                    f"{('Draw Things local inference' if engine == 'draw_things' else 'Wan2GP generation')} failed with exit code {completed.returncode}. "
                    f"{_process_failure_summary(completed)} "
                    f"Diagnostic logs were saved in {work_dir}."
                )
                if retry_notes:
                    err_msg = "\n".join(retry_notes) + "\n" + err_msg
                if history_item_id:
                    update_history_status(history_item_id, "failed", err_msg)
                _seal_generation_work_dir(work_dir)
                return {"status": "error", "message": err_msg, "failure_kind": failure_kind,
                        "runtime_repair_required": failure_kind in {"native_crash", "native_allocator_crash"}}

            files = [
                candidate
                for candidate in output_dir.glob("*")
                if candidate.is_file() and candidate.suffix.lower() in allowed_extensions
            ]

            if not files:
                err_msg = (
                    f"{('Draw Things' if engine == 'draw_things' else 'Wan2GP')} exited successfully but no {media_type} output file was detected in {output_dir}. "
                    "The selected model may be missing or may not support this media type. "
                    f"Logs were saved in {work_dir}.\nSTDOUT tail:\n{_tail_text(completed.stdout)}\n"
                    f"STDERR tail:\n{_tail_text(completed.stderr)}"
                )
                if retry_notes:
                    err_msg = "\n".join(retry_notes) + "\n" + err_msg
                if history_item_id:
                    update_history_status(history_item_id, "failed", err_msg)
                _seal_generation_work_dir(work_dir)
                return {"status": "error", "message": err_msg}

            # Select the latest or best file
            result_file = sorted(files, key=lambda p: p.stat().st_mtime)[-1]
            if media_type == "image":
                from PIL import Image
                with Image.open(result_file) as image:
                    image.verify()

            # Copy to local workspace storage
            permanent_dir = OUTPUT_DIR / media_output_folder(media_type)
            permanent_dir.mkdir(parents=True, exist_ok=True)

            final_file_path = permanent_dir / result_file.name
            from shared import content_files
            content_files.copy(result_file, final_file_path)
            _seal_generation_work_dir(work_dir)

            # Keep encrypted diagnostics available after a successful job.
            try:
                _cleanup_generation_payloads(work_dir)
            except OSError:
                pass

            # Update or create history entry
            if history_item_id:
                update_history_status(
                    history_item_id,
                    "completed",
                    None,
                    optimized_prompt=attempt_prompt,
                    file_path=str(final_file_path),
                    file_name=result_file.name,
                    settings=attempt_settings_recorded,
                )
                item_id = history_item_id
            else:
                item_id = save_history_item(
                    media_type=media_type,
                    original_prompt=prompt,
                    optimized_prompt=attempt_prompt,
                    file_path=str(final_file_path),
                    file_name=result_file.name,
                    settings=attempt_settings_recorded,
                    status="completed"
                )

            message = f"Successfully generated {media_type} and saved to history."
            if retry_notes:
                message += f" {('Draw Things' if engine == 'draw_things' else 'Wan2GP')} recovered with a low-memory retry."

            return {
                "status": "success",
                "item_id": item_id,
                "media_type": media_type,
                "file_path": str(final_file_path),
                "file_name": result_file.name,
                "optimized_prompt": attempt_prompt,
                "model_warning": model_warning,
                "retry_attempted": bool(retry_notes),
                "message": message
            }

        err_msg = "No Wan2GP generation attempt was available."
        if history_item_id:
            update_history_status(history_item_id, "failed", err_msg)
        return {"status": "error", "message": err_msg}
        
    except SecureStorageError:
        raise
    except Exception as e:
        if work_dir is not None:
            try:
                _seal_generation_work_dir(work_dir)
            except Exception:
                pass
        err_msg = f"Unexpected error during subprocess execution: {str(e)}"
        if history_item_id:
            update_history_status(history_item_id, "failed", err_msg)
        return {"status": "error", "message": err_msg}
