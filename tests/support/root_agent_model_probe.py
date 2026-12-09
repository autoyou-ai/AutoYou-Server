# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Build the real root agent against a stand-in Ollama and report its models.

Run in its own process (``python -m tests.support.root_agent_model_probe
installed|none``) because importing ``autoyou_agents.agent`` builds the root
agent once, from the environment of that moment. The Ollama it talks to is a
loopback stand-in, so nothing reaches the user's Ollama or downloads a model.
Prints one JSON line: every agent's model, the specialists built by default,
the models Ollama was asked to chat with, and the reply to one chat turn.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import asyncio
import json
import os
import sys

from tests.support.fake_ollama import FakeOllama

CONFIGURED = "synthetic-configured:3b"
INSTALLED = "synthetic-installed:4b"


def _walk(agent, models, seen) -> None:
    if id(agent) in seen:
        return
    seen.add(id(agent))
    model = getattr(agent, "model", None)
    models[str(agent.name)] = str(getattr(model, "model", model) or "")
    for sub in getattr(agent, "sub_agents", None) or []:
        _walk(sub, models, seen)
    for tool in getattr(agent, "tools", None) or []:
        inner = getattr(tool, "agent", None)
        if inner is not None:
            _walk(inner, models, seen)


async def _chat(root) -> list:
    from google.adk.runners import InMemoryRunner
    from google.genai import types

    runner = InMemoryRunner(agent=root, app_name="autoyou-model-probe")
    session = await runner.session_service.create_session(app_name="autoyou-model-probe", user_id="synthetic-user")
    texts = []
    async for event in runner.run_async(
        user_id="synthetic-user",
        session_id=session.id,
        new_message=types.Content(role="user", parts=[types.Part(text="Say hello")]),
    ):
        texts.extend(part.text for part in (getattr(event.content, "parts", None) or []) if getattr(part, "text", None))
    return texts


def main(mode: str) -> dict:
    installed = [{"name": INSTALLED, "model": INSTALLED, "modified_at": "2026-11-01T00:00:00Z",
                  "details": {"family": "synthetic"}}]
    fake = FakeOllama(installed if mode == "installed" else []).start()
    os.environ.update({"AI_PROVIDER": "ollama", "USE_GOOGLE_API": "false",
                       "OLLAMA_API_BASE": fake.api_base, "OLLAMA_MODEL": CONFIGURED})
    try:
        import autoyou_agents.agent as root_module

        # Specialists sit behind the dispatcher tool, so record each one as the root builds it.
        specialists = []
        original = root_module._install_conversation_continuity_callbacks

        def record(agent):
            specialists.append(agent)
            return original(agent)

        root_module._install_conversation_continuity_callbacks = record
        try:
            root = root_module.initialize_root_agent()
        finally:
            root_module._install_conversation_continuity_callbacks = original

        models, seen = {}, set()
        _walk(root, models, seen)
        for agent in specialists:
            _walk(agent, models, seen)
        reply = asyncio.run(_chat(root)) if mode == "installed" else []
        return {
            "root_model": models.get(str(root.name), ""),
            "models": models,
            "specialists": sorted(str(agent.name) for agent in specialists),
            "chat_models": sorted({str(body.get("model")) for _, path, body in fake.requests if path == "/api/chat"}),
            "reply": reply[-1] if reply else "",
        }
    finally:
        fake.stop()


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1] if len(sys.argv) > 1 else "installed")))
