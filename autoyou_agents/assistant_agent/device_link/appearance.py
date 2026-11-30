# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
"""Render the shared Assistant appearance into a bounded speaker asset bundle."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import logging
import re
import struct
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

from . import appearance_renderer as renderer
from . import settings as device_settings

LOGGER = logging.getLogger(__name__)
MAGIC = b"AYLOOK01"
HEADER = struct.Struct("<8sII64s32s16x")
ENTRY = struct.Struct("<32sIIHH")
SLOT_SIZE = 2 * 1024 * 1024
MAX_PAYLOAD = SLOT_SIZE - HEADER.size
NAMES = tuple(sorted(f"{renderer.PREFIX[view]}{clip}.gif" for view in renderer.VIEWS for clip in renderer.CLIPS))
FRONTEND = renderer.SERVER / "autoyou_agents" / "assistant_agent" / "website" / "frontend"
_REVISION = re.compile(r"^[0-9a-f]{64}$")


def pack_bundle(revision: str, clips: Dict[str, bytes]) -> bytes:
    """Pack only the known robot clips; the device assigns the slot sequence."""
    if not _REVISION.fullmatch(revision) or set(clips) != set(NAMES):
        raise ValueError("Invalid appearance revision or clip set")
    table, data = bytearray(), bytearray()
    for name in NAMES:
        image = clips[name]
        if not image.startswith((b"GIF87a", b"GIF89a")):
            raise ValueError("A speaker clip is not a GIF")
        table.extend(ENTRY.pack(name.encode("ascii"), len(image), len(data), 240, 240))
        data.extend(b"ZZ" + image)
    payload = bytes(table + data)
    archive = struct.pack("<III", len(NAMES), sum(payload) & 0xffff, len(payload)) + payload
    if len(archive) > MAX_PAYLOAD:
        raise ValueError("The appearance is too large for this speaker")
    return HEADER.pack(MAGIC, len(archive), 0, revision.encode("ascii"), hashlib.sha256(archive).digest()) + archive


def valid_bundle(data: bytes, revision: str) -> bool:
    if len(data) < HEADER.size or not _REVISION.fullmatch(revision):
        return False
    magic, size, _sequence, stored_revision, digest = HEADER.unpack_from(data)
    return (magic == MAGIC and size <= MAX_PAYLOAD and len(data) == HEADER.size + size
            and stored_revision == revision.encode("ascii")
            and hashlib.sha256(data[HEADER.size:]).digest() == digest)


def _smaller_gif(raw: bytes, stride: int, colors: int) -> bytes:
    from PIL import Image

    image = Image.open(io.BytesIO(raw))
    frames = []
    delay = int(image.info.get("duration", 100))
    for index in range(0, image.n_frames, stride):
        image.seek(index)
        frames.append(image.convert("RGB"))
    sample = frames[::max(1, len(frames) // 6)]
    sheet = Image.new("RGB", (240 * len(sample), 240))
    for index, frame in enumerate(sample):
        sheet.paste(frame, (240 * index, 0))
    palette = sheet.quantize(colors=colors, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    mapped = [frame.quantize(palette=palette, dither=Image.Dither.NONE) for frame in frames]
    result = io.BytesIO()
    mapped[0].save(result, format="GIF", save_all=True, append_images=mapped[1:],
                   duration=delay * stride, loop=0, optimize=True, disposal=1)
    return result.getvalue()


def pack_fitting_bundle(revision: str, clips: Dict[str, bytes]) -> bytes:
    """Reduce animation detail for unusually complex worlds before rejecting them."""
    for stride, colors in ((1, 64), (2, 32), (3, 16)):
        if stride != 1:
            clips = {name: _smaller_gif(image, stride, colors) for name, image in clips.items()}
        try:
            return pack_bundle(revision, clips)
        except ValueError as exc:
            if "too large" not in str(exc):
                raise
    raise ValueError("The appearance is too large for this speaker")


def snapshot() -> tuple[str, Dict[str, Any]]:
    from shared.assistant_skin import get_active_skin

    skin = get_active_skin()
    parts = renderer.frontend(FRONTEND)
    return renderer.fingerprint(parts, skin, compact=True), skin


class AppearanceSync:
    def __init__(self) -> None:
        self.revision = ""
        self.state = "waiting"
        self._process: Optional[asyncio.subprocess.Process] = None

    def directory(self) -> Path:
        directory = device_settings.device_dir() / "appearance"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        return directory

    def file_for(self, revision: str) -> Optional[Path]:
        if revision != self.revision or not _REVISION.fullmatch(revision):
            return None
        path = self.directory() / f"{revision}.bin"
        return path if path.is_file() else None

    def _cached(self, revision: str) -> bool:
        path = self.directory() / f"{revision}.bin"
        try:
            return valid_bundle(path.read_bytes(), revision)
        except OSError:
            return False

    async def _render(self, revision: str, skin: Dict[str, Any]) -> bool:
        with tempfile.TemporaryDirectory(prefix="render-", dir=self.directory()) as tmp:
            folder = Path(tmp)
            skin_file = folder / "skin.json"
            skin_file.write_text(json.dumps(skin), encoding="utf-8")
            clips = folder / "clips"
            self._process = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "autoyou_agents.assistant_agent.device_link.appearance_renderer",
                "--skin", str(skin_file), "--output", str(clips), "--compact",
                cwd=str(renderer.SERVER), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                code = await asyncio.wait_for(self._process.wait(), timeout=600)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                with contextlib.suppress(ProcessLookupError):
                    self._process.terminate()
                await self._process.wait()
                raise
            finally:
                self._process = None
            if code != 0:
                raise RuntimeError("Speaker appearance rendering failed")
            if (await asyncio.to_thread(snapshot))[0] != revision:
                return False  # the owner changed the appearance while it was rendering
            bundle = await asyncio.to_thread(pack_fitting_bundle, revision,
                                             {name: (clips / name).read_bytes() for name in NAMES})
            target = self.directory() / f"{revision}.bin"
            temporary = folder / "appearance.bin"
            temporary.write_bytes(bundle)
            temporary.replace(target)
        # Bound the cache; a file currently being sent may be retained on Windows.
        paths = sorted(self.directory().glob("*.bin"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in paths[3:]:
            with contextlib.suppress(OSError):
                path.unlink()
        return True

    async def run(self, hub: Any) -> None:
        last_seen = ""
        while True:
            if not any(link.appearance_revision is not None for link in hub.links.values()):
                await asyncio.sleep(3)
                continue
            try:
                revision, skin = await asyncio.to_thread(snapshot)
                if revision != last_seen:
                    last_seen = revision
                    await asyncio.sleep(3)  # coalesce changes in the website editor
                    continue
                if revision != self.revision:
                    self.revision = ""
                    self.state = "rendering"
                    ready = await asyncio.to_thread(self._cached, revision)
                    if not ready:
                        ready = await self._render(revision, skin)
                    if not ready:
                        continue
                    self.revision, self.state = revision, "ready"
                await hub.broadcast_appearance(self.revision)
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # keep the previous device assets and retry later
                self.revision, self.state = "", "error"
                LOGGER.warning("Speaker appearance sync failed: %s", type(exc).__name__)
                await asyncio.sleep(60)
