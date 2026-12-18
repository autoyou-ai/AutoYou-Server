# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Hardware-aware first-run recommendation shared by bootstrap, installers and server.

Use stable capacities for the tag. A model already resident in VRAM must not
cause a different recommendation after a restart. The context policy handles
current usage, measured cache cost and offload separately.
"""
from __future__ import annotations

import os
from typing import Optional

from shared.gpu_memory import GIB, GpuMemory, detect_gpu_memory, system_memory_limit

SMALL = "qwen3.5:4b"
MEDIUM = "qwen3.5:9b"
LARGE = "qwen4:35b-a3b"
MODEL_DOWNLOAD_BYTES = {SMALL: 3_400_000_000, MEDIUM: 6_600_000_000, LARGE: 37_000_000_000}


def recommend_model(ram_bytes: int, gpu: Optional[GpuMemory]) -> str:
    """Leave room for STT, speech synthesis, the OS and the model context."""
    ram = ram_bytes / GIB
    if not gpu:
        return MEDIUM if ram > 24 else SMALL
    capacity = gpu.total_bytes / GIB
    # Allow for driver reservations on nominal 32 GiB cards. Unified systems
    # must also have room for the OS in the same physical memory pool.
    if capacity >= 31 and ram >= (47 if gpu.unified else 31):
        return LARGE
    if capacity >= 10 and ram >= 15:
        return MEDIUM
    return SMALL


def starter_model(configured: Optional[str] = None) -> str:
    tag = (os.getenv("OLLAMA_MODEL", "") if configured is None else configured).strip()
    if tag and tag.casefold() != "auto":
        return tag
    return recommend_model(system_memory_limit(), detect_gpu_memory())
