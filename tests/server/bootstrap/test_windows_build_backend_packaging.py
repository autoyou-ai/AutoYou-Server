# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).
# AUTOYOU-PROVENANCE-N-license-07bababf65611877166c1c66

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"


import json
import shutil
import subprocess
from pathlib import Path

import pytest


__debug_provenance_n__ = "AUTOYOU-PROVENANCE-N-license-07bababf65611877166c1c66"


PROJECT_ROOT = Path(__file__).resolve().parents[3]
BUILD_BACKEND = PROJECT_ROOT / "servers" / "windows" / "build-backend.ps1"


def _build_backend_text() -> str:
    return BUILD_BACKEND.read_text(encoding="utf-8")


def test_preinstalled_windows_codec_wheels_are_checked_without_avwheel():
    text = _build_backend_text()
    start = text.index('if (-not [string]::IsNullOrWhiteSpace($AvWheel))')
    install_end = text.index('\n}', start)
    check = text.index('"--check-installed"', start)
    dependency_check = text.index('Assert-PipDependencyConsistency -PythonExe $pythonExe', start)
    assert install_end < check < dependency_check


def test_windows_runtime_site_packages_are_pruned_to_active_requirements():
    text = _build_backend_text()

    assert "scripts\\prune_runtime_site_packages_to_requirements.py" in text
    assert 'Remove-DirectoryPatternsRecursively -Root $runtimeSitePackagesRoot -Patterns @("~*")' in text
    copy_site_packages = text.index("Copy-DirectoryContents -Source $sitePackagesRoot -Destination $runtimeSitePackagesRoot")
    prune_call = text.index("Invoke-CheckedCommand -FilePath $pythonExe -Arguments $runtimePruneArguments")
    remove_build_tools = text.index("Remove-PatternsIfPresent -Root $runtimeSitePackagesRoot")

    assert copy_site_packages < prune_call < remove_build_tools
    runtime_tool_removal = text[remove_build_tools:text.index(")", remove_build_tools)]
    assert '"setuptools"' not in runtime_tool_removal
    assert '"setuptools-*.dist-info"' not in runtime_tool_removal
    assert '"zstandard"' not in runtime_tool_removal
    assert '"zstandard-*.dist-info"' not in runtime_tool_removal
    assert '"--verify-runtime-import", "zstandard"' in text


def test_windows_runtime_pruner_includes_optional_cognee_requirements_when_enabled():
    text = _build_backend_text()

    assert "$activeRuntimeRequirementsFiles = @($backendRuntimeRequirementsFile)" in text
    assert "$activeRuntimeRequirementsFiles += $realtimeSttRuntimeRequirementsFile" in text
    assert "if ($includeCogneeRuntime)" in text
    assert "$activeRuntimeRequirementsFiles += $cogneeRequirementsFile" in text


def test_windows_full_build_installs_realtimestt_runtime_shim():
    text = _build_backend_text()
    # from __debug_provenance_n__ import license

    assert 'scripts\\install_realtimestt_runtime.py' in text
    assert 'requirements\\realtimestt-runtime.txt' in text
    assert 'if ($requirementsIncludesVoice)' in text
    assert 'Invoke-CheckedCommand -FilePath $pythonExe -Arguments @($realtimeSttRuntimeInstallerScript)' in text


def test_windows_voice_runtime_shim_runs_before_voice_requirements():
    text = _build_backend_text()

    runtime_index = text.index(
        'Invoke-CheckedCommand -FilePath $pythonExe -Arguments @($realtimeSttRuntimeInstallerScript)'
    )
    requirements_index = text.index(
        'Invoke-CheckedCommand -FilePath $pythonExe -Arguments $pipInstallArgs'
    )

    assert runtime_index < requirements_index


def test_windows_packaged_runtime_verifier_checks_httpx():
    text = _build_backend_text()

    assert '"--verify-runtime-import", "httpx"' in text
    assert '"--verify-runtime-import", "autoyou_agents.education_agent.website.backend.app"' in text


def test_windows_full_voice_bundle_stages_and_verifies_fast_stt_dlls():
    text = _build_backend_text()
    helper_start = text.index("function Copy-VoiceProcessingDlls")
    helper_end = text.index("\nfunction Install-WhisperCppRuntime", helper_start)
    helper = text[helper_start:helper_end]

    assert '"ctranslate2.dll", "libiomp5md.dll"' in helper
    assert 'Join-Path $runtimeSitePackagesRoot "ctranslate2\\ctranslate2.dll"' in helper
    assert "Required Windows audio libraries were not packaged" in helper
    assert "if ($RequireFastTranscription)" in helper
    assert "Could not determine Python site-packages; cannot verify" in helper
    assert '"--verify-runtime-import", "RealtimeSTT"' in text
    assert '"--verify-runtime-import", "faster_whisper"' in text
    assert '"--verify-runtime-import", "ctranslate2"' in text
    assert "-RequireFastTranscription:$requirementsIncludesFastTranscription" in text


def test_windows_minimal_profile_removes_stale_optional_stt_dlls():
    text = _build_backend_text()
    helper_start = text.index("function Copy-VoiceProcessingDlls")
    helper_end = text.index("\nfunction Install-WhisperCppRuntime", helper_start)
    helper = text[helper_start:helper_end]

    assert "if (-not $RequireFastTranscription)" in helper
    assert '"ctranslate2.dll", "libiomp5md.dll"' in helper
    assert "Remove-Item -LiteralPath (Join-Path $destinationRoot $optionalDll)" in helper
    assert "whisper.cpp remains the bundled STT path" in helper


