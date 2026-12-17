# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# AI/ML training use prohibited without written authorization; see LICENSE.

"""Install native engines in writable runtime storage, including packaged apps."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import tempfile
import urllib.request
import zipfile

SD15_MODEL = {
    "browser_download_url": "https://huggingface.co/stable-diffusion-v1-5/stable-diffusion-v1-5/resolve/451f4fe16113bff5a5d2269ed5ad43b0592e9a14/v1-5-pruned-emaonly.safetensors",
    "digest": "sha256:6ce0161689b3853acaa03779ec93eafe75a02f4ced659bee03f50797806fa2fa",
    "size": 4265146304,
}

WAN21_VIDEO_MODELS = {
    "diffusion_model": {
        "repo": "hf:Comfy-Org/Wan-2.1",
        "filename": "wan2.1_t2v_1.3B_bf16.safetensors",
        "browser_download_url": "https://huggingface.co/Comfy-Org/Wan-2.1/resolve/d6258323e18f14c60d37899da97ca555f3118259/split_files/diffusion_models/wan2.1_t2v_1.3B_bf16.safetensors",
        "digest": "sha256:6f999b0d6cb9a72b3d98ac386ed96f57f8cecae13994a69232514ea4974ad5fd",
        "size": 2838104528,
    },
    "vae": {
        "repo": "hf:Comfy-Org/Wan-2.1",
        "filename": "wan_2.1_vae.safetensors",
        "browser_download_url": "https://huggingface.co/Comfy-Org/Wan-2.1/resolve/d6258323e18f14c60d37899da97ca555f3118259/split_files/vae/wan_2.1_vae.safetensors",
        "digest": "sha256:2fc39d31359a4b0a64f55876d8ff7fa8d780956ae2cb13463b0223e15148976b",
        "size": 253815318,
    },
    "text_encoder": {
        "repo": "hf:city96/umt5-xxl-encoder-gguf",
        "filename": "umt5-xxl-encoder-Q4_K_S.gguf",
        "browser_download_url": "https://huggingface.co/city96/umt5-xxl-encoder-gguf/resolve/b535255bee98c2b0a59ea7c0ae2dcd0c6657b3b7/umt5-xxl-encoder-Q4_K_S.gguf",
        "digest": "sha256:4a3176f32fd70c0a335b4419fcbf8c86cc875e23498c0fc06f5b4aa0930889e0",
        "size": 3497596768,
    },
}

HF_MODEL_REPOS = frozenset({
    "stable-diffusion-v1-5/stable-diffusion-v1-5",
    "Comfy-Org/Wan-2.1",
    "city96/umt5-xxl-encoder-gguf",
})


def windows_vulkan_runtime_available() -> bool:
    if platform.system() != "Windows":
        return False
    windows_root = os.getenv("WINDIR", r"C:\Windows")
    return (Path(windows_root) / "System32" / "vulkan-1.dll").is_file()


def select_sdcpp_asset(
    assets: list[dict],
    system: str,
    machine: str,
    *,
    prefer_vulkan: bool = False,
) -> dict | None:
    arch = "arm64" if machine.lower() in {"arm64", "aarch64"} else "x64" if machine.lower() in {"x86_64", "amd64", "x64"} else ""
    if not arch:
        return None
    if system == "Windows" and prefer_vulkan:
        for asset in assets:
            name = str(asset.get("name") or "").lower()
            if name.endswith(".zip") and f"win-vulkan-{arch}" in name:
                return asset
    for asset in assets:
        name = str(asset.get("name") or "").lower()
        if not name.endswith(".zip") or any(key in name for key in ("cuda", "rocm", "vulkan", "cudart")):
            continue
        if system == "Windows" and f"win-cpu-{arch}" in name:
            return asset
        if system == "Darwin" and "darwin" in name and arch in name:
            return asset
        # Generic Linux assets target an Ubuntu/glibc version. Building locally
        # avoids assuming that version on WSL, ARM boards, or container images.
    return None


def download_release_asset(asset: dict, destination: Path, repo: str) -> None:
    url = str(asset.get("browser_download_url") or "")
    digest = str(asset.get("digest") or "")
    hf_repo = repo.removeprefix("hf:") if repo.startswith("hf:") else ""
    model = hf_repo in HF_MODEL_REPOS
    prefix = f"https://huggingface.co/{hf_repo}/resolve/" if model else "https://files.pythonhosted.org/packages/" if repo in PYPI_TOOL_PACKAGES else f"https://github.com/{repo}/releases/download/"
    if not url.startswith(prefix) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise RuntimeError("The official release did not provide a valid URL and SHA-256 digest.")
    size = int(asset.get("size") or 0)
    if not 0 < size <= (8 if model else 1) * 1024**3:
        raise RuntimeError("The native engine release has an unexpected download size.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(destination.parent).free < size * (1 if model else 3) + 256 * 1024**2:
        raise RuntimeError("Not enough free space for the engine download and extraction. Free space or choose another runtime storage location.")
    hasher = hashlib.sha256()
    received = 0
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "AutoYou"}), timeout=60) as response, destination.open("wb") as output:
            while chunk := response.read(1024 * 1024):
                received += len(chunk)
                if received > size:
                    raise RuntimeError("The engine download exceeded its declared size.")
                hasher.update(chunk)
                output.write(chunk)
        if received != size or hasher.hexdigest() != digest.removeprefix("sha256:"):
            raise RuntimeError("The native engine download failed SHA-256 verification.")
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


def install_portable_image_model(models_dir: Path) -> str:
    """A single-file CPU-compatible baseline with its revision and hash pinned."""
    filename = "v1-5-pruned-emaonly.safetensors"
    destination = models_dir / filename
    if destination.is_file():
        with destination.open("rb") as existing:
            if hashlib.file_digest(existing, "sha256").hexdigest() == SD15_MODEL["digest"].removeprefix("sha256:"):
                return filename
    staging = destination.with_suffix(".download")
    download_release_asset(SD15_MODEL, staging, "hf:stable-diffusion-v1-5/stable-diffusion-v1-5")
    os.replace(staging, destination)
    return filename


def install_portable_video_models(models_dir: Path) -> dict[str, str]:
    """Install the Apache-2.0 Wan 2.1 1.3B text-to-video model and components."""
    models_dir.mkdir(parents=True, exist_ok=True)
    installed: dict[str, str] = {}
    for key, asset in WAN21_VIDEO_MODELS.items():
        filename = asset["filename"]
        destination = models_dir / filename
        if destination.is_file():
            with destination.open("rb") as existing:
                if hashlib.file_digest(existing, "sha256").hexdigest() == asset["digest"].removeprefix("sha256:"):
                    installed[key] = filename
                    continue
        staging = destination.with_suffix(destination.suffix + ".download")
        download_release_asset(asset, staging, asset["repo"])
        os.replace(staging, destination)
        installed[key] = filename
    return installed


def extract_release(archive: Path, destination: Path) -> None:
    root = destination.resolve()
    with zipfile.ZipFile(archive) as package:
        members = package.infolist()
        if sum(member.file_size for member in members) > 2 * 1024**3:
            raise RuntimeError("The engine archive is too large to extract.")
        for member in members:
            path = (destination / member.filename).resolve()
            if root not in path.parents or "\\" in member.filename or ":" in member.filename or stat.S_ISLNK(member.external_attr >> 16):
                raise RuntimeError("The engine archive contains an unsafe path or link.")
        package.extractall(destination)
        for member in members:
            mode = member.external_attr >> 16
            if mode & 0o111:
                (destination / member.filename).chmod(0o755)


def ffmpeg_wheel_tag(system: str, machine: str) -> str:
    arm = machine.lower() in {"arm64", "aarch64"}
    x64 = machine.lower() in {"x86_64", "amd64", "x64"}
    if system == "Darwin" and (arm or x64):
        return "macosx_12_0_arm64" if arm else "macosx_10_13_x86_64"
    if system == "Windows":
        if arm or x64 or machine.lower() in {"x86", "i386", "i686"}:
            return "win_arm64" if arm else "win_amd64" if x64 else "win32"
    if system == "Linux" and (arm or x64):
        libc, version = platform.libc_ver()
        if libc != "glibc" or tuple(int(n) for n in version.split(".")[:2]) < (2, 28):
            raise RuntimeError("Install FFmpeg with this distribution's package manager; the portable download needs glibc 2.28 or newer.")
        return "manylinux_2_28_aarch64" if arm else "manylinux_2_28_x86_64"
    raise RuntimeError("Configure an FFmpeg executable for this operating system and CPU.")


# Official PyPI wheels the installer may fetch; each download is checked against
# PyPI's SHA-256 digest. CMake is BSD-3-Clause; its notice is kept beside it.
PYPI_TOOL_PACKAGES = frozenset({"pypi:imageio-ffmpeg", "pypi:cmake"})
PORTABLE_CMAKE_VERSION = "4.5.1"


def cmake_wheel_tag(system: str, machine: str) -> str:
    arch = machine.lower()
    if system == "Windows":
        if arch in {"arm64", "aarch64"}:
            return "win_arm64"
        if arch in {"x86_64", "amd64", "x64"}:
            return "win_amd64"
    elif system == "Darwin":
        return "macosx_10_10_universal2"
    elif system == "Linux":
        arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(arch, arch)
        if arch in {"x86_64", "aarch64"}:
            libc, version = platform.libc_ver()
            if libc == "glibc":
                major_minor = tuple(int(n) for n in (version or "0.0").split(".")[:2])
                if major_minor >= (2, 17):
                    return f"manylinux2014_{arch}.manylinux_2_17_{arch}"
            else:
                return f"musllinux_1_2_{arch}"
    raise RuntimeError("Install CMake with this system's package manager; no portable CMake matches this machine.")


def install_portable_cmake(root: Path, run_step) -> str:
    """A pinned official CMake from PyPI, for hosts without one (WSL, minimal Linux, macOS)."""
    binary = root / "bin" / ("cmake.exe" if platform.system() == "Windows" else "cmake")
    if binary.is_file():
        return str(binary)
    tag = cmake_wheel_tag(platform.system(), platform.machine())
    request = urllib.request.Request(f"https://pypi.org/pypi/cmake/{PORTABLE_CMAKE_VERSION}/json", headers={"User-Agent": "AutoYou"})
    with urllib.request.urlopen(request, timeout=30) as response:
        metadata = json.load(response)
    wheel = next((entry for entry in metadata.get("urls", []) if entry["filename"].endswith(f"-{tag}.whl")), None)
    if not wheel:
        raise RuntimeError("No portable CMake was found for this machine; install CMake with the system package manager.")
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="install-", dir=root) as temporary:
        staging = Path(temporary)
        archive = staging / "cmake.whl"
        download_release_asset({"browser_download_url": wheel["url"], "digest": "sha256:" + wheel["digests"]["sha256"], "size": wheel["size"]}, archive, "pypi:cmake")
        extract_release(archive, staging / "unpacked")
        data = staging / "unpacked" / "cmake" / "data"
        if not (data / "bin").is_dir():
            raise RuntimeError("The CMake package did not contain its programs.")
        shutil.copytree(data, root, dirs_exist_ok=True)
    for tool in (root / "bin").iterdir():
        if tool.is_file():
            tool.chmod(0o755)
    run_step("Verifying build tools", [str(binary), "--version"], root)
    return str(binary)


def install_ffmpeg(root: Path, run_step) -> Path:
    """Extract the pinned platform binary; no host pip or Python install needed."""
    tag = ffmpeg_wheel_tag(platform.system(), platform.machine())
    request = urllib.request.Request("https://pypi.org/pypi/imageio-ffmpeg/0.8.2/json", headers={"User-Agent": "AutoYou"})
    with urllib.request.urlopen(request, timeout=30) as response:
        metadata = json.load(response)
    wheel = next((entry for entry in metadata.get("urls", []) if entry["filename"].endswith(f"-{tag}.whl")), None)
    if not wheel:
        raise RuntimeError("No portable FFmpeg binary was found for this machine; configure a system FFmpeg executable.")
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="install-", dir=root) as temporary:
        staging = Path(temporary)
        archive = staging / "ffmpeg.whl"
        download_release_asset({"browser_download_url": wheel["url"], "digest": "sha256:" + wheel["digests"]["sha256"], "size": wheel["size"]}, archive, "pypi:imageio-ffmpeg")
        extract_release(archive, staging / "unpacked")
        candidates = [path for path in (staging / "unpacked" / "imageio_ffmpeg" / "binaries").glob("ffmpeg*") if path.is_file()]
        if len(candidates) != 1:
            raise RuntimeError("The FFmpeg package did not contain one native executable.")
        binary = root / "bin" / ("ffmpeg.exe" if platform.system() == "Windows" else "ffmpeg")
        binary.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(candidates[0], binary)
        binary.chmod(0o755)
        for license_file in (staging / "unpacked").rglob("*LICENSE*"):
            if license_file.is_file():
                destination = root / "licenses" / license_file.relative_to(staging / "unpacked")
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(license_file, destination)
    run_step("Verifying video tools", [str(binary), "-version"], root)
    return binary


# stable-diffusion.cpp's ggml C++ units peak near 1 GB of RAM each; budget more
# so the running server and models keep room.
NATIVE_BUILD_MEMORY_PER_JOB_BYTES = 2 * 1024**3


def _available_memory_bytes() -> int:
    try:
        import psutil

        return int(psutil.virtual_memory().available)
    except Exception:
        pass
    try:
        with open("/proc/meminfo", encoding="utf-8") as meminfo:
            for line in meminfo:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except OSError:
        pass
    return 0


def native_build_jobs() -> int:
    """Use every core but one, as far as memory allows.

    Seen 2026-12-15 on WSL: 31 parallel compiles took available memory from 30 GB to
    under 1 GB, and with AutoYou running the VM's init died and WSL kernel-panicked.
    """
    try:
        cores = len(os.sched_getaffinity(0))  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        cores = os.cpu_count() or 2
    jobs = max(1, cores - 1)
    available = _available_memory_bytes()
    if available > 0:
        jobs = min(jobs, max(1, available // NATIVE_BUILD_MEMORY_PER_JOB_BYTES))
    return int(jobs)


def _patch_sdcpp_vulkan_null_handle_comparison(source: Path) -> bool:
    """Keep the Vulkan backend compatible with Debian's older Vulkan headers."""
    vulkan_source = source / "ggml" / "src" / "ggml-vulkan" / "ggml-vulkan.cpp"
    if not vulkan_source.is_file():
        return False
    content = vulkan_source.read_text(encoding="utf-8")
    updated = content.replace(
        "if (device == VK_NULL_HANDLE)",
        "if (static_cast<VkDevice>(device) == VK_NULL_HANDLE)",
        1,
    )
    layer_settings_line = "    const bool layer_settings = ggml_vk_instance_layer_settings_available();"
    guarded_layer_settings = (
        "#if defined(VK_EXT_layer_settings)\n"
        + layer_settings_line
        + "\n#else\n    const bool layer_settings = false;\n#endif"
    )
    if layer_settings_line in updated and guarded_layer_settings not in updated:
        updated = updated.replace(layer_settings_line, guarded_layer_settings, 1)
    settings_block = (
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
        "    vk::InstanceCreateInfo instance_create_info(vk::InstanceCreateFlags{}, &app_info, layers, extensions, &layer_setting_info);"
    )
    guarded_settings_block = (
        "#if defined(VK_EXT_layer_settings)\n"
        + settings_block
        + "\n#else\n"
        "    vk::InstanceCreateInfo instance_create_info(vk::InstanceCreateFlags{}, &app_info, layers, extensions, nullptr);\n"
        "#endif"
    )
    if settings_block in updated and f"#if defined(VK_EXT_layer_settings)\n{settings_block}" not in updated:
        updated = updated.replace(settings_block, guarded_settings_block, 1)
    if updated == content:
        return False
    vulkan_source.write_text(updated, encoding="utf-8")
    return True


