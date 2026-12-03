# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support.paths import REPO_ROOT


SCRIPT = REPO_ROOT / "servers" / "windows" / "build-backend.ps1"
POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")
pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or sys.version_info[:2] != (3, 12) or not POWERSHELL,
    reason="requires Windows, PowerShell and Python 3.12",
)


def _prepare(root: Path) -> subprocess.CompletedProcess[str]:
    # Load the actual helper from the build script without running the build.
    command = r'''
$ErrorActionPreference = 'Stop'
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:AY_TEST_SCRIPT, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'Build script did not parse.' }
foreach ($name in @('Test-Python312Executable', 'Initialize-Python312BuildEnvironment')) {
    $definition = $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true) |
        Where-Object { $_.Name -eq $name } | Select-Object -First 1
    if (-not $definition) { throw "Missing function: $name" }
    . ([scriptblock]::Create($definition.Extent.Text))
}
$buildPython = Initialize-Python312BuildEnvironment -BootstrapPython $env:AY_TEST_PYTHON -EnvironmentRoot $env:AY_TEST_VENV
& $buildPython -c "import sys; print('ISOLATED=' + str(sys.prefix != sys.base_prefix))"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
'''
    env = os.environ | {
        "AY_TEST_SCRIPT": str(SCRIPT),
        "AY_TEST_PYTHON": sys.executable,
        "AY_TEST_VENV": str(root),
    }
    return subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", command],
        env=env, capture_output=True, text=True, timeout=90,
    )


def test_build_python_creates_and_reuses_isolated_environment(tmp_path):
    root = tmp_path / "build-venv"
    for _ in range(2):
        result = _prepare(root)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "ISOLATED=True" in result.stdout
        assert (root / "pyvenv.cfg").is_file()


def test_build_python_does_not_overwrite_incomplete_environment(tmp_path):
    root = tmp_path / "build-venv"
    root.mkdir()
    marker = root / "keep.txt"
    marker.write_text("keep", encoding="utf-8")
    result = _prepare(root)
    assert result.returncode != 0
    assert "incomplete or invalid" in result.stderr
    assert marker.read_text(encoding="utf-8") == "keep"
