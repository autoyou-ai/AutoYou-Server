"""Native setup works independently of the packaged server's Python and PATH."""

import hashlib
import io
import json
from pathlib import Path
import zipfile

import pytest

from autoyou_agents.media_generation_agent import engine_install as setup
from autoyou_agents.media_generation_agent import media_generation_tool as media
from autoyou_agents.media_generation_agent import agent as agent


@pytest.mark.parametrize("system,machine,name", [
    ("Windows", "AMD64", "sd-master-bin-win-cpu-x64.zip"),
    ("Darwin", "arm64", "sd-master-bin-Darwin-macOS-26-arm64.zip"),
])
def test_native_asset_selection_avoids_driver_specific_binaries(system, machine, name):
    assets = [{"name": "sd-master-bin-win-cuda12-x64.zip"}, {"name": name}]
    assert setup.select_sdcpp_asset(assets, system, machine) == assets[1]


def test_windows_native_asset_selection_prefers_vulkan_when_the_runtime_is_available():
    assets = [
        {"name": "sd-master-bin-win-cpu-x64.zip"},
        {"name": "sd-master-bin-win-vulkan-x64.zip"},
    ]

    assert setup.select_sdcpp_asset(assets, "Windows", "AMD64", prefer_vulkan=True) == assets[1]
    assert setup.select_sdcpp_asset(assets, "Windows", "AMD64", prefer_vulkan=False) == assets[0]


@pytest.mark.parametrize("system,machine,tag", [
    ("Windows", "arm64", "win_arm64"), ("Windows", "amd64", "win_amd64"),
    ("Windows", "x86", "win32"), ("Darwin", "arm64", "macosx_12_0_arm64"),
    ("Darwin", "x86_64", "macosx_10_13_x86_64"),
    ("Linux", "aarch64", "manylinux_2_28_aarch64"),
    ("Linux", "x86_64", "manylinux_2_28_x86_64"),
])
def test_video_tool_download_matches_the_operating_system_and_cpu(monkeypatch, system, machine, tag):
    monkeypatch.setattr(setup.platform, "libc_ver", lambda: ("glibc", "2.31"))
    assert setup.ffmpeg_wheel_tag(system, machine) == tag


def test_unsupported_video_tool_download_gives_a_prerequisite_instead_of_using_the_wrong_binary(monkeypatch):
    monkeypatch.setattr(setup.platform, "libc_ver", lambda: ("musl", "1.2.5"))
    with pytest.raises(RuntimeError, match="distribution's package manager"):
        setup.ffmpeg_wheel_tag("Linux", "aarch64")
    with pytest.raises(RuntimeError, match="operating system and CPU"):
        setup.ffmpeg_wheel_tag("Windows", "synthetic-cpu")


@pytest.mark.parametrize("system,machine,adapters", [
    ("Windows", "amd64", [("nvidia", "Synthetic NVIDIA GPU", "", "581.57", "8.9")]),
    ("Linux", "aarch64", [("nvidia", "Synthetic GB10", "", "580.00", "12.1")]),
    ("Windows", "amd64", [("amd", "Synthetic AMD GPU", "gfx1151", "", "")]),
    ("Linux", "x86_64", [("amd", "Synthetic AMD GPU", "gfx1100", "", "")]),
])
def test_media_install_uses_the_shared_hardware_wheel_selector(monkeypatch, system, machine, adapters):
    from shared import torch_wheel_selection as wheels
    from autoyou_agents.media_generation_agent import engines

    inventory = wheels.GpuInventory(system, machine, tuple(wheels.GpuAdapter(*values) for values in adapters))
    monkeypatch.setattr(wheels, "detect_gpus_cached", lambda: inventory)
    monkeypatch.delenv(wheels.TORCH_BACKEND_ENV, raising=False)
    monkeypatch.delenv("AUTOYOU_TORCH_ROCM_ARCH", raising=False)
    expected = wheels.select_torch_plan(inventory)
    command = engines.build_gpu_torch_install_command(Path("synthetic-python"))
    assert command[:3] == ["synthetic-python", "-m", "pip"]
    assert command[3:] == expected.pip_args()


