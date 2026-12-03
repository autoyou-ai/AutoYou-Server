import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "reconcile_signed_windows_runtime.py"
SPEC = importlib.util.spec_from_file_location("reconcile_signed_windows_runtime", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def make_bundle(tmp_path):
    root = tmp_path / "bundle"
    runtime = root / "runtime_modules"
    runtime.mkdir(parents=True)
    module = runtime / "sample.cp312-win_amd64.pyd"
    resource = runtime / "index.html"
    module.write_bytes(b"synthetic compiled module")
    resource.write_bytes(b"synthetic resource")
    files = {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (module, resource)
    }
    manifest = {"algorithm": "sha256", "files": files, "tracked_roots": ["runtime_modules"],
                "forbidden_paths": ["runtime_source"], "allowed_python_files": []}
    (root / "runtime_integrity.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root, module, resource


def test_verified_signing_updates_only_signed_module_hash(tmp_path):
    root, module, resource = make_bundle(tmp_path)
    assert MODULE.reconcile(root) == 0
    old = json.loads((root / "runtime_integrity.json").read_text())
    module.write_bytes(module.read_bytes() + b" simulated signature")
    with pytest.raises(ValueError, match="Unsigned runtime file changed"):
        MODULE.reconcile(root)
    assert MODULE.reconcile(root, [str(module)]) == 1
    new = json.loads((root / "runtime_integrity.json").read_text())
    module_name = module.relative_to(root).as_posix()
    resource_name = resource.relative_to(root).as_posix()
    assert new["files"][module_name] == hashlib.sha256(module.read_bytes()).hexdigest()
    assert new["files"][resource_name] == old["files"][resource_name]
    assert MODULE.reconcile(root) == 0


@pytest.mark.parametrize("extra_change", ["modified", "unexpected", "outside"])
def test_signing_never_accepts_unrelated_changes(tmp_path, extra_change):
    root, module, resource = make_bundle(tmp_path)
    original = (root / "runtime_integrity.json").read_bytes()
    module.write_bytes(module.read_bytes() + b" simulated signature")
    signed = [str(module)]
    if extra_change == "modified":
        resource.write_bytes(b"changed by another process")
    elif extra_change == "unexpected":
        (root / "runtime_modules" / "unexpected.dat").write_bytes(b"unexpected")
    else:
        outside = tmp_path / "outside.pyd"
        outside.write_bytes(b"outside the bundle")
        signed.append(str(outside))
    with pytest.raises(ValueError):
        MODULE.reconcile(root, signed)
    assert (root / "runtime_integrity.json").read_bytes() == original


@pytest.mark.skipif(sys.platform != "win32", reason="Windows signing wrapper")
@pytest.mark.parametrize("signing_fails", [False, True])
def test_signing_wrapper_reconciles_only_after_every_file_verifies(tmp_path, signing_fails):
    root, module, _ = make_bundle(tmp_path)
    (root / "AutoYouServer.exe").write_bytes(b"synthetic executable")
    before = (root / "runtime_integrity.json").read_bytes()
    fake_tools = tmp_path / "tools"
    fake_tools.mkdir()
    python_root = Path(sys.base_prefix)
    shutil.copy2(python_root / "python.exe", fake_tools / "signtool.exe")
    shutil.copy2(python_root / f"python{sys.version_info.major}{sys.version_info.minor}.dll", fake_tools)
    (tmp_path / "sign").write_text(
        "import os, pathlib, sys\n"
        "path = pathlib.Path(sys.argv[-1])\n"
        "path.write_bytes(path.read_bytes() + b' simulated signature')\n"
        "sys.exit(1 if os.environ.get('AUTOYOU_TEST_SIGN_FAILURE') == '1' and path.suffix == '.pyd' else 0)\n",
        encoding="utf-8",
    )
    (tmp_path / "verify").write_text(
        "import pathlib, sys\n"
        "sys.exit(0 if pathlib.Path(sys.argv[-1]).read_bytes().endswith(b' simulated signature') else 1)\n",
        encoding="utf-8",
    )
    pfx = tmp_path / "synthetic.pfx"
    pfx.write_bytes(b"synthetic credential for fake signing tool")
    script = SCRIPT.parents[1] / "servers" / "windows" / "sign-backend.ps1"
    env = {**os.environ, "PATH": str(fake_tools) + os.pathsep + os.environ.get("PATH", ""),
           "PYTHONHOME": str(python_root), "AUTOYOU_TEST_ROOT": str(tmp_path / "state"),
           "AUTOYOU_TEST_SIGN_FAILURE": "1" if signing_fails else "0"}
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
         "-BundleRoot", str(root), "-IncludeModules", "-PfxPath", str(pfx),
         "-SkipReleaseLegalGate", "-SkipLegalBundleCheck"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60,
    )
    if signing_fails:
        assert result.returncode != 0
        assert (root / "runtime_integrity.json").read_bytes() == before
        with pytest.raises(ValueError, match="Unsigned runtime file changed"):
            MODULE.reconcile(root)
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert module.read_bytes().endswith(b" simulated signature")
        assert MODULE.reconcile(root) == 0
        signed_module = module.read_bytes()
        explicit = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
             "-FilePath", str(module), "-PfxPath", str(pfx), "-SkipReleaseLegalGate"],
            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60,
        )
        assert explicit.returncode != 0
        assert "individual tracked runtime file" in explicit.stderr
        assert module.read_bytes() == signed_module
        assert MODULE.reconcile(root) == 0
