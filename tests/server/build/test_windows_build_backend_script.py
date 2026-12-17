# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.

from pathlib import Path

from tests.support.paths import REPO_ROOT


BUILD_SCRIPT = REPO_ROOT / "servers" / "windows" / "build-backend.ps1"


def test_windows_build_backend_verifies_managed_frontend_runtime_imports():
    text = BUILD_SCRIPT.read_text(encoding="utf-8")

    assert "Assert-PackagedBackendServerImports" in text
    assert "--verify-runtime-import" in text
    assert "autoyou_agents.agent_builder_agent.website.backend.app" in text
    assert "autoyou_agents.reminders_agent.website.backend.app" in text
    assert "autoyou_agents.remote_desktop_agent.website.backend.app" in text
    assert "autoyou_agents.skills_agent.website.backend.app" in text
    assert "autoyou_agents.tasks_agent.website.backend.app" in text
    assert "autoyou_agents.voice_training_agent.website.backend.app" in text
    assert "autoyou_agents.website_agent.website.backend.app" in text


def test_windows_build_backend_sanitizes_adk_web_assets_before_packaging():
    text = BUILD_SCRIPT.read_text(encoding="utf-8")

    assert "function Patch-AdkBrowserUi" in text
    assert "scripts\\patch_adk_web_ui.py" in text
    assert text.index("Patch-AdkBrowserUi -BackendRoot $finalBackendRoot") < text.index(
        "Assert-AdkBrowserBundle -BackendRoot $finalBackendRoot",
        text.index("Patch-AdkBrowserUi -BackendRoot $finalBackendRoot"),
    )


def test_windows_server_msix_requires_google_adk_license_text():
    package_script = (REPO_ROOT / "servers" / "windows" / "package-msix.ps1").read_text(encoding="utf-8")
    assert "google-adk-APACHE-2.0.txt" in package_script


def test_windows_release_profiles_support_the_training_stack():
    build_all = (REPO_ROOT / "servers" / "windows" / "build-all.ps1").read_text(encoding="utf-8")
    publish = (REPO_ROOT / "servers" / "windows" / "publish-desktop.ps1").read_text(encoding="utf-8")
    binary_default = (REPO_ROOT / "requirements" / "binary-default.txt").read_text(encoding="utf-8")
    full = (REPO_ROOT / "requirements" / "full.txt").read_text(encoding="utf-8")

    assert '[ValidateSet("binary-default", "connector-full", "training-full")]' in build_all
    assert 'Requirements = "full"' in publish
    assert 'Requirements = "training-full"' in publish
    assert 'Requirements = "binary-default"' in publish
    assert "-r voice.txt" not in binary_default
    assert "-r voice.txt" in full


def test_windows_backend_build_installs_tunnelmole_node_service_dependencies():
    text = BUILD_SCRIPT.read_text(encoding="utf-8")

    assert '@("whatsapp", "tunnelmole")' in text
    assert "node_modules present for service '$svc'" in text


def test_windows_backend_build_reconciles_reused_dependency_drift_before_pip_check():
    text = BUILD_SCRIPT.read_text(encoding="utf-8")

    assert "scripts\\reconcile_python_runtime_env.py" in text
    assert text.index("Invoke-CheckedCommand -FilePath $pythonExe -Arguments $reconcileArguments") < text.index(
        "Assert-PipDependencyConsistency -PythonExe $pythonExe"
    )


def test_windows_backend_build_waits_for_gui_import_smoke_and_skips_stdlib_site_packages():
    text = BUILD_SCRIPT.read_text(encoding="utf-8")

    assert "autoyou_agents.admin_agent.settings_tools" in text
    assert (
        'Invoke-CheckedCommand -FilePath $BackendExe -Arguments $verifyArguments -Environment @{\n'
        '            "AUTOYOU_TEST_ROOT" = $probeRoot\n'
        '            "PYTHON_DOTENV_DISABLED" = "1"\n'
        '            "PYTHONDONTWRITEBYTECODE" = "1"\n'
        '        } -CaptureOutput | Out-Null'
    ) in text.replace("\r\n", "\n")
    assert 'Copy-DirectoryContents -Source $stdlibRoot -Destination $runtimeStdlibRoot -ExcludeDirectories @("site-packages"' in text


def test_windows_backend_bundles_the_python_stable_abi_shim():
    text = BUILD_SCRIPT.read_text(encoding="utf-8")

    assert '$pythonStableAbiDll = Join-Path $pythonBasePrefix "python3.dll"' in text
    assert 'Destination (Join-Path $finalBackendRoot "python3.dll")' in text


def test_windows_installer_uses_supported_postinstall_model_setup_flags():
    installer = (REPO_ROOT / "installer" / "AutoYouInstaller.iss").read_text(encoding="utf-8")

    assert "Setup-FullModels.ps1" in installer
    assert "Flags: postinstall runasoriginaluser waituntilterminated" in installer
    assert "ignoreexitcode" not in installer


def test_unofficial_windows_installer_uses_short_payload_paths():
    package_script = (REPO_ROOT / "servers" / "windows" / "package-unofficial.ps1").read_text(encoding="utf-8")

    assert '$shortPayloadRoot = Join-Path $userProfileRoot ("AYPKG-" + [guid]::NewGuid()' in package_script
    assert '"/DMyDistDir=$resolvedShortPayloadRoot"' in package_script
    assert 'Join-Path $serverRoot "scripts\\copy_payload_fast.py"' in package_script
    assert "--show-superproject-working-tree" in package_script
    assert "$profile.commit -ne $source.serverCommit" in package_script
    assert "verify_backend_hardening.py" in package_script
    assert 'Remove-Item -LiteralPath $resolvedShortPayloadRoot -Recurse -Force' in package_script