def test_amd_discovery_uses_the_shared_adapter_inventory(monkeypatch):
    from shared import torch_wheel_selection as wheels
    from autoyou_agents.media_generation_agent import engines

    inventory = wheels.GpuInventory("Windows", "amd64", (wheels.GpuAdapter("amd", "Synthetic AMD GPU", arch="gfx1151"),))
    monkeypatch.setattr(wheels, "detect_gpus_cached", lambda: inventory)
    monkeypatch.setattr(engines.shutil, "which", lambda name: None)
    detected = engines._detect_amd_details()
    assert detected["present"]
    assert detected["targets"] == ["gfx1151"]


@pytest.mark.parametrize("system,machine", [("Linux", "x86_64"), ("Linux", "aarch64"), ("Darwin", "x86_64"), ("Windows", "arm64")])
def test_other_platforms_build_locally_instead_of_loading_an_incompatible_binary(system, machine):
    assert setup.select_sdcpp_asset([{"name": "sd-bin-win-cpu-x64.zip"}], system, machine) is None


def test_linux_source_build_uses_the_machines_cores(monkeypatch, tmp_path):
    """WSL and Docker build sd-cli from source; a fixed --parallel 2 took minutes on a 32-thread host."""
    monkeypatch.setattr(setup.platform, "system", lambda: "Linux")
    monkeypatch.setattr(setup.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(setup.shutil, "which", lambda tool: f"/usr/bin/{tool}" if tool in {"git", "cmake", "c++"} else None)
    # The build must use what native_build_jobs() decides; the real function is checked
    # against this machine below, since the stub's 31 exceeds the cores of smaller hosts.
    real_build_jobs = setup.native_build_jobs
    monkeypatch.setattr(setup, "native_build_jobs", lambda: 31)
    monkeypatch.delenv("VULKAN_SDK", raising=False)

    class Release:
        def __enter__(self):
            return io.BytesIO(b'{"assets": []}')

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(setup.urllib.request, "urlopen", lambda *args, **kwargs: Release())
    steps = []

    def run_step(step, command, cwd):
        steps.append((step, command))
        if step == "Cloning stable-diffusion.cpp":
            (tmp_path / "source").mkdir()
            (tmp_path / "source" / "CMakeLists.txt").write_text("")
        if step == "Building native inference":
            (tmp_path / "build" / "bin").mkdir(parents=True)
            (tmp_path / "build" / "bin" / "sd-cli").write_text("")

    patch = setup.install_native_engine("sdcpp", tmp_path, run_step)

    build = next(command for step, command in steps if step == "Building native inference")
    assert build[-2:] == ["--parallel", "31"]
    assert patch["sdcpp_cli"] == str(tmp_path / "build" / "bin" / "sd-cli")
    assert 1 <= real_build_jobs() <= max(1, (setup.os.cpu_count() or 2))


def test_stable_diffusion_cpp_vulkan_handle_comparison_is_portable(tmp_path):
    vulkan_dir = tmp_path / "ggml" / "src" / "ggml-vulkan"
    vulkan_dir.mkdir(parents=True)
    vulkan_source = vulkan_dir / "ggml-vulkan.cpp"
    vulkan_source.write_text(
        "if (device == VK_NULL_HANDLE) { cleanup(); }\n"
        "    const bool layer_settings = ggml_vk_instance_layer_settings_available();\n"
        "    VkBool32 enable_best_practice = layer_settings;\n"
        "    std::vector<vk::LayerSettingEXT> settings = {\n"
        "        {\n"
        "            \"VK_LAYER_KHRONOS_validation\",\n"
        "            \"validate_best_practices\",\n"
        "            vk::LayerSettingTypeEXT::eBool32,\n"
        "            1,\n"
        "            &enable_best_practice\n"
        "        },\n"
        "    };\n"
        "    vk::LayerSettingsCreateInfoEXT layer_setting_info(settings);\n"
        "    vk::InstanceCreateInfo instance_create_info(vk::InstanceCreateFlags{}, &app_info, layers, extensions, &layer_setting_info);",
        encoding="utf-8",
    )

    assert setup._patch_sdcpp_vulkan_null_handle_comparison(tmp_path)
    patched = vulkan_source.read_text(encoding="utf-8")
    assert "if (static_cast<VkDevice>(device) == VK_NULL_HANDLE)" in patched
    assert "#if defined(VK_EXT_layer_settings)" in patched
    assert "vk::InstanceCreateInfo instance_create_info(vk::InstanceCreateFlags{}, &app_info, layers, extensions, nullptr);" in patched
    assert not setup._patch_sdcpp_vulkan_null_handle_comparison(tmp_path)


def test_download_checks_the_official_digest_and_removes_partial_files(monkeypatch, tmp_path):
    data = b"synthetic engine"
    monkeypatch.setattr(setup.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(data))
    asset = {"browser_download_url": "https://github.com/example/engine/releases/download/v1/cli", "size": len(data), "digest": "sha256:" + "0" * 64}
    destination = tmp_path / "engine"
    with pytest.raises(RuntimeError, match="SHA-256"):
        setup.download_release_asset(asset, destination, "example/engine")
    assert not destination.exists()
    asset["digest"] = "sha256:" + hashlib.sha256(data).hexdigest()
    setup.download_release_asset(asset, destination, "example/engine")
    assert destination.read_bytes() == data


@pytest.mark.parametrize("member", ["../outside", "/outside", "C:/outside", "..\\outside"])
def test_engine_archive_cannot_escape_staging(tmp_path, member):
    archive = tmp_path / "engine.zip"
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr(member, b"synthetic")
    with pytest.raises(RuntimeError, match="unsafe"):
        setup.extract_release(archive, tmp_path / "staging")
    assert not (tmp_path / "outside").exists()


def test_model_downloads_remain_opt_in_and_use_local_inference(tmp_path):
    args = ("synthetic-cli", "synthetic-model", "synthetic prompt", tmp_path / "out.png", "image", "512x512", 4, None, 1)
    offline = media._draw_things_generation_command(*args)
    assert "--offline" in offline and "--download-missing" not in offline
    approved = media._draw_things_generation_command(*args, download_missing=True)
    assert "--download-missing" in approved and "--offline" not in approved
    assert "--local" in approved


def test_image_readiness_does_not_claim_video_is_installed(monkeypatch, tmp_path):
    cli = tmp_path / "synthetic-cli"
    cli.write_text("synthetic executable")
    cli.chmod(0o755)
    monkeypatch.setattr(media.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(media.platform, "machine", lambda: "arm64")
    config = {"draw_things_cli": str(cli), "draw_things_models_dir": str(tmp_path), "draw_things_image_model": "image.ckpt", "draw_things_video_model": "video.ckpt"}
    (tmp_path / "image.ckpt").touch()
    status = media.draw_things_environment_status(config)
    assert status["ready"] and status["image_ready"]
    assert not status["video_ready"]
    (tmp_path / "video.ckpt").touch()
    assert media.draw_things_environment_status(config)["video_ready"]


def test_approved_setup_ensures_both_models_before_saving_configuration(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from autoyou_agents.media_generation_agent import engines

    monkeypatch.setattr(engines.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(engines.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(engines, "_media_data_dir", lambda: tmp_path)
    monkeypatch.setattr(engines, "_ENGINE_INSTALL_STATES", {})
    monkeypatch.setattr(media, "get_wan2gp_config", lambda: {"draw_things_image_model": "synthetic-image", "draw_things_models_dir": str(tmp_path / "models")})
    monkeypatch.setattr(setup, "install_native_engine", lambda *args: {"draw_things_cli": "synthetic-cli", "draw_things_models_dir": str(tmp_path / "default-models")})
    monkeypatch.setattr(engines.threading, "Thread", lambda target, **kwargs: SimpleNamespace(start=target))
    commands, saved = [], []
    monkeypatch.setattr(engines, "_run_managed_step", lambda engine, step, command, cwd: commands.append(command))
    engines.start_managed_engine_install("draw_things", on_config_update=saved.append, download_models=True)
    assert engines.get_engine_install_status("draw_things")["status"] == "completed"
    assert [command[command.index("--model") + 1] for command in commands] == ["synthetic-image", "wan_v2.1_1.3b_480p_q8p.ckpt"]
    assert saved[0]["draw_things_video_model"] == "wan_v2.1_1.3b_480p_q8p.ckpt"
    assert saved[0]["allow_model_downloads"] is True


def test_portable_model_install_verifies_before_replacing_existing_weights(monkeypatch, tmp_path):
    existing = tmp_path / "v1-5-pruned-emaonly.safetensors"
    existing.write_bytes(b"synthetic existing model")
    def failed_download(asset, staging, repo):
        raise RuntimeError("Synthetic checksum failure")
    monkeypatch.setattr(setup, "download_release_asset", failed_download)
    with pytest.raises(RuntimeError, match="checksum failure"):
        setup.install_portable_image_model(tmp_path)
    assert existing.read_bytes() == b"synthetic existing model"


def test_portable_video_model_installer_reuses_verified_local_weight(monkeypatch, tmp_path):
    payload = b"synthetic video model"
    asset = {
        "repo": "hf:Comfy-Org/Wan-2.1",
        "filename": "synthetic-video.safetensors",
        "browser_download_url": "https://huggingface.co/Comfy-Org/Wan-2.1/resolve/abc/synthetic-video.safetensors",
        "digest": "sha256:" + hashlib.sha256(payload).hexdigest(),
        "size": len(payload),
    }
    calls = []

    def fake_download(model_asset, destination, repo):
        calls.append((model_asset, repo))
        destination.write_bytes(payload)

    monkeypatch.setattr(setup, "WAN21_VIDEO_MODELS", {"diffusion_model": asset})
    monkeypatch.setattr(setup, "download_release_asset", fake_download)
    assert setup.install_portable_video_models(tmp_path) == {"diffusion_model": asset["filename"]}
    assert setup.install_portable_video_models(tmp_path) == {"diffusion_model": asset["filename"]}
    assert len(calls) == 1
    assert calls[0][1] == asset["repo"]
    assert (tmp_path / asset["filename"]).read_bytes() == payload


def test_embedded_media_preparation_preserves_saved_engine_and_verified_models(monkeypatch, tmp_path):
    from scripts import prepare_embedded_models
    from shared import embedded_model_setup
    from autoyou_agents.media_generation_agent import engines

    models_dir = tmp_path / "custom-models"
    models_dir.mkdir()
    saved = tmp_path / "video.json"
    saved.touch()
    custom_cli = tmp_path / "custom-sd-cli"
    custom_cli.touch()
    custom_image = "custom-image.safetensors"
    custom_video = "custom-video.safetensors"
    custom_vae = "custom-vae.safetensors"
    custom_text = "custom-text.gguf"
    for name in (custom_image, custom_video, custom_vae, custom_text):
        (models_dir / name).touch()
    current = {
        "engine": "wan2gp",
        "allow_model_downloads": True,
        "sdcpp_cli": str(custom_cli),
        "sdcpp_models_dir": str(models_dir),
        "sdcpp_image_model": custom_image,
        "sdcpp_video_model": custom_video,
        "sdcpp_video_vae": custom_vae,
        "sdcpp_video_text_encoder": custom_text,
    }
    installs = []
    config_updates = []

    def install_engine(engine, root, run_step):
        installs.append(engine)
        return {"sdcpp_cli": str(custom_cli), "sdcpp_models_dir": str(models_dir), "engine": engine}

    monkeypatch.setattr(embedded_model_setup, "get_model_data_dir", lambda app_name="AutoYou": tmp_path / "models")
    monkeypatch.setattr(media, "_wan2gp_config_path", lambda: saved)
    monkeypatch.setattr(media, "get_wan2gp_config", lambda: current)
    monkeypatch.setattr(media, "save_wan2gp_config", config_updates.append)
    monkeypatch.setattr(setup, "install_native_engine", install_engine)
    monkeypatch.setattr(setup, "install_portable_image_model", lambda path: "default-image.safetensors")
    monkeypatch.setattr(setup, "install_portable_video_models", lambda path: {
        "diffusion_model": "default-video.safetensors",
        "vae": "default-vae.safetensors",
        "text_encoder": "default-text.gguf",
    })

    result = prepare_embedded_models.prepare_media_models()

    assert installs == ["sdcpp"]
    assert result["media_engine"] == "stable-diffusion.cpp"
    assert config_updates[0]["engine"] == "wan2gp"
    assert config_updates[0]["allow_model_downloads"] is True
    assert config_updates[0]["sdcpp_image_model"] == custom_image
    assert config_updates[0]["sdcpp_video_model"] == custom_video
    assert config_updates[0]["sdcpp_video_vae"] == custom_vae
    assert config_updates[0]["sdcpp_video_text_encoder"] == custom_text


def test_full_ollama_model_setup_refuses_to_touch_live_state_under_test_root(monkeypatch, tmp_path):
    from shared import embedded_model_setup

    monkeypatch.setenv("AUTOYOU_TEST_ROOT", str(tmp_path))

    with pytest.raises(RuntimeError, match="disabled while AUTOYOU_TEST_ROOT is set"):
        embedded_model_setup.prepare_ollama_model(progress=lambda _message: None)

    assert not (tmp_path / "ollama-install").exists()


@pytest.mark.parametrize("media_type", ["image", "video"])
def test_portable_backend_uses_the_correct_model_components_and_video_mode(monkeypatch, tmp_path, media_type):
    from subprocess import CompletedProcess
    from autoyou_agents.media_generation_agent import engines

    for name in ("model.gguf", "vae.safetensors", "encoder.gguf"):
        (tmp_path / name).write_bytes(b"synthetic model")
    config = {"sdcpp_video_vae": "vae.safetensors", "sdcpp_video_text_encoder": "encoder.gguf", "video_fps": 16}
    monkeypatch.setattr(engines, "discover_sdcpp_installation", lambda cfg: {"cli": "synthetic-cli", "models_dir": str(tmp_path)})
    monkeypatch.setattr(engines, "find_ffmpeg_executables", lambda: {"ffmpeg": "synthetic-ffmpeg"})
    commands = []
    def generate(command, **kwargs):
        commands.append((command, kwargs))
        Path(command[command.index("-o") + 1]).write_bytes(b"synthetic output")
        return CompletedProcess(command, 0, "done", "")
    monkeypatch.setattr(engines, "run_owned_media_process", generate)
    output = engines.execute_sdcpp_generation(config=config, prompt="synthetic prompt", media_type=media_type, model_type="model.gguf", resolution="512x320", steps=8, frames=17, seed=-1, output_dir=tmp_path, work_dir=tmp_path, timeout=0)
    assert output.is_file()
    command, options = commands[0]
    assert options["timeout"] == 0 and options["env"]["SD_FFMPEG_PATH"] == "synthetic-ffmpeg"
    if media_type == "video":
        assert command[command.index("-M") + 1] == "vid_gen"
        assert "--diffusion-model" in command and "--vae" in command and "--t5xxl" in command
    else:
        assert "--model" in command and "--diffusion-model" not in command


def test_status_followup_reads_the_failed_job_instead_of_repeating_started_claim(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    monkeypatch.setattr(media, "reconcile_generation_history", lambda: None)
    monkeypatch.setattr(agent, "get_history_item", lambda item_id: {"id": item_id, "status": "failed", "error_message": "Synthetic dependency missing"})
    context = SimpleNamespace(state={agent._LAST_GENERATION_KEY: 17})
    request = SimpleNamespace(contents=[SimpleNamespace(role="user", parts=[SimpleNamespace(text="check on this image")])])
    response = asyncio.run(agent._media_before_model_callback(context, request))
    text = response.content.parts[0].text
    assert "#17 failed" in text
    assert "Synthetic dependency missing" in text
    assert "is being generated" not in text


def test_request_for_saved_defaults_stays_on_the_verified_generation_path():
    assert not agent._looks_like_complex_media_request("Generate a short video of a red cube. Use the configured local video model and settings.")
    assert agent._looks_like_complex_media_request("Generate a video and change the settings to 1024 frames.")


def test_generation_can_recover_using_another_installed_engine(monkeypatch, tmp_path):
    from autoyou_agents.media_generation_agent import engines
    monkeypatch.setattr(media, "DB_PATH", tmp_path / "history.db")
    media.init_db()
    monkeypatch.setattr(media, "get_wan2gp_config", lambda: {"engine": "draw_things"})
    monkeypatch.setattr(engines, "ready_fallback_engines", lambda *args: ["sdcpp"])
    attempts = []

    def run(**kwargs):
        attempts.append(kwargs.get("engine_override"))
        return {"status": "success"} if kwargs.get("engine_override") == "sdcpp" else {"status": "error", "message": "Synthetic engine unavailable"}

    monkeypatch.setattr(media, "_generate_media_sync_unlocked", run)
    assert media.generate_media_sync("synthetic prompt", "image")["status"] == "success"
    assert attempts == [None, "sdcpp"]
    attempts.clear()
    assert media.generate_media_sync("synthetic prompt", "image", engine_override="draw_things")["status"] == "error"
    assert attempts == ["draw_things"]


def test_zero_timeout_allows_a_long_running_process(tmp_path):
    import os
    import sys
    from shared.media_generation_runtime import run_owned_media_process

    heartbeats = []
    result = run_owned_media_process(
        [sys.executable, "-c", "import time; time.sleep(0.2); print('synthetic completion')"],
        cwd=tmp_path, env=dict(os.environ), timeout=0,
        on_heartbeat=heartbeats.append, heartbeat_interval=0.05,
    )
    assert result.returncode == 0
    assert "synthetic completion" in result.stdout
    assert heartbeats and all(elapsed > 0 for elapsed in heartbeats)


def test_failed_background_delivery_is_retained_and_retried_without_a_live_device(monkeypatch, tmp_path):
    monkeypatch.setattr(media, "DB_PATH", tmp_path / "history.db")
    media.init_db()
    item_id = media.save_history_item("image", "synthetic prompt", "", "", "", {}, "queued")
    target = {"owner_key": None, "canonical_user_id": "synthetic-admin", "canonical_session_id": "admin-chat-synthetic", "conversation_session_id": None, "reply_target": None}
    media.save_media_notification_target(item_id, target)
    media.update_history_status(item_id, "failed", "Synthetic missing dependency")
    attempts = []

    def deliver(**kwargs):
        attempts.append(kwargs)
        return {"status": "error" if len(attempts) == 1 else "success"}

    monkeypatch.setattr(agent, "_post_reply_target_message", deliver)
    agent.flush_media_notifications()
    assert not media.media_notification_sent(item_id)
    agent.flush_media_notifications()
    assert media.media_notification_sent(item_id)
    agent.flush_media_notifications()
    assert len(attempts) == 2
    assert "generation failed" in attempts[1]["message"]
    assert attempts[1]["metadata"]["canonical_user_id"] == "synthetic-admin"


def _fake_release(payload: bytes = b'{"assets": []}'):
    class Release:
        def __enter__(self):
            return io.BytesIO(payload)

        def __exit__(self, *exc):
            return False

    return Release()


def test_source_build_fetches_a_portable_cmake_when_none_is_installed(monkeypatch, tmp_path):
    """WSL and minimal Linux usually lack cmake and passwordless sudo (seen 2026-12-15 on this WSL)."""
    monkeypatch.setattr(setup.platform, "system", lambda: "Linux")
    monkeypatch.setattr(setup.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(setup.shutil, "which", lambda tool: f"/usr/bin/{tool}" if tool in {"git", "c++"} else None)
    monkeypatch.setattr(setup, "native_build_jobs", lambda: 4)
    monkeypatch.delenv("VULKAN_SDK", raising=False)
    monkeypatch.setattr(setup.urllib.request, "urlopen", lambda *args, **kwargs: _fake_release())
    portable = []
    monkeypatch.setattr(setup, "install_portable_cmake", lambda root, run_step: portable.append(root) or str(root / "bin" / "cmake"))
    steps = []

    def run_step(step, command, cwd):
        steps.append((step, command))
        if step == "Cloning stable-diffusion.cpp":
            (tmp_path / "source").mkdir()
            (tmp_path / "source" / "CMakeLists.txt").write_text("")
        if step == "Building native inference":
            (tmp_path / "build" / "bin").mkdir(parents=True)
            (tmp_path / "build" / "bin" / "sd-cli").write_text("")

    setup.install_native_engine("sdcpp", tmp_path, run_step)

    assert portable == [tmp_path / "tools" / "cmake"]
    configure = next(command for step, command in steps if step == "Configuring native inference")
    assert configure[0] == str(tmp_path / "tools" / "cmake" / "bin" / "cmake")


def test_source_build_without_a_compiler_names_the_missing_prerequisite(monkeypatch, tmp_path):
    monkeypatch.setattr(setup.platform, "system", lambda: "Linux")
    monkeypatch.setattr(setup.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(setup.shutil, "which", lambda tool: "/usr/bin/git" if tool == "git" else None)
    monkeypatch.setattr(setup.urllib.request, "urlopen", lambda *args, **kwargs: _fake_release())

    with pytest.raises(RuntimeError, match="C\\+\\+ compiler"):
        setup.install_native_engine("sdcpp", tmp_path, lambda *args: None)


@pytest.mark.parametrize("system,machine,libc,tag", [
    ("Linux", "x86_64", ("glibc", "2.39"), "manylinux2014_x86_64.manylinux_2_17_x86_64"),
    ("Linux", "aarch64", ("glibc", "2.31"), "manylinux2014_aarch64.manylinux_2_17_aarch64"),
    ("Linux", "x86_64", ("", ""), "musllinux_1_2_x86_64"),
    ("Darwin", "arm64", ("", ""), "macosx_10_10_universal2"),
    ("Windows", "ARM64", ("", ""), "win_arm64"),
])
def test_portable_cmake_matches_the_operating_system_and_cpu(monkeypatch, system, machine, libc, tag):
    monkeypatch.setattr(setup.platform, "libc_ver", lambda: libc)
    assert setup.cmake_wheel_tag(system, machine) == tag


def test_portable_cmake_installs_the_verified_wheel_programs(monkeypatch, tmp_path):
    monkeypatch.setattr(setup.platform, "system", lambda: "Linux")
    monkeypatch.setattr(setup.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(setup.platform, "libc_ver", lambda: ("glibc", "2.39"))
    filename = "cmake-4.5.1-py3-none-manylinux2014_x86_64.manylinux_2_17_x86_64.whl"
    metadata = {"urls": [{"filename": filename, "url": "https://files.pythonhosted.org/packages/synthetic/" + filename,
                          "size": 10, "digests": {"sha256": "0" * 64}}]}
    monkeypatch.setattr(setup.urllib.request, "urlopen", lambda *args, **kwargs: _fake_release(json.dumps(metadata).encode()))
    downloads = []

    def fake_download(asset, destination, repo):
        downloads.append((asset["browser_download_url"], repo))
        with zipfile.ZipFile(destination, "w") as wheel:
            wheel.writestr("cmake/data/bin/cmake", "#!/bin/sh\n")
            wheel.writestr("cmake/data/share/cmake-4.5/Modules/synthetic.cmake", "")
            wheel.writestr("cmake/__init__.py", "")

    monkeypatch.setattr(setup, "download_release_asset", fake_download)
    steps = []

    binary = setup.install_portable_cmake(tmp_path / "cmake", lambda step, command, cwd: steps.append(command))

    assert downloads == [("https://files.pythonhosted.org/packages/synthetic/" + filename, "pypi:cmake")]
    assert binary == str(tmp_path / "cmake" / "bin" / "cmake")
    assert (tmp_path / "cmake" / "share" / "cmake-4.5" / "Modules" / "synthetic.cmake").is_file()
    assert steps == [[binary, "--version"]]
    assert setup.install_portable_cmake(tmp_path / "cmake", lambda *args: steps.append("again")) == binary
    assert "again" not in steps


@pytest.mark.parametrize("cores,available_gb,expected", [
    (32, 30, 15),   # the 2026-12-15 WSL VM: memory, not cores, sets the limit
    (32, 200, 31),  # plenty of memory: every core but one
    (8, 1, 1),      # tight memory still builds, one unit at a time
    (32, 0, 31),    # memory unknown: fall back to cores
])
def test_native_build_parallelism_stays_within_memory(monkeypatch, cores, available_gb, expected):
    monkeypatch.setattr(setup.os, "sched_getaffinity", lambda _pid: set(range(cores)), raising=False)
    monkeypatch.setattr(setup.os, "cpu_count", lambda: cores)
    monkeypatch.setattr(setup, "_available_memory_bytes", lambda: available_gb * 1024**3)
    assert setup.native_build_jobs() == expected
