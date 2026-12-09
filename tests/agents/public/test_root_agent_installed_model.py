# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""The default agents run on whichever Ollama model is installed.

The configured model is missing and a different one is installed: the real
root agent and every specialist installed by default build on the installed
model, and a chat turn is answered by it. With no model at all the graph still
builds, so the local AI setup can add one without restarting into an error.
Each case runs in its own process (the root agent is built at import) under a
private ``AUTOYOU_TEST_ROOT``, against a loopback stand-in for Ollama.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import json
import os
import subprocess
import sys
from pathlib import Path

from tests.support.root_agent_model_probe import CONFIGURED, INSTALLED

SERVER_ROOT = Path(__file__).resolve().parents[3]


def _probe(mode: str, test_root: Path) -> dict:
    env = dict(os.environ)
    for name in ("AUTOYOU_EFFECTIVE_OLLAMA_MODEL", "AUTOYOU_EFFECTIVE_OLLAMA_MODEL_FOR", "AUTOYOU_ACTIVE_OLLAMA_MODEL",
                 "GOOGLE_API_KEY", "OPENROUTER_API_KEY", "LITELLM_MODEL"):
        env.pop(name, None)
    env.update({"AUTOYOU_TEST_ROOT": str(test_root), "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
                "PYTHONPATH": str(SERVER_ROOT)})
    completed = subprocess.run(
        [sys.executable, "-m", "tests.support.root_agent_model_probe", mode],
        cwd=SERVER_ROOT, env=env, capture_output=True, text=True, timeout=240,
    )
    assert completed.returncode == 0, completed.stderr[-4000:]
    report = json.loads(completed.stdout.strip().splitlines()[-1])
    report["warnings"] = [line for line in completed.stderr.splitlines()
                          if line.startswith(("WARNING:", "ERROR:")) and "ollama" in line.lower()]
    return report


def test_every_default_agent_runs_on_the_installed_model(tmp_path):
    report = _probe("installed", tmp_path)

    assert report["root_model"] == f"ollama_chat/{INSTALLED}"
    assert len(report["specialists"]) >= 10, report["specialists"]
    assert {name: model for name, model in report["models"].items() if model != f"ollama_chat/{INSTALLED}"} == {}
    assert report["chat_models"] == [INSTALLED]
    assert report["reply"] == "Synthetic reply from the installed model."
    assert report["warnings"] == []


def test_the_default_agents_still_build_with_no_model_installed(tmp_path):
    report = _probe("none", tmp_path)

    assert report["root_model"] == f"ollama_chat/{CONFIGURED}"
    assert len(report["specialists"]) >= 10, report["specialists"]