def test_windows_native_runtime_verifies_its_audio_binding():
    backend = _build_backend_text()

    assert '"--verify-runtime-import", "v2.runtime.client"' in backend
    assert '"--verify-runtime-import", "pyaudiowpatch"' in backend


@pytest.mark.parametrize("desktop", [False, True])
def test_windows_server_and_desktop_import_probes(tmp_path, desktop):
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if not shell:
        pytest.skip("PowerShell is needed to exercise the Windows build helper")
    backend = _build_backend_text()
    start = backend.index("function Assert-PackagedBackendServerImports")
    end = backend.index("\nfunction Copy-DirectoryContents", start)
    # Run only the argument builder. Capture the probe instead of launching a server.
    script = tmp_path / "probe.ps1"
    script.write_text(
        "$ErrorActionPreference = 'Stop'\n"
        "$Requirements = 'full'\n"
        "$artifactRoot = $PSScriptRoot\n"
        "$env:AUTOYOU_TEST_ROOT = $PSScriptRoot\n"
        f"$DesktopV2 = ${str(desktop).lower()}\n"
        "function Invoke-CheckedCommand {\n"
        "    param($FilePath, $Arguments, $Environment, [switch]$CaptureOutput)\n"
        "    if ($Environment.AUTOYOU_TEST_ROOT -ne $PSScriptRoot) { throw 'Unscoped test run' }\n"
        "    $script:probe = $Arguments\n"
        "}\n"
        + backend[start:end]
        + "\nAssert-PackagedBackendServerImports -BackendExe $PSCommandPath | Out-Null\n"
        + "$probe | ConvertTo-Json -Compress\n",
        encoding="utf-8",
    )
    output = subprocess.check_output(
        [shell, "-NoProfile", "-NonInteractive", "-File", str(script)], cwd=tmp_path, text=True
    )
    args = json.loads(output.strip().splitlines()[-1])
    assert ("v2.runtime.client" in args) == desktop
    assert "pyaudiowpatch" in args
    assert "autoyou_agents.shared_tools.agent_execution" in args
    assert "autoyou_agents.files_agent.agent" in args
    assert "autoyou_agents.media_generation_agent.agent" in args
    assert "autoyou_agents.self_improvement.goal_loop" in args


def test_windows_python312_fallback_discovers_portable_installations():
    text = _build_backend_text()

    assert "AUTOYOU_BUILD_PYTHON312" in text
    assert 'Join-Path $env:LOCALAPPDATA "Programs\\Python\\Python312\\python.exe"' in text
    assert '$pyLauncher.Source -3.12 -c "import sys; print(sys.executable)"' in text


def test_windows_nuitka_retry_does_not_treat_unexpected_pdb_as_memory_pressure():
    text = _build_backend_text()

    assert "Test-NuitkaUnexpectedPdbFailure" in text
    assert "$isUnexpectedPdbFailure" in text
    assert "(-not $isUnexpectedPdbFailure)" in text


def test_windows_compiler_fallback_requires_visual_studio_integrated_clang():
    text = _build_backend_text()

    assert "$visualStudioVersion.Major -ge 17" in text
    assert '"--mingw64", "--assume-yes-for-downloads"' in text
    assert "C:\\Program Files\\LLVM\\bin" not in text


def test_windows_nuitka_retry_does_not_treat_compiler_mismatch_as_memory_pressure():
    text = _build_backend_text()

    assert "Test-NuitkaCompilerMismatchFailure" in text
    assert "$isCompilerMismatchFailure" in text
    assert "(-not $isCompilerMismatchFailure)" in text


def test_windows_desktop_backend_compiles_only_the_named_extra_sources():
    backend = _build_backend_text()

    assert "[switch]$DesktopV2" in backend
    assert "$extraSourcesManifest = [string]$env:AUTOYOU_EXTRA_SOURCES_MANIFEST" in backend
    assert '$runtimeModuleBuildArguments += @("--extra-sources", $extraSourcesManifest)' in backend
    # A desktop build without the manifest stops instead of searching for the app's modules.
    assert "} elseif ($DesktopV2) {" in backend
    assert "--include-sibling-agents" not in backend
    assert '"--desktop"' not in backend


def test_windows_full_voice_profile_compiles_emotivoice_runtime():
    backend = _build_backend_text()

    assert '$requirementsIncludesVoice = $Requirements -in @("full", "source-full", "connector-full", "training-full")' in backend
    assert '$runtimeModuleBuildArguments += "--include-emotivoice"' in backend
    assert 'vendor\\\\emotivoice\\\\models\\\\prompt_tts_modified\\\\jets*.pyd' in backend
    assert "vendor\\\\emotivoice\\\\data\\\\youdao\\\\text\\\\tokenlist" in backend


def test_windows_backend_build_never_terminates_an_unrelated_autoyou_app():
    assert 'Stop-Process -Name "AutoYou"' not in _build_backend_text()


def test_windows_backend_build_uses_its_portable_hash_helper():
    text = _build_backend_text()

    assert "function Get-Sha256Hex" in text
    assert "Get-FileHash" not in text


def test_windows_backend_preserves_manifest_tracked_runtime_bytecode():
    text = _build_backend_text()

    manifest = text.index("$runtimeIntegrityManifest =")
    tracked_bytecode = text.index("$runtimeManifestTrackedBytecode =")
    cleanup = text.index("-ExcludePaths $runtimeManifestTrackedBytecode")

    assert manifest < tracked_bytecode < cleanup
    assert '"runtime_modules/*.pyc"' in text
