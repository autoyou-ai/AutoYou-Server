# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Firmware images the owner sends to a paired device over the air."""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import hashlib
import re
import struct
from typing import Dict

# An ESP32-S3 application partition in the XiaoZhi 16 MB layout.
MAX_IMAGE_BYTES = 0x3F0000
IMAGE_MAGIC = 0xE9
APP_DESC_MAGIC = 0xABCD5432
APP_DESC_OFFSET = 32  # image header (24) + first segment header (8)
CHIP_NAMES = {0x0000: "esp32", 0x0002: "esp32s2", 0x0005: "esp32c3", 0x0009: "esp32s3",
              0x000C: "esp32c2", 0x000D: "esp32c6", 0x0010: "esp32h2", 0x0012: "esp32p4", 0x0017: "esp32c5"}


def _text(value: bytes) -> str:
    return value.split(b"\0", 1)[0].decode("utf-8", "replace").strip()


def names_board(data: bytes, board: str) -> bool:
    """Whether an image names this board, as a whole word.

    Boards of one family differ in screen and power wiring, so "x" must not
    match an image for "x-a".
    """
    word = rb"[A-Za-z0-9_.-]"
    pattern = rb"(?<!" + word + rb")" + re.escape(board.encode("utf-8")) + rb"(?!" + word + rb")"
    return re.search(pattern, data) is not None


def inspect_image(data: bytes) -> Dict[str, str]:
    """Version and identity of an application image, or ValueError saying why not."""
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("This file is larger than the device's application slot.")
    if len(data) < APP_DESC_OFFSET + 256 or data[0] != IMAGE_MAGIC:
        raise ValueError("This is not an ESP32 application image (xiaozhi.bin).")
    magic = struct.unpack_from("<I", data, APP_DESC_OFFSET)[0]
    if magic != APP_DESC_MAGIC:
        # A merged full-flash image starts with the bootloader, which has no
        # application description there.
        raise ValueError("Upload the application image (xiaozhi.bin), not a merged or bootloader image.")
    chip_id = struct.unpack_from("<H", data, 12)[0]
    base = APP_DESC_OFFSET
    return {
        "chip": CHIP_NAMES.get(chip_id, f"chip-{chip_id}"),
        "version": _text(data[base + 16:base + 48]),
        "project": _text(data[base + 48:base + 80]),
        "elf_sha256": data[base + 144:base + 176].hex(),
        "sha256": hashlib.sha256(data).hexdigest(),
    }
