from __future__ import annotations

import hashlib
import asyncio
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from autoyou_agents.assistant_agent.device_link import appearance


def clips():
    return {name: b"GIF89a" + name.encode("ascii") for name in appearance.NAMES}


def test_bundle_is_bounded_and_detects_damage():
    revision = hashlib.sha256(b"synthetic appearance").hexdigest()
    bundle = appearance.pack_bundle(revision, clips())
    assert appearance.valid_bundle(bundle, revision)
    assert not appearance.valid_bundle(bundle[:-1], revision)
    assert not appearance.valid_bundle(bundle[:-1] + bytes([bundle[-1] ^ 1]), revision)
    assert not appearance.valid_bundle(bundle, "0" * 64)
    invalid = clips()
    invalid[appearance.NAMES[0]] = b"not a GIF"
    with pytest.raises(ValueError):
        appearance.pack_bundle(revision, invalid)
    oversized = clips()
    oversized[appearance.NAMES[0]] += b"x" * appearance.SLOT_SIZE
    with pytest.raises(ValueError, match="too large"):
        appearance.pack_bundle(revision, oversized)


def test_cached_bundle_requires_the_current_revision(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOYOU_ASSISTANT_DEVICES_DIR", str(tmp_path))
    revision = hashlib.sha256(b"synthetic appearance").hexdigest()
    sync = appearance.AppearanceSync()
    path = sync.directory() / f"{revision}.bin"
    path.write_bytes(appearance.pack_bundle(revision, clips()))
    assert sync._cached(revision)
    assert sync.file_for(revision) is None
    sync.revision = revision
    assert sync.file_for(revision) == path
    assert sync.file_for("../invalid") is None


def test_world_and_skin_changes_change_the_speaker_revision():
    from shared.assistant_skin import DEFAULT_SKIN, validate_skin

    renderer = appearance.renderer
    parts = renderer.frontend(appearance.FRONTEND)
    first = validate_skin(DEFAULT_SKIN)
    second = validate_skin({**first, "world": {"enabled": True, "sky": "#123456", "objects": []}})
    third = validate_skin({**second, "palette": {**second["palette"], "glow_primary": "#ab1234"}})
    revisions = {renderer.fingerprint(parts, skin, compact=True) for skin in (first, second, third)}
    assert len(revisions) == 3


def test_render_works_without_private_repositories(tmp_path):
    pytest.importorskip("playwright.sync_api")
    pytest.importorskip("PIL")
    source = appearance.renderer.SERVER
    standalone = tmp_path / "server"
    files = (
        "autoyou_agents/assistant_agent/device_link/appearance_renderer.py",
        "autoyou_agents/assistant_agent/website/frontend/index.html",
        "autoyou_agents/assistant_agent/website/frontend/assets/app.js",
        "shared/__init__.py",
        "shared/assistant_skin.py",
        "shared/assistant_world.py",
    )
    for name in files:
        target = standalone / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, target)
    render = standalone / files[0]
    result = subprocess.run(
        [sys.executable, "-I", str(render), "--skin", "classic", "--only", "idle", "--view", "portrait"],
        cwd=tmp_path, capture_output=True, text=True, timeout=120,
    )
    if "Install a Chromium browser for speaker appearance sync" in result.stderr:
        pytest.skip("Chromium unavailable")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "assistant-speaker-assets" / "idle.gif").read_bytes().startswith((b"GIF87a", b"GIF89a"))
    assert not (tmp_path / "autoyou-esp32").exists()
    assert not (tmp_path / "AutoYou-Connect").exists()


def test_stale_render_does_not_replace_newer_appearance(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOYOU_ASSISTANT_DEVICES_DIR", str(tmp_path))
    revision = "a" * 64
    sync = appearance.AppearanceSync()

    class Process:
        async def wait(self):
            return 0

    async def fake_process(*args, **kwargs):
        output = args[args.index("--output") + 1]
        from pathlib import Path

        Path(output).mkdir()
        for name, data in clips().items():
            (Path(output) / name).write_bytes(data)
        return Process()

    monkeypatch.setattr(appearance.asyncio, "create_subprocess_exec", fake_process)
    monkeypatch.setattr(appearance, "snapshot", lambda: ("b" * 64, {}))
    assert asyncio.run(sync._render(revision, {})) is False
    assert not (sync.directory() / f"{revision}.bin").exists()
