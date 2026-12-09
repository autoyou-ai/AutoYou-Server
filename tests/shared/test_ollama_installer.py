# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Ollama is installed for this user only, and only when its download verifies.

Downloads are served by an in-memory transport and installers by a recorded
runner; nothing reaches the network or installs software.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import hashlib
import io
import os
import subprocess
import tarfile
from pathlib import Path

import httpx
import pytest

from shared import ollama_installer as installer


@pytest.fixture(autouse=True)
def _own_test_root(tmp_path, monkeypatch):
    """Each test installs into its own folder inside pytest's temporary space."""
    monkeypatch.setenv("AUTOYOU_TEST_ROOT", str(tmp_path / "test-root"))


def test_every_install_location_is_inside_the_test_root(tmp_path):
    root = Path(os.environ["AUTOYOU_TEST_ROOT"]).resolve()
    for platform in ("darwin", "windows", "linux"):
        plan = installer.install_plan(platform=platform, machine="arm64", environ={}, home=tmp_path)
        assert root in plan.executable.resolve().parents, plan
        assert plan.url.startswith("https://ollama.com/download/")
        assert plan.manual is False


def test_a_sandboxed_mac_app_installs_nothing_itself():
    plan = installer.install_plan(platform="darwin", environ={"APP_SANDBOX_CONTAINER_ID": "synthetic"})
    assert plan.manual is True and plan.to_dict()["download_page"] == installer.OLLAMA_DOWNLOAD_PAGE


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def test_a_download_reports_progress_and_never_leaves_a_partial_file(tmp_path):
    payload = b"x" * (600 * 1024)
    seen = []
    target = tmp_path / "Ollama-darwin.zip"

    written = installer.download_file(
        "https://download.invalid/Ollama-darwin.zip",
        target,
        progress=lambda done, total: seen.append((done, total)),
        client=_client(lambda request: httpx.Response(200, content=payload, headers={"content-length": str(len(payload))})),
    )

    assert written == len(payload) and target.read_bytes() == payload
    assert seen[-1] == (len(payload), len(payload)) and len(seen) >= 2
    assert not list(tmp_path.glob("*.part"))


@pytest.mark.parametrize("response, error", [
    (lambda request: httpx.Response(503), installer.InstallError),
    (lambda request: (_ for _ in ()).throw(httpx.ConnectError("synthetic offline")), installer.InstallError),
])
def test_a_failed_download_leaves_nothing_behind(tmp_path, response, error):
    target = tmp_path / "OllamaSetup.exe"
    with pytest.raises(error):
        installer.download_file("https://download.invalid/OllamaSetup.exe", target, client=_client(response))
    assert list(tmp_path.iterdir()) == []


def test_a_cancelled_download_leaves_nothing_behind(tmp_path):
    target = tmp_path / "Ollama-darwin.zip"
    with pytest.raises(installer.InstallCancelled):
        installer.download_file(
            "https://download.invalid/Ollama-darwin.zip",
            target,
            cancelled=lambda: True,
            client=_client(lambda request: httpx.Response(200, content=b"x" * 4096)),
        )
    assert list(tmp_path.iterdir()) == []


class Runner:
    """Records commands; ``ditto`` unpacks a synthetic app, ``codesign`` answers as told."""

    def __init__(self, *, signed=True, team="SYNTHETIC01", authenticode_ok=True, installer_code=0):
        self.calls = []
        self.signed = signed
        self.team = team
        self.authenticode_ok = authenticode_ok
        self.installer_code = installer_code

    def __call__(self, args, **kwargs):
        self.calls.append(list(args))
        name = Path(args[0]).name
        if name == "ditto":
            app = Path(args[-1]) / "Ollama.app" / "Contents" / "Resources"
            app.mkdir(parents=True)
            (app / "ollama").write_text("synthetic")
            return subprocess.CompletedProcess(args, 0, "", "")
        if name == "codesign" and "--verify" in args:
            return subprocess.CompletedProcess(args, 0 if self.signed else 1, "", "")
        if name == "codesign":
            return subprocess.CompletedProcess(args, 0, "", f"Identifier=com.electron.ollama\nTeamIdentifier={self.team}\n")
        if name == "powershell":
            return subprocess.CompletedProcess(args, 0 if self.authenticode_ok else 3, "", "")
        return subprocess.CompletedProcess(args, self.installer_code, "", "")