def install_native_engine(engine: str, root: Path, run_step) -> dict:
    if engine == "draw_things" and not (platform.system() == "Darwin" and platform.machine().lower() in {"arm64", "aarch64"}):
        raise RuntimeError("Draw Things CLI requires Apple Silicon macOS. Choose stable-diffusion.cpp for portable CPU inference or a supported GPU engine.")
    repo = "drawthingsai/draw-things-community" if engine == "draw_things" else "leejet/stable-diffusion.cpp"
    root.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases/latest", headers={"User-Agent": "AutoYou"})
    with urllib.request.urlopen(request, timeout=30) as response:
        release = json.load(response)
    assets = release.get("assets") or []
    if engine == "draw_things":
        asset = next((item for item in assets if item.get("name") == "draw-things-cli"), None)
    else:
        asset = select_sdcpp_asset(
            assets,
            platform.system(),
            platform.machine(),
            prefer_vulkan=windows_vulkan_runtime_available(),
        )
    if asset:
        with tempfile.TemporaryDirectory(prefix="install-", dir=root) as temporary:
            staging = Path(temporary)
            archive = staging / "download"
            download_release_asset(asset, archive, repo)
            if engine == "draw_things":
                binary = root / "bin" / "draw-things-cli"
                binary.parent.mkdir(parents=True, exist_ok=True)
                archive.chmod(0o755)
                os.replace(archive, binary)
            else:
                unpacked = staging / "unpacked"
                extract_release(archive, unpacked)
                binary_name = "sd-cli.exe" if platform.system() == "Windows" else "sd-cli"
                candidates = list(unpacked.rglob(binary_name))
                if len(candidates) != 1:
                    raise RuntimeError("The official engine archive did not contain one sd-cli executable.")
                relative = candidates[0].relative_to(unpacked)
                shutil.copytree(unpacked, root / "bin", dirs_exist_ok=True)
                binary = root / "bin" / relative
                binary.chmod(0o755)
    elif engine == "sdcpp":
        missing = [] if shutil.which("git") else ["git"]
        if not any(shutil.which(compiler) for compiler in ("c++", "g++", "clang++", "cl")):
            missing.append("a C++ compiler (build-essential)")
        if missing:
            raise RuntimeError("Native CPU/GPU engine setup needs " + " and ".join(missing) + ". Install these prerequisites and retry.")
        # WSL and minimal Linux images rarely have CMake and often no sudo: use a
        # pinned official CMake in AutoYou's own storage when none is installed.
        cmake = shutil.which("cmake") or install_portable_cmake(root / "tools" / "cmake", run_step)
        source = root / "source"
        if not (source / "CMakeLists.txt").is_file():
            run_step("Cloning stable-diffusion.cpp", [shutil.which("git"), "clone", "--depth", "1", "--recursive", f"https://github.com/{repo}.git", str(source)], root)
        _patch_sdcpp_vulkan_null_handle_comparison(source)
        build = root / "build"
        flags = ["-DSD_BUILD_EXAMPLES=ON", "-DCMAKE_BUILD_TYPE=Release"]
        if platform.system() == "Darwin":
            flags.append("-DSD_METAL=ON")
        elif shutil.which("nvcc"):
            flags.append("-DSD_CUDA=ON")
        elif shutil.which("hipcc"):
            flags.append("-DSD_HIPBLAS=ON")
        elif os.getenv("VULKAN_SDK") or shutil.which("glslc"):
            flags.append("-DSD_VULKAN=ON")
        run_step("Configuring native inference", [cmake, "-S", str(source), "-B", str(build), *flags], root)
        run_step("Building native inference", [cmake, "--build", str(build), "--config", "Release", "--parallel", str(native_build_jobs())], root)
        candidates = list(build.rglob("sd-cli.exe" if platform.system() == "Windows" else "sd-cli"))
        if not candidates:
            raise RuntimeError("The native engine build did not produce sd-cli.")
        binary = candidates[0]
    else:
        raise RuntimeError("The official release did not contain the selected native engine.")
    run_step("Verifying native engine", [str(binary), "--help"], root)
    models = root / "models"
    models.mkdir(exist_ok=True)
    return {f"{engine}_cli": str(binary), f"{engine}_models_dir": str(models), "engine": engine}
