# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# AI/ML training use prohibited without written authorization; see LICENSE.

"""Prepare the model set used by a native AutoYou desktop installation."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback
from typing import Callable

import httpx

from shared.local_model_policy import LARGE as QWEN_MODEL, MODEL_DOWNLOAD_BYTES, starter_model
from shared.platform_runtime import get_model_data_dir

OLLAMA_API_BASE = "http://127.0.0.1:11434"
ProgressFn = Callable[[str], None]


def _default_reporter(message: str) -> None:
    print(message, flush=True)


def _configure_model_paths() -> Path:
    root = get_model_data_dir("AutoYou")
    os.environ.setdefault("AUTOYOU_MODEL_DATA_DIR", str(root))
    os.environ.setdefault("AUTOYOU_TTS_MODEL_DIR", str(root / "tts"))
    return root


def _progress_percent(done: int, total: int) -> int | None:
    if total <= 0:
        return None
    return max(0, min(100, int(done * 100 / total)))


def _download_ollama(progress: ProgressFn, model_root: Path) -> str:
    from shared import ollama_installer

    plan = ollama_installer.install_plan()
    executable = ollama_installer.find_ollama_executable(plan=plan)
    if executable:
        progress(f"Ollama is installed: {executable}")
        return executable
    if plan.manual:
        raise RuntimeError("Ollama must be installed manually on this system before the model can be loaded.")

    download_root = model_root / "setup-downloads"
    download_root.mkdir(parents=True, exist_ok=True)
    archive = download_root / plan.filename
    last_report = {"time": 0.0, "percent": -1}

    def report_download(done: int, total: int) -> None:
        percent = _progress_percent(done, total)
        now = time.monotonic()
        if percent is not None and (percent != last_report["percent"] or now - last_report["time"] >= 5):
            progress(f"Downloading Ollama installer: {percent}%")
            last_report.update(time=now, percent=percent)

    progress("Downloading the signed per-user Ollama installer")
    ollama_installer.download_file(plan.url, archive, progress=report_download)
    try:
        executable = str(ollama_installer.install_downloaded(plan, archive))
    finally:
        archive.unlink(missing_ok=True)
    progress("Ollama installed for the current Windows user")
    return executable


def _ollama_ready(timeout: float = 75.0) -> bool:
    deadline = time.monotonic() + timeout
    with httpx.Client(timeout=2.0) as client:
        while time.monotonic() < deadline:
            try:
                response = client.get(f"{OLLAMA_API_BASE}/api/version")
                if response.status_code < 500:
                    return True
            except httpx.HTTPError:
                pass
            time.sleep(1.0)
    return False


def prepare_ollama_model(progress: ProgressFn = _default_reporter) -> str:
    """Install/start Ollama as needed, then pull the selected local model."""
    if os.getenv("AUTOYOU_TEST_ROOT", "").strip():
        raise RuntimeError("Full Ollama downloads are disabled while AUTOYOU_TEST_ROOT is set.")

    model = starter_model()
    model_root = _configure_model_paths()
    progress(f"Model storage: {model_root}")
    progress(f"Checking for {model} in Ollama")
    try:
        with httpx.Client(timeout=2.0) as client:
            response = client.get(f"{OLLAMA_API_BASE}/api/tags")
            response.raise_for_status()
            data = response.json()
    except httpx.HTTPError:
        data = None

    installed = {
        str(entry.get("name") or "").casefold()
        for entry in (data or {}).get("models", [])
        if isinstance(entry, dict)
    }
    if model.casefold() in installed or f"{model}:latest".casefold() in installed:
        progress(f"{model} is already installed")
        return model

    ollama_executable = _download_ollama(progress, model_root)
    if not _ollama_ready(timeout=0.25):
        progress("Starting local Ollama service")
        from shared.ollama_installer import launch_ollama

        launch_ollama(ollama_executable)
        if not _ollama_ready():
            raise RuntimeError("Ollama did not start. Retry model setup from the AutoYou Start menu folder.")

    from shared.local_ai_setup import pull_model

    last_report = {"time": 0.0, "percent": -1}

    def report_pull(done: int, total: int, status: str) -> None:
        percent = _progress_percent(done, total)
        now = time.monotonic()
        if status and (now - last_report["time"] >= 5 or percent != last_report["percent"]):
            label = f"Pulling {model}: {percent}%" if percent is not None else f"Pulling {model}: {status}"
            progress(label)
            last_report.update(time=now, percent=percent if percent is not None else -1)

    size = MODEL_DOWNLOAD_BYTES.get(model.casefold())
    estimate = f" (about {size / 1e9:g} GB)" if size else ""
    progress(f"Downloading {model} through Ollama{estimate}")
    pull_model(
        OLLAMA_API_BASE,
        model,
        progress=report_pull,
        cancelled=lambda: False,
    )
    progress(f"{model} is ready")
    return model


def prepare_speech_models(progress: ProgressFn = _default_reporter) -> dict[str, str]:
    model_name = str(os.getenv("AUTOYOU_STT_MODEL", "base") or "base").strip() or "base"
    _configure_model_paths()

    from shared.platform_runtime import configure_whisper_cache_environment

    whisper_cache = configure_whisper_cache_environment() / "hub"
    whisper_cache.mkdir(parents=True, exist_ok=True)
    progress(f"Preparing multilingual Faster Whisper {model_name} STT")
    from faster_whisper import WhisperModel

    whisper_model = WhisperModel(
        model_name,
        device="cpu",
        compute_type="int8",
        download_root=str(whisper_cache),
    )
    del whisper_model

    progress("Preparing Supertonic 3 multilingual Auto TTS")
    from shared.native_tts import ensure_model, model_installed, model_root

    tts_path = ensure_model("supertonic-3")
    if not model_installed("supertonic-3"):
        raise RuntimeError("Supertonic 3 did not pass its installed-file checks")

    return {
        "stt_model": model_name,
        "stt_cache": str(whisper_cache),
        "tts_model": "supertonic-3",
        "tts_model_root": str(model_root()),
        "tts_path": str(tts_path),
        "system_voice": "Windows Speech API" if sys.platform == "win32" else "system speech provider",
    }


def prepare_media_models(progress: ProgressFn = _default_reporter) -> dict[str, str]:
    """Install the portable image/video engine and checksum-pinned models."""
    from autoyou_agents.media_generation_agent.engine_install import (
        install_native_engine,
        install_portable_image_model,
        install_portable_video_models,
    )
    from autoyou_agents.media_generation_agent.media_generation_tool import (
        _wan2gp_config_path,
        get_wan2gp_config,
        save_wan2gp_config,
    )

    model_root = _configure_model_paths()
    engine_root = model_root / "media-engine"
    existing_config = get_wan2gp_config()
    config_was_saved = _wan2gp_config_path().is_file()
    models_dir = Path(existing_config.get("sdcpp_models_dir") or model_root / "media").expanduser()
    models_dir.mkdir(parents=True, exist_ok=True)

    def run_step(label: str, command: list[str], cwd: Path) -> None:
        progress(label)
        subprocess.run(command, cwd=cwd, check=True)

    progress("Installing the Windows image/video inference engine")
    patch = install_native_engine("sdcpp", engine_root, run_step)
    progress("Downloading checksum-verified Stable Diffusion 1.5 image weights (about 4.3 GB)")
    image_model = install_portable_image_model(models_dir)
    progress("Downloading checksum-verified Wan 2.1 T2V 1.3B video weights (about 6.4 GB)")
    video = install_portable_video_models(models_dir)

    def configured_model(key: str, default: str) -> str:
        value = str(existing_config.get(key) or "").strip()
        candidate = Path(value).expanduser() if value else Path()
        if value and not candidate.is_file():
            candidate = models_dir / value
        return value if value and candidate.is_file() else default

    configured_cli = str(existing_config.get("sdcpp_cli") or "").strip()
    if not configured_cli or not Path(configured_cli).expanduser().is_file():
        configured_cli = patch["sdcpp_cli"]
    config = {
        **patch,
        "engine": str(existing_config.get("engine") or "sdcpp") if config_was_saved else "sdcpp",
        "allow_model_downloads": bool(existing_config.get("allow_model_downloads")) if config_was_saved else False,
        "sdcpp_cli": configured_cli,
        "sdcpp_models_dir": str(models_dir),
        "sdcpp_image_model": configured_model("sdcpp_image_model", image_model),
        "sdcpp_video_model": configured_model("sdcpp_video_model", video["diffusion_model"]),
        "sdcpp_video_vae": configured_model("sdcpp_video_vae", video["vae"]),
        "sdcpp_video_text_encoder": configured_model("sdcpp_video_text_encoder", video["text_encoder"]),
    }
    save_wan2gp_config(config)
    return {
        "media_engine": "stable-diffusion.cpp",
        "media_cli": patch["sdcpp_cli"],
        "image_model": str(models_dir / image_model),
        "video_model": str(models_dir / video["diffusion_model"]),
        "video_vae": str(models_dir / video["vae"]),
        "video_text_encoder": str(models_dir / video["text_encoder"]),
    }


def prepare_models(
    *,
    include_ollama: bool = False,
    include_media: bool = False,
    progress: ProgressFn = _default_reporter,
) -> dict[str, str]:
    result: dict[str, str] = {}
    if include_ollama:
        result["ollama_model"] = prepare_ollama_model(progress)
    result.update(prepare_speech_models(progress))
    if include_media:
        result.update(prepare_media_models(progress))
    return result


def model_setup_log_path() -> Path:
    explicit = str(os.getenv("AUTOYOU_MODEL_SETUP_LOG", "")).strip()
    if explicit and not os.getenv("AUTOYOU_TEST_ROOT"):
        return Path(explicit).expanduser().resolve()
    test_root = str(os.getenv("AUTOYOU_TEST_ROOT", "")).strip()
    if test_root:
        return Path(test_root).expanduser().resolve() / "AutoYou" / "setup" / "model-preload.log"
    local_appdata = os.getenv("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local_appdata) / "AutoYou" / "setup" / "model-preload.log"


def run_full_model_setup_cli() -> int:
    """Run full setup and keep visible progress in a per-user log for Setup."""
    log_path = model_setup_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    mirror_to_stdout = sys.stdout is not None
    setup_stream = log_path.open("a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = setup_stream
    if sys.stderr is None:
        sys.stderr = setup_stream

    def report(message: str) -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}"
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        if mirror_to_stdout:
            try:
                print(line, flush=True)
            except OSError:
                pass

    try:
        if os.getenv("AUTOYOU_TEST_ROOT", "").strip():
            raise RuntimeError("Full model downloads are disabled while AUTOYOU_TEST_ROOT is set.")
        log_path.write_text("AutoYou full local model setup\n", encoding="utf-8")
        report("Starting full local model setup")
        report(f"Expected model data location: {get_model_data_dir('AutoYou')}")
        report(f"Required downloads: {starter_model()}, Whisper Base, Supertonic 3, Stable Diffusion 1.5, Wan 2.1")
        report("Available Windows system voices are provided by Windows")
        result = prepare_models(include_ollama=True, include_media=True, progress=report)
        report("All requested local models and media tools are ready")
        report(json.dumps(result, ensure_ascii=True, sort_keys=True))
        return 0
    except BaseException as exc:
        report(f"ERROR: {exc}")
        try:
            with log_path.open("a", encoding="utf-8") as handle:
                handle.write(traceback.format_exc())
        except OSError:
            pass
        return 1


__all__ = [
    "QWEN_MODEL",
    "model_setup_log_path",
    "prepare_media_models",
    "prepare_models",
    "prepare_ollama_model",
    "prepare_speech_models",
    "run_full_model_setup_cli",
]
