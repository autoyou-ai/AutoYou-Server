# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""The wake word model as a speaker receives it (PROTOCOL.md section 7).

The speaker runs the same detector as every AutoYou client (``shared/wake_word``).
Templates travel as base64 little-endian float32, which a microcontroller can
load without parsing tens of thousands of JSON numbers.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import base64
from typing import Any, Dict, Mapping, Optional

import numpy as np


def compact(payload: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """``assistant_mode.device_model_payload`` for a speaker; None when unusable."""
    from shared import wake_word as ww

    if not payload or payload.get("version") != ww.MODEL_VERSION or payload.get("n_mfcc") != ww.N_MFCC:
        return None
    templates = []
    for item in list(payload.get("templates") or [])[: ww.MAX_TEMPLATES]:
        values = np.asarray(item.get("mfcc") or [], dtype="<f4")
        if values.ndim != 2 or values.shape[1] != ww.N_MFCC:
            return None
        templates.append({"frames": int(values.shape[0]),
                          "mfcc": base64.b64encode(values.tobytes()).decode("ascii")})
    phrase = str(payload.get("wake_phrase") or payload.get("phrase") or "").strip()
    if not templates or not phrase:
        return None
    return {
        "phrase": phrase,
        "threshold": payload["distance_threshold"],
        "hop_frames": payload["evaluation_hop_frames"],
        "speech_frame_dbfs": payload["speech_frame_dbfs"],
        "min_speech_frame_ratio": payload["min_speech_frame_ratio"],
        "refractory_seconds": payload["refractory_seconds"],
        "templates": templates,
    }
