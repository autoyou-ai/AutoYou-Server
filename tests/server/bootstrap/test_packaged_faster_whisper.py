"""Check the packaged speech dependency selection and native runtime gates."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import packaging

from scripts.prune_runtime_site_packages_to_requirements import normalize_name, parse_requirement_files


SERVER = Path(__file__).resolve().parents[3]


def test_default_and_full_profiles_retain_faster_whisper_dependencies():
    versions = []
    for profile in ("binary-default.txt", "full.txt"):
        requirements = parse_requirement_files([SERVER / "requirements" / profile])
        names = {normalize_name(item.requirement.name) for item in requirements}
        assert {"faster-whisper", "ctranslate2"} <= names
        versions.append({normalize_name(item.requirement.name): str(item.requirement.specifier)
                         for item in requirements if normalize_name(item.requirement.name) in {"faster-whisper", "ctranslate2"}})
    assert versions[0] == versions[1]
    minimal = parse_requirement_files([SERVER / "requirements" / "base.txt"])
    assert "faster-whisper" not in {normalize_name(item.requirement.name) for item in minimal}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows packaging helper")
@pytest.mark.parametrize("missing", [None, "vad", "ctranslate2"])
def test_windows_speech_bundle_checks_native_files_and_vad(tmp_path, missing):
    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if not powershell:
        pytest.skip("PowerShell is unavailable")
    bundle = tmp_path / "bundle"
    site = tmp_path / "site"
    (site / "ctranslate2").mkdir(parents=True)
    (bundle / "runtime_site_packages" / "faster_whisper" / "assets").mkdir(parents=True)
    (bundle / "msvcp140.dll").write_bytes(b"synthetic runtime")
    (bundle / "vcruntime140.dll").write_bytes(b"synthetic runtime")
    if missing != "ctranslate2":
        (site / "ctranslate2" / "ctranslate2.dll").write_bytes(b"synthetic runtime")
    (site / "ctranslate2" / "libiomp5md.dll").write_bytes(b"synthetic runtime")
    if missing != "vad":
        (bundle / "runtime_site_packages" / "faster_whisper" / "assets" / "silero_vad_v6.onnx").write_bytes(b"synthetic model")
    fake_python = tmp_path / "python-path.ps1"
    fake_python.write_text("Write-Output $env:AY_TEST_SITE\n", encoding="utf-8")
    command = r'''
$ErrorActionPreference = 'Stop'
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:AY_TEST_SCRIPT, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'Build script did not parse' }
$fn = $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true) |
    Where-Object { $_.Name -eq 'Copy-VoiceProcessingDlls' } | Select-Object -First 1
if (-not $fn) { throw 'Missing speech packaging helper' }
. ([scriptblock]::Create($fn.Extent.Text))
$Requirements = 'binary-default'; $pythonBasePrefix = $env:AY_TEST_ROOT
Copy-VoiceProcessingDlls -BackendRoot $env:AY_TEST_BUNDLE -PythonExe $env:AY_TEST_PYTHON -RequireFastTranscription
'''
    env = {**os.environ, "AUTOYOU_TEST_ROOT": str(tmp_path / "state"),
           "AY_TEST_SCRIPT": str(SERVER / "servers" / "windows" / "build-backend.ps1"),
           "AY_TEST_ROOT": str(tmp_path), "AY_TEST_SITE": str(site), "AY_TEST_BUNDLE": str(bundle),
           "AY_TEST_PYTHON": str(fake_python)}
    result = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-Command", command],
                            env=env, capture_output=True, text=True, timeout=20)
    if missing:
        assert result.returncode != 0
        assert ("voice-activity model is missing" if missing == "vad" else "audio libraries were not packaged") in result.stderr
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        for name in ("ctranslate2.dll", "libiomp5md.dll"):
            assert (bundle / name).is_file()
            assert (bundle / "runtime_stdlib" / "DLLs" / name).is_file()


def _bash():
    bash = (Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git" / "bin" / "bash.exe") if sys.platform == "win32" else None
    bash = str(bash) if bash and bash.is_file() else shutil.which("bash")
    if not bash:
        pytest.skip("bash is unavailable")
    return bash


def test_macos_default_speech_gate_requires_native_library_and_vad(tmp_path):
    bash = _bash()
    text = (SERVER / "servers" / "macos" / "build-backend.sh").read_text(encoding="utf-8")
    profiles = text[text.index("requirements_has_voice() {"):text.index("requirements_has_tuning() {")]
    verify = text[text.index("verify_voice_processing_libs() {"):text.index("# Install Python dependencies")]
    shell = profiles + "\n" + verify + r'''
log() { :; }; log_error() { :; }; log_warning() { :; }; log_success() { :; }
REQUIREMENTS_TYPE=binary-default
if command -v cygpath >/dev/null 2>&1; then root="$(cygpath -u "$AY_TEST_ROOT")"; else root="$AY_TEST_ROOT"; fi
verify_voice_processing_libs "$root"
'''
    root = tmp_path / "bundle"
    (root / "faster_whisper" / "assets").mkdir(parents=True)
    (root / "ctranslate2").mkdir()
    dylib = root / "ctranslate2" / "libctranslate2.dylib"
    vad = root / "faster_whisper" / "assets" / "silero_vad_v6.onnx"
    dylib.write_bytes(b"synthetic runtime")
    env = {**os.environ, "AUTOYOU_TEST_ROOT": str(tmp_path / "state"), "AY_TEST_ROOT": str(root)}
    assert subprocess.run([bash, "-c", shell], env=env, capture_output=True, timeout=20).returncode != 0
    vad.write_bytes(b"synthetic model")
    result = subprocess.run([bash, "-c", shell], env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


def test_macos_default_overlay_copies_speech_dependency_closure(tmp_path):
    bash = _bash()
    venv = tmp_path / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, timeout=40)
    python = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    site = (venv / "Lib/site-packages") if sys.platform == "win32" else (venv / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages")
    shutil.copytree(Path(packaging.__file__).parent, site / "packaging")

    def fake_distribution(name, module, requires=()):
        package = site / module
        package.mkdir()
        (package / "__init__.py").write_text("", encoding="utf-8")
        asset = package / ("silero_vad_v6.onnx" if module == "faster_whisper" else "libctranslate2.dylib")
        asset.write_bytes(b"synthetic speech runtime")
        dist = site / f"{name.replace('-', '_')}-1.0.dist-info"
        dist.mkdir()
        metadata = f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n"
        metadata += "".join(f"Requires-Dist: {item}\n" for item in requires)
        (dist / "METADATA").write_text(metadata, encoding="utf-8")
        paths = [package / "__init__.py", asset, dist / "METADATA", dist / "RECORD"]
        (dist / "RECORD").write_text("".join(f"{path.relative_to(site).as_posix()},,\n" for path in paths), encoding="utf-8")

    fake_distribution("faster-whisper", "faster_whisper", ["ctranslate2>=1"])
    fake_distribution("ctranslate2", "ctranslate2")
    text = (SERVER / "servers" / "macos" / "build-backend.sh").read_text(encoding="utf-8")
    profiles = text[text.index("requirements_has_voice() {"):text.index("requirements_has_tuning() {")]
    copier = text[text.index("copy_runtime_overlay_path() {"):text.index("sync_runtime_adk_browser_bundle() {")]
    shell = profiles + "\n" + copier + r'''
log() { :; }; log_error() { :; }; log_warning() { :; }; log_success() { :; }
REQUIREMENTS_TYPE=binary-default; GOOGLE_NUITKA_INCLUDE_MODE=broad
MACOS_RUNTIME_SITE_PACKAGE_OVERLAY=(); MACOS_RUNTIME_SITE_PACKAGE_DISTRIBUTION_OVERLAY=()
if command -v cygpath >/dev/null 2>&1; then
    root="$(cygpath -u "$AY_TEST_ROOT")"; PYTHON_CMD="$(cygpath -u "$AY_TEST_PYTHON")"
else root="$AY_TEST_ROOT"; PYTHON_CMD="$AY_TEST_PYTHON"; fi
install_runtime_site_packages_overlay "$root"
'''
    root = tmp_path / "bundle"
    root.mkdir()
    assert root.resolve().is_relative_to(tmp_path.resolve())
    shell_path = tmp_path / "overlay-test.sh"
    shell_path.write_text(shell, encoding="utf-8", newline="\n")
    env = {**os.environ, "AUTOYOU_TEST_ROOT": str(tmp_path / "state"), "AY_TEST_ROOT": str(root),
           "AY_TEST_PYTHON": str(python), "AY_TEST_SHELL": str(shell_path), "PYTHONPATH": "", "PYTHONHOME": ""}
    runner = 'if command -v cygpath >/dev/null 2>&1; then source "$(cygpath -u "$AY_TEST_SHELL")"; else source "$AY_TEST_SHELL"; fi'
    result = subprocess.run([bash, "-c", runner], env=env, capture_output=True, text=True, timeout=40)
    assert result.returncode == 0, result.stdout + result.stderr
    installed = root / "runtime_site_packages"
    assert (installed / "faster_whisper" / "silero_vad_v6.onnx").is_file()
    assert (installed / "ctranslate2" / "libctranslate2.dylib").is_file()
