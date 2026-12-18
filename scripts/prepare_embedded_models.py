#!/usr/bin/env python3
# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.

"""Prepare local AI models before starting embedded AutoYou."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from shared.embedded_model_setup import prepare_media_models, prepare_models as _prepare_models


def _enabled(name: str) -> bool:
    return str(os.getenv(name, "0")).strip().lower() in {"1", "true", "yes", "on"}


def prepare_models(*, include_ollama: bool = False, include_media: bool | None = None) -> dict[str, str]:
    if include_media is None:
        include_media = _enabled("AUTOYOU_PREPARE_MEDIA_MODELS")
    return _prepare_models(include_ollama=include_ollama, include_media=include_media)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--start-server",
        action="store_true",
        help="Start the standard AutoYou server after model preparation.",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="Prepare Ollama, the Qwen chat model, speech models, image weights and video weights.",
    )
    args = parser.parse_args()

    if not args.full and _enabled("AUTOYOU_PREPARE_OLLAMA_MODEL"):
        # Resolve in the server container where the selected GPU devices and
        # memory limits are visible. Keep the exact tag through execv.
        from scripts.pull_ollama_model import pull_model
        from shared.local_model_policy import starter_model
        model = starter_model()
        pull_model(model, os.environ["OLLAMA_API_BASE"])
        os.environ["OLLAMA_MODEL"] = model

    result = prepare_models(include_ollama=args.full, include_media=True if args.full else None)
    print(
        "Embedded speech models are ready: "
        f"STT={result['stt_model']}; TTS={result['tts_model']}",
        flush=True,
    )
    if "media_engine" in result:
        print("Embedded image and video models are ready", flush=True)
    if "ollama_model" in result:
        print(f"Embedded chat model is ready: {result['ollama_model']}", flush=True)
    if args.start_server:
        os.execv(
            sys.executable,
            [sys.executable, "server.py", "--admin", "8001", "--ai-agent", "8081"],
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
