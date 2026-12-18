#!/usr/bin/env python3
# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.

"""Pull a model through an Ollama API endpoint, including a native host Ollama."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from shared.local_model_policy import starter_model


_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def pull_model(model: str, api_base: str) -> None:
    model = str(model or "").strip()
    if not _MODEL_RE.fullmatch(model):
        raise ValueError("Model tag contains unsupported characters")
    base = str(api_base or "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        raise ValueError("OLLAMA_API_BASE must be an HTTP or HTTPS URL")

    with urllib.request.urlopen(f"{base}/api/tags", timeout=10) as response:
        installed = json.load(response).get("models", [])
    tagged = model if ":" in model else f"{model}:latest"
    if any(item.get("name") in {model, tagged} for item in installed):
        print(f"Ollama already has {model}", flush=True)
        return

    payload = json.dumps({"name": model, "stream": True}).encode("utf-8")
    request = urllib.request.Request(
        f"{base}/api/pull",
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "AutoYou-model-setup/1"},
        method="POST",
    )
    last_status = ""
    last_percent = -10
    last_print = 0.0
    completed = False
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            for raw_line in response:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                update = json.loads(line)
                if update.get("error"):
                    raise RuntimeError(str(update["error"]))
                status = str(update.get("status") or "working")
                total = int(update.get("total") or 0)
                done = int(update.get("completed") or 0)
                percent = int(100 * done / total) if total > 0 else -1
                now = time.monotonic()
                should_print = status != last_status or (percent >= 0 and percent >= last_percent + 10) or now - last_print >= 15
                if should_print:
                    detail = f" {percent}%" if percent >= 0 else ""
                    print(f"Ollama {status}{detail}", flush=True)
                    last_status = status
                    last_percent = percent
                    last_print = now
                if status.lower() == "success":
                    completed = True
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not reach Ollama at {base}: {exc}") from exc

    if not completed:
        raise RuntimeError(f"Ollama ended the pull without confirming success for {model}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", nargs="?", default=os.getenv("OLLAMA_MODEL", "auto"))
    args = parser.parse_args()
    api_base = os.getenv("OLLAMA_API_BASE", "http://host.docker.internal:11434")
    model = starter_model(args.model)
    pull_model(model, api_base)
    print(f"Ollama model ready: {model}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