def _mac_plan(tmp_path):
    return installer.install_plan(platform="darwin", environ={}, home=tmp_path)


def test_a_signed_mac_app_is_installed_for_this_user(tmp_path):
    plan = _mac_plan(tmp_path)
    archive = tmp_path / "Ollama-darwin.zip"
    archive.write_bytes(b"synthetic zip")
    runner = Runner()

    executable = installer.install_downloaded(plan, archive, runner=runner)

    assert executable == plan.executable and executable.is_file()
    assert [call[0] for call in runner.calls] == ["ditto", "codesign", "codesign"]
    assert not (plan.install_root / ".autoyou-ollama-staging").exists()


@pytest.mark.parametrize("runner", [Runner(signed=False), Runner(team="not set")])
def test_an_unsigned_mac_app_is_refused(tmp_path, runner):
    plan = _mac_plan(tmp_path)
    archive = tmp_path / "Ollama-darwin.zip"
    archive.write_bytes(b"synthetic zip")

    with pytest.raises(installer.InstallError, match="sign"):
        installer.install_downloaded(plan, archive, runner=runner)
    assert not (plan.install_root / "Ollama.app").exists()
    assert not (plan.install_root / ".autoyou-ollama-staging").exists()


def test_the_windows_installer_runs_only_with_a_valid_signature(tmp_path):
    plan = installer.install_plan(platform="windows", environ={}, home=tmp_path)
    archive = tmp_path / "OllamaSetup.exe"
    archive.write_bytes(b"synthetic exe")

    refused = Runner(authenticode_ok=False)
    with pytest.raises(installer.InstallError, match="signed"):
        installer.install_downloaded(plan, archive, runner=refused)
    assert [call[0] for call in refused.calls] == ["powershell"]

    accepted = Runner()
    original = accepted.__call__

    def run_and_place(args, **kwargs):
        result = original(args, **kwargs)
        if Path(args[0]).name == "OllamaSetup.exe":
            plan.executable.parent.mkdir(parents=True, exist_ok=True)
            plan.executable.write_text("synthetic")
        return result

    assert installer.install_downloaded(plan, archive, runner=run_and_place) == plan.executable
    assert "/VERYSILENT" in accepted.calls[-1]


def _linux_archive(tmp_path):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as bundle:
        data = b"#!/bin/sh\necho synthetic\n"
        info = tarfile.TarInfo("bin/ollama")
        info.size = len(data)
        info.mode = 0o644
        bundle.addfile(info, io.BytesIO(data))
    archive = tmp_path / "ollama-linux-amd64.tgz"
    archive.write_bytes(buffer.getvalue())
    return archive


def test_a_linux_archive_installs_only_with_a_matching_checksum(tmp_path):
    plan = installer.install_plan(platform="linux", machine="x86_64", environ={}, home=tmp_path)
    archive = _linux_archive(tmp_path)
    good = hashlib.sha256(archive.read_bytes()).hexdigest()

    bad_list = _client(lambda request: httpx.Response(200, text=f"{'0' * 64}  ./ollama-linux-amd64.tgz\n"))
    with pytest.raises(installer.InstallError, match="checksum"):
        installer.install_downloaded(plan, archive, client=bad_list)
    assert not plan.executable.exists()

    good_list = _client(lambda request: httpx.Response(200, text=f"{good}  ./ollama-linux-amd64.tgz\n"))
    executable = installer.install_downloaded(plan, archive, client=good_list)
    assert executable.is_file() and os.access(executable, os.X_OK)


def test_an_installed_copy_is_found_where_the_plan_put_it(tmp_path, monkeypatch):
    plan = _mac_plan(tmp_path)
    monkeypatch.setattr(installer.shutil, "which", lambda name: None)
    monkeypatch.setattr("shared.platform_runtime.find_bundled_ollama_executable", lambda anchor: None)
    assert installer.find_ollama_executable(plan=plan) is None

    plan.executable.parent.mkdir(parents=True)
    plan.executable.write_text("synthetic")
    assert installer.find_ollama_executable(plan=plan) == str(plan.executable)
