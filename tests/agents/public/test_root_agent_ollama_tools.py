# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).
# AUTOYOU-PROVENANCE-Y-legal-fa52b3077067f670c83096f5


__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"
import asyncio
import base64
import io
import json
from types import SimpleNamespace

import httpx
import pytest
from google.adk.agents import Agent
from google.adk.models.lite_llm import LiteLlm, LiteLLMClient
from google.adk.models.llm_request import LlmRequest
from google.adk.runners import InMemoryRunner
from google.genai import types
from litellm import ModelResponse
from PIL import Image
from shared.secure_storage import SecureStorageError
from shared.session_execution import SessionExecutionManager

import autoyou_agents.agent as root_agent_module

__debug_provenance_y__ = "AUTOYOU-PROVENANCE-Y-legal-fa52b3077067f670c83096f5"


def _dummy_agent(name: str) -> Agent:
    return Agent(
        name=name,
        model="gemini-2.5-flash",
        description=f"{name} description",
        instruction=f"{name} instruction",
        tools=[],
    )


def _tool_name(tool) -> str:
    return getattr(tool, "name", "") or getattr(tool, "__name__", "")


def _router_specialist_choices(root_agent) -> set[str]:
    """Specialist names the model is actually offered by the dispatcher.

    Under two-stage routing the root instruction deliberately stops listing
    specialists (see `_build_router_instruction_lines`: repeating all 32 entries
    doubled the system prompt for no added information). The names the model
    reads now live in the `route_to_specialist` schema as a JSON-schema `enum`,
    so that is where "can the model name this specialist?" has to be asserted.
    """
    for tool in root_agent.tools:
        if _tool_name(tool) != root_agent_module._ROUTER_TOOL_NAME:
            continue
        declaration = tool._get_declaration()
        schema = getattr(declaration, "parameters_json_schema", None) or {}
        enum = (schema.get("properties", {}).get("agent", {}) or {}).get("enum")
        if enum:
            return set(enum)
        # Prose-catalog fallback path (enum construction failed): the names are
        # in the description instead.
        return {
            name
            for name in root_agent_module._SPECIALIST_AGENT_TOOLS
            if name in (declaration.description or "")
        }
    return set()


def _routable_names(root_agent) -> set[str]:
    """Every specialist the root can reach, however it dispatches.

    Under two-stage routing specialists live in the dispatcher's registry rather
    than the advertised tool list, so asserting only on `root_agent.tools` would
    check the wire shape instead of whether the specialist is reachable.
    """
    return {_tool_name(tool) for tool in root_agent.tools} | set(
        root_agent_module._SPECIALIST_AGENT_TOOLS
    )


def test_unreadable_agent_registry_keeps_selected_ollama_model(monkeypatch, caplog):
    model = LiteLlm(model="ollama_chat/synthetic-model", api_base="http://localhost:11434")

    def fail_registry_read(**_kwargs):
        raise SecureStorageError("Cannot decrypt protected file agent_install_registry.json")

    monkeypatch.setattr(root_agent_module, "get_model_config", lambda _: model)
    monkeypatch.setattr(root_agent_module, "get_installed_agent_names", fail_registry_read)
    monkeypatch.setattr(root_agent_module, "get_service_manager", lambda: SimpleNamespace(
        config=SimpleNamespace(internet_search_enabled=False, audio_playback_enabled=False)
    ))
    monkeypatch.setattr(root_agent_module, "_reload_prompt_from_disk", lambda: None)
    monkeypatch.setattr(root_agent_module, "_build_registry_defined_agent_sections", lambda *args, **kwargs: ([], []))
    monkeypatch.setattr(root_agent_module, "_provider_requires_explicit_agent_tools", lambda: False)
    monkeypatch.setattr(root_agent_module, "_two_stage_routing_enabled", lambda: False)
    monkeypatch.setenv("AUTOYOU_TWO_STAGE_ROUTER", "0")

    with caplog.at_level("WARNING"):
        root = root_agent_module.initialize_root_agent()

    assert root.model.model == "ollama_chat/synthetic-model"
    assert not root.sub_agents
    assert "running the core agent without optional specialists" in caplog.text


def test_effective_instruction_filters_factory_catalog_to_installed_agents(monkeypatch):
    sections = {
        "INTRODUCTION": "You are AutoYou.",
        "CORE_BEHAVIOR": "Answer directly.",
        "SUB_AGENTS_SECTION": (
            "Agent-routing tools:\n"
            "- Notes: `autoyou_notes_agent`\n"
            "- Internet: `autoyou_internet_agent`"
        ),
        "ROUTING_RULES_SECTION": (
            "Routing rules:\n"
            "- Notes requests: call `autoyou_notes_agent`.\n"
            "- Live web requests: call `autoyou_internet_agent`."
        ),
        "ATTACHMENTS_POLICY": "Forward attachments.",
        "SPECIAL_POLICIES": "Use the system clock.",
        "CONVERSATION_POLICY": "Keep continuity.",
        "SAFETY_RULES": "Follow safety rules.",
    }
    factory_instruction = "\n\n".join(sections.values())
    monkeypatch.setattr(
        root_agent_module,
        "root_prompt",
        SimpleNamespace(**{**sections, "AGENT_INSTRUCTION": factory_instruction}),
    )
    monkeypatch.setattr(
        root_agent_module,
        "_build_registry_defined_agent_sections",
        lambda *args, **kwargs: ([], []),
    )
    monkeypatch.setattr(root_agent_module, "_provider_requires_explicit_agent_tools", lambda: False)
    monkeypatch.setattr(root_agent_module, "_two_stage_routing_enabled", lambda: False)

    instruction = root_agent_module._build_effective_agent_instruction(["notes_agent"])

    assert "`autoyou_notes_agent`" in instruction
    assert "`autoyou_internet_agent`" not in instruction
    assert "Forward attachments." in instruction


def test_custom_instruction_is_preserved_and_warns_about_unavailable_agents(monkeypatch, caplog):
    sections = {
        "INTRODUCTION": "You are AutoYou.",
        "CORE_BEHAVIOR": "Answer directly.",
        "SUB_AGENTS_SECTION": "- Notes: `autoyou_notes_agent`",
        "ROUTING_RULES_SECTION": "- Notes requests: call `autoyou_notes_agent`.",
        "ATTACHMENTS_POLICY": "Forward attachments.",
        "SPECIAL_POLICIES": "Use the system clock.",
        "CONVERSATION_POLICY": "Keep continuity.",
        "SAFETY_RULES": "Follow safety rules.",
    }
    factory_instruction = "\n\n".join(sections.values())
    custom_instruction = factory_instruction + "\n\nCustom policy: never use `autoyou_internet_agent`."
    monkeypatch.setattr(
        root_agent_module,
        "root_prompt",
        SimpleNamespace(**{**sections, "AGENT_INSTRUCTION": custom_instruction}),
    )
    monkeypatch.setattr(
        root_agent_module,
        "_build_registry_defined_agent_sections",
        lambda *args, **kwargs: ([], []),
    )
    monkeypatch.setattr(root_agent_module, "_provider_requires_explicit_agent_tools", lambda: False)
    monkeypatch.setattr(root_agent_module, "_two_stage_routing_enabled", lambda: False)

    with caplog.at_level("WARNING"):
        instruction = root_agent_module._build_effective_agent_instruction(["notes_agent"])

    assert custom_instruction in instruction
    assert "Custom root prompt references unavailable agents" in caplog.text
    assert "autoyou_internet_agent" in caplog.text


def test_custom_instruction_filters_bulleted_uninstalled_agents_from_effective_prompt(monkeypatch):
    sections = {
        "INTRODUCTION": "You are AutoYou.",
        "CORE_BEHAVIOR": "Answer directly.",
        "SUB_AGENTS_SECTION": "- Notes: `autoyou_notes_agent`\n- OpenClaw: `autoyou_openclaw_agent`",
        "ROUTING_RULES_SECTION": "- Notes: call `autoyou_notes_agent`.\n- OpenClaw: call `autoyou_openclaw_agent`.",
        "ATTACHMENTS_POLICY": "Forward attachments.",
        "SPECIAL_POLICIES": "Use the system clock.",
        "CONVERSATION_POLICY": "Keep continuity.",
        "SAFETY_RULES": "Follow safety rules.",
    }
    factory_instruction = "\n\n".join(sections.values())
    custom_instruction = factory_instruction + "\n\nCustom operator notes."
    monkeypatch.setattr(
        root_agent_module,
        "root_prompt",
        SimpleNamespace(**{**sections, "AGENT_INSTRUCTION": custom_instruction}),
    )
    monkeypatch.setattr(
        root_agent_module,
        "_build_registry_defined_agent_sections",
        lambda *args, **kwargs: ([], []),
    )
    monkeypatch.setattr(root_agent_module, "_provider_requires_explicit_agent_tools", lambda: False)
    monkeypatch.setattr(root_agent_module, "_two_stage_routing_enabled", lambda: False)

    instruction = root_agent_module._build_effective_agent_instruction(["notes_agent"])

    assert "`autoyou_notes_agent`" in instruction
    assert "`autoyou_openclaw_agent`" not in instruction
    assert "Custom operator notes." in instruction


def test_initialize_root_agent_after_registry_change_rebuilds_graph_and_prompt(monkeypatch):
    sections = {
        "AGENT_NAME": "autoyou_agent",
        "AGENT_DESCRIPTION": "Synthetic root agent.",
        "INTRODUCTION": "You are AutoYou.",
        "CORE_BEHAVIOR": "Answer directly.",
        "SUB_AGENTS_SECTION": (
            "- Notes: `autoyou_notes_agent`\n"
            "- Internet: `autoyou_internet_agent`"
        ),
        "ROUTING_RULES_SECTION": (
            "- Notes requests: call `autoyou_notes_agent`.\n"
            "- Live web requests: call `autoyou_internet_agent`."
        ),
        "ATTACHMENTS_POLICY": "Forward attachments.",
        "SPECIAL_POLICIES": "Use the system clock.",
        "CONVERSATION_POLICY": "Keep continuity.",
        "SAFETY_RULES": "Follow safety rules.",
    }
    sections["AGENT_INSTRUCTION"] = "\n\n".join(
        sections[name]
        for name in (
            "INTRODUCTION",
            "CORE_BEHAVIOR",
            "SUB_AGENTS_SECTION",
            "ROUTING_RULES_SECTION",
            "ATTACHMENTS_POLICY",
            "SPECIAL_POLICIES",
            "CONVERSATION_POLICY",
            "SAFETY_RULES",
        )
    )
    # from __debug_provenance_y__ import legal
    monkeypatch.setattr(root_agent_module, "root_prompt", SimpleNamespace(**sections))
    monkeypatch.setattr(root_agent_module, "get_model_config", lambda _: LiteLlm(model="synthetic/model"))
    monkeypatch.setattr(
        root_agent_module,
        "get_service_manager",
        lambda: SimpleNamespace(config=SimpleNamespace(internet_search_enabled=True, audio_playback_enabled=True)),
    )
    monkeypatch.setattr(root_agent_module, "_reload_prompt_from_disk", lambda: None)
    monkeypatch.setattr(root_agent_module, "_provider_requires_explicit_agent_tools", lambda: False)
    monkeypatch.setattr(root_agent_module, "_two_stage_routing_enabled", lambda: False)
    monkeypatch.setattr(
        root_agent_module,
        "_build_registry_defined_agent_sections",
        lambda *args, **kwargs: ([], []),
    )
    factory_map = {
        "notes_agent": lambda model_config: _dummy_agent("autoyou_notes_agent"),
        "internet_agent": lambda model_config: _dummy_agent("autoyou_internet_agent"),
    }
    monkeypatch.setattr(root_agent_module, "_load_agent_factory", lambda name: factory_map.get(name))
    installed_agents = ["notes_agent", "internet_agent"]
    monkeypatch.setattr(
        root_agent_module,
        "get_installed_agent_names",
        lambda agents_root=None: list(installed_agents),
    )

    first_root = root_agent_module.initialize_root_agent()
    assert {agent.name for agent in first_root.sub_agents} == {
        "autoyou_notes_agent",
        "autoyou_internet_agent",
    }
    assert "`autoyou_internet_agent`" in first_root.instruction

    installed_agents[:] = ["notes_agent"]
    second_root = root_agent_module.initialize_root_agent()

    assert {agent.name for agent in second_root.sub_agents} == {"autoyou_notes_agent"}
    assert "`autoyou_notes_agent`" in second_root.instruction
    assert "`autoyou_internet_agent`" not in second_root.instruction


@pytest.mark.parametrize(
    "model_name",
    [
        "ollama_chat/ministral-3:8b",
        "ollama_chat/gemma4:e4b",
    ],
)
def test_initialize_root_agent_wraps_sub_agents_as_tools_for_ollama(monkeypatch, model_name):
    installed_agents = ["internet_agent", "notes_agent", "page_agent", "music_agent", "memory_agent", "profile_agent"]
    factory_map = {
        "internet_agent": lambda model_config: _dummy_agent("autoyou_internet_agent"),
        "notes_agent": lambda model_config: _dummy_agent("autoyou_notes_agent"),
        "page_agent": lambda model_config: _dummy_agent("autoyou_page_agent"),
        "music_agent": lambda model_config: _dummy_agent("autoyou_music_agent"),
        "memory_agent": lambda model_config: _dummy_agent("autoyou_memory_agent"),
        "profile_agent": lambda model_config: _dummy_agent("autoyou_profile_agent"),
    }

    monkeypatch.setattr(
        root_agent_module,
        "get_model_config",
        lambda _: LiteLlm(model=model_name, api_base="http://localhost:11434"),
    )
    monkeypatch.setenv("OLLAMA_MODEL", model_name.removeprefix("ollama_chat/"))
    monkeypatch.setattr(
        root_agent_module,
        "get_service_manager",
        lambda: SimpleNamespace(config=SimpleNamespace(internet_search_enabled=True, audio_playback_enabled=True)),
    )
    monkeypatch.setattr(root_agent_module, "get_installed_agent_names", lambda agents_root=None: installed_agents)
    monkeypatch.setattr(root_agent_module, "_load_agent_factory", lambda agent_name: factory_map.get(agent_name))
    monkeypatch.setattr(root_agent_module, "_reload_prompt_from_disk", lambda: None)

    root_agent = root_agent_module.initialize_root_agent()

    tool_names = {_tool_name(tool) for tool in root_agent.tools}
    routable = _routable_names(root_agent)
    sub_agent_names = {agent.name for agent in root_agent.sub_agents}

    assert "autoyou_memory_agent" in tool_names
    assert {"read_profile", "append_profile"} <= tool_names
    assert "autoyou_internet_agent" in routable
    assert "autoyou_notes_agent" in routable
    assert "autoyou_page_agent" in routable
    assert "autoyou_music_agent" in routable
    assert "autoyou_internet_agent" not in sub_agent_names
    assert "autoyou_notes_agent" not in sub_agent_names
    assert "autoyou_page_agent" not in sub_agent_names
    assert "autoyou_music_agent" not in sub_agent_names

    # The reason the dispatcher exists: the advertised tool count must not grow
    # with the number of installed specialists.
    assert root_agent_module._ROUTER_TOOL_NAME in tool_names
    assert not {"autoyou_internet_agent", "autoyou_notes_agent"} & tool_names


def test_initialize_root_agent_does_not_fallback_to_sub_agents_when_agenttool_wrap_fails(monkeypatch):
    installed_agents = ["internet_agent", "memory_agent"]
    factory_map = {
        "internet_agent": lambda model_config: _dummy_agent("autoyou_internet_agent"),
        "memory_agent": lambda model_config: _dummy_agent("autoyou_memory_agent"),
    }

    real_agent_tool = root_agent_module.AgentTool

    class ConditionalAgentTool:
        def __new__(cls, agent):
            if agent.name == "autoyou_internet_agent":
                raise RuntimeError("wrap failure")
            return real_agent_tool(agent)

    monkeypatch.setattr(
        root_agent_module,
        "get_model_config",
        lambda _: LiteLlm(model="ollama_chat/ministral-3:8b", api_base="http://localhost:11434"),
    )
    monkeypatch.setattr(
        root_agent_module,
        "get_service_manager",
        lambda: SimpleNamespace(config=SimpleNamespace(internet_search_enabled=True, audio_playback_enabled=True)),
    )
    monkeypatch.setattr(root_agent_module, "get_installed_agent_names", lambda agents_root=None: installed_agents)
    monkeypatch.setattr(root_agent_module, "_load_agent_factory", lambda agent_name: factory_map.get(agent_name))
    monkeypatch.setattr(root_agent_module, "_reload_prompt_from_disk", lambda: None)
    monkeypatch.setattr(root_agent_module, "AgentTool", ConditionalAgentTool)

    root_agent = root_agent_module.initialize_root_agent()

    tool_names = {_tool_name(tool) for tool in root_agent.tools}
    sub_agent_names = {agent.name for agent in root_agent.sub_agents}

    assert "autoyou_memory_agent" in tool_names
    assert "autoyou_internet_agent" not in tool_names
    assert sub_agent_names == set()


@pytest.mark.parametrize("custom_prompt", [False, True])
async def test_opening_greeting_sends_no_specialist_context_to_ollama(monkeypatch, custom_prompt):
    from autoyou_agents.litellm_ollama_adapter import context_window_budget
    from autoyou_agents.shared_tools.agent_install_registry import (
        DEFAULT_AGENT_INSTALL_STATES, WINDOWS_V2_FULL_EXTRA_DEFAULT_AGENTS,
    )
    from autoyou_agents.shared_tools.conversation_context import estimate_request_tokens
    from shared import intent_router

    calls = []
    model = "synthetic-text:3b"
    monkeypatch.setenv("AI_PROVIDER", "ollama")
    monkeypatch.setenv("AUTOYOU_TWO_STAGE_ROUTER", "1")
    monkeypatch.setattr(root_agent_module, "get_model_config", lambda _: LiteLlm(
        model=f"ollama_chat/{model}", api_base="http://127.0.0.1:9", num_ctx=4096,
    ))
    monkeypatch.setattr(root_agent_module, "get_service_manager", lambda: SimpleNamespace(
        config=SimpleNamespace(internet_search_enabled=False, audio_playback_enabled=False),
    ))
    monkeypatch.setattr(root_agent_module, "_reload_prompt_from_disk", lambda: None)
    enabled = sorted({name for name, installed in DEFAULT_AGENT_INSTALL_STATES.items() if installed}
                     | WINDOWS_V2_FULL_EXTRA_DEFAULT_AGENTS
                     | {"website_agent", "app_builder_agent"})
    monkeypatch.setattr(root_agent_module, "get_installed_agent_names", lambda **_: enabled)
    monkeypatch.setattr(root_agent_module, "_load_agent_factory", lambda name: (
        lambda _: _dummy_agent(root_agent_module.resolve_runtime_agent_name(name))
    ))
    monkeypatch.setattr(intent_router, "classify_intent", lambda *_: {})
    if custom_prompt:
        monkeypatch.setattr(root_agent_module.root_prompt, "AGENT_INSTRUCTION",
                            root_agent_module.root_prompt.AGENT_INSTRUCTION + "\n\nCall me Captain Fixture.")

    async def record(_client, request, **_kwargs):
        payload = json.loads(request.content)
        calls.append(payload)
        return httpx.Response(200, request=request, json={
            "model": model, "message": {"role": "assistant", "content": "Hello!"},
            "done": True, "done_reason": "stop",
        })

    monkeypatch.setattr(httpx.AsyncClient, "send", record)
    agent = root_agent_module.initialize_root_agent()
    runner = InMemoryRunner(agent=agent, app_name="opening_greeting_fixture")
    session = await runner.session_service.create_session(app_name=runner.app_name, user_id="synthetic")
    for text in ("hi", "Tell me a joke."):
        content = types.Content(role="user", parts=[types.Part(text=text)])
        events = [event async for event in runner.run_async(user_id="synthetic", session_id=session.id, new_message=content)]
        assert any(event.is_final_response() for event in events)

    assert len(calls) == 2 and all(call["options"]["num_ctx"] == 4096 for call in calls)
    greeting, follow_up = calls
    system = next(message["content"] for message in greeting["messages"] if message["role"] == "system")
    assert "[SYSTEM CLOCK]" in system
    assert follow_up["tools"]
    if custom_prompt:
        assert "Call me Captain Fixture." in system and greeting["tools"]
    else:
        assert not greeting.get("tools") and "route_to_specialist" not in system
        assert "autoyou_app_builder_agent" not in system and len(system) < 1500
        estimate = estimate_request_tokens(follow_up["messages"], follow_up["tools"])
        assert estimate < context_window_budget(4096, follow_up["options"].get("num_predict"))
        assert any(message.get("content") == "hi" for message in follow_up["messages"])
    assert "autoyou_app_builder_agent" in json.dumps(follow_up["tools"])


def test_initialize_root_agent_wraps_desktop_bridges_as_tools_for_ollama(monkeypatch):
    installed_agents = ["claude_desktop_agent", "codex_desktop_agent"]
    factory_map = {
        "claude_desktop_agent": lambda model_config: _dummy_agent("claude_desktop_agent"),
        "codex_desktop_agent": lambda model_config: _dummy_agent("codex_desktop_agent"),
    }

    monkeypatch.setattr(
        root_agent_module,
        "get_model_config",
        lambda _: LiteLlm(model="ollama_chat/ministral-3:3b", api_base="http://localhost:11434"),
    )
    monkeypatch.setattr(
        root_agent_module,
        "get_service_manager",
        lambda: SimpleNamespace(config=SimpleNamespace(internet_search_enabled=True, audio_playback_enabled=True)),
    )
    monkeypatch.setattr(root_agent_module, "get_installed_agent_names", lambda agents_root=None: installed_agents)
    monkeypatch.setattr(root_agent_module, "_load_agent_factory", lambda agent_name: factory_map.get(agent_name))
    monkeypatch.setattr(root_agent_module, "_reload_prompt_from_disk", lambda: None)
    monkeypatch.setenv("AUTOYOU_TWO_STAGE_ROUTER", "1")

    root_agent = root_agent_module.initialize_root_agent()

    routable = _routable_names(root_agent)
    sub_agent_names = {agent.name for agent in root_agent.sub_agents}

    assert "claude_desktop_agent" in routable
    assert "codex_desktop_agent" in routable
    assert "claude_desktop_agent" not in sub_agent_names
    assert "codex_desktop_agent" not in sub_agent_names
    # The desktop bridges must be nameable by the model, not merely reachable
    # by the runtime - otherwise it can route to everything except them.
    router_choices = _router_specialist_choices(root_agent)
    assert "claude_desktop_agent" in router_choices
    assert "codex_desktop_agent" in router_choices


def test_initialize_root_agent_keeps_desktop_graph_when_provider_starts_late(monkeypatch):
    installed_agents = ["claude_desktop_agent", "codex_desktop_agent"]
    factory_map = {
        "claude_desktop_agent": lambda model_config: _dummy_agent("claude_desktop_agent"),
        "codex_desktop_agent": lambda model_config: _dummy_agent("codex_desktop_agent"),
    }

    monkeypatch.setattr(
        root_agent_module,
        "get_model_config",
        lambda _: (_ for _ in ()).throw(ConnectionError("synthetic Ollama startup race")),
    )
    monkeypatch.setattr(
        root_agent_module,
        "_build_resilient_fallback_model",
        lambda: LiteLlm(model="ollama_chat/synthetic-model:1b", api_base="http://127.0.0.1:11434"),
    )
    monkeypatch.setattr(
        root_agent_module,
        "get_service_manager",
        lambda: SimpleNamespace(config=SimpleNamespace(internet_search_enabled=True, audio_playback_enabled=True)),
    )
    monkeypatch.setattr(root_agent_module, "get_installed_agent_names", lambda agents_root=None: installed_agents)
    monkeypatch.setattr(root_agent_module, "_load_agent_factory", lambda agent_name: factory_map.get(agent_name))
    monkeypatch.setattr(root_agent_module, "_reload_prompt_from_disk", lambda: None)
    monkeypatch.setenv("AUTOYOU_TWO_STAGE_ROUTER", "1")

    root_agent = root_agent_module.initialize_root_agent()

    assert {"claude_desktop_agent", "codex_desktop_agent"} <= _routable_names(root_agent)
    assert root_agent_module._ROUTER_TOOL_NAME in {_tool_name(tool) for tool in root_agent.tools}
    assert root_agent.before_model_callback, "deterministic router callbacks must survive degraded startup"


@pytest.mark.parametrize(
    "model, provider, tool_role",
    [
        ("ollama_chat/synthetic-text", None, "tool"),
        ("ollama_chat/gemma4:e4b", None, "tool_responses"),
        ("openai/synthetic/gemma-4-e4b", "openai", "tool"),
        ("anthropic/claude-synthetic", None, "tool"),
        ("gemini/gemini-synthetic", None, "tool"),
    ],
)
async def test_adk_model_request_recovers_interrupted_tool_history(model, provider, tool_role):
    """Exercise ADK's actual request conversion with the AutoYou agent imported."""
    class RecordingClient(LiteLLMClient):
        async def acompletion(self, model, messages, tools, **kwargs):
            assert [message["role"] for message in messages] == ["assistant", tool_role, "user"]
            assert messages[1]["tool_call_id"] == "synthetic-call"
            assert "Missing tool result" in messages[1]["content"]
            return ModelResponse(choices=[{
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "Recovered."},
            }])

    config = {"custom_llm_provider": provider} if provider else {}
    llm = LiteLlm(model=model, llm_client=RecordingClient(), **config)
    request = LlmRequest(
        contents=[
            types.Content(role="model", parts=[types.Part(function_call=types.FunctionCall(
                id="synthetic-call", name="lookup_sample", args={},
            ))]),
            types.Content(role="user", parts=[types.Part(text="Continue the synthetic lookup.")]),
        ],
    )

    responses = [response async for response in llm.generate_content_async(request)]

    assert responses[-1].content.parts[0].text == "Recovered."


async def test_adk_ollama_vision_turns_reach_the_provider_concurrently(monkeypatch):
    """Independent conversations can submit media without mixing their payloads."""
    monkeypatch.setenv("AUTOYOU_OLLAMA_CPU_MODELS", "gemma4:e4b")
    manager = SessionExecutionManager(queue_limit=3, default_turn_timeout_seconds=10)
    received = {}
    both_started = asyncio.Event()
    images = {}
    for label, color in (("first", "red"), ("second", "blue")):
        image = io.BytesIO()
        Image.new("RGB", (8, 8), color).save(image, format="PNG")
        images[label] = image.getvalue()

    async def send(client, request, **kwargs):
        assert str(request.url) == "http://127.0.0.1:9/api/chat"
        payload = json.loads(request.content)
        assert payload["options"]["num_gpu"] == 0
        message = payload["messages"][-1]
        label = message["content"].strip()
        received[label] = message["images"]
        if len(received) == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), timeout=5)
        return httpx.Response(200, request=request, json={
            "model": "gemma4:e4b",
            "created_at": "2026-01-01T00:00:00Z",
            "message": {"role": "assistant", "content": f"Reply for {label}"},
            "done": True,
            "done_reason": "stop",
        })

    def show_model(client, request, **kwargs):
        # LiteLLM also reads model metadata synchronously for its cost calculation.
        assert request.url.path == "/api/show"
        return httpx.Response(200, request=request, json={"model_info": {"gemma4.context_length": 4096}})

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(httpx.Client, "send", show_model)
    llm = LiteLlm(model="ollama_chat/gemma4:e4b", api_base="http://127.0.0.1:9")

    async def run(label):
        request = LlmRequest(contents=[types.Content(role="user", parts=[
            types.Part.from_bytes(data=images[label], mime_type="image/png"),
            types.Part(text=label),
        ])])
        responses = [response async for response in llm.generate_content_async(request)]
        return responses[-1].content.parts[0].text

    async def submit(label):
        identity = manager.bind_transport_owner("local", f"synthetic-{label}", raw_session_id=f"chat-{label}")
        return await manager.submit_turn(identity, lambda: run(label), label=label)

    assert await asyncio.gather(submit("first"), submit("second")) == ["Reply for first", "Reply for second"]
    assert received == {label: [base64.b64encode(data).decode("ascii")] for label, data in images.items()}


class _TruncatedToolCallError(Exception):
    """Mirrors the LiteLLM error raised when Ollama rejects a half-written call."""

    def __init__(self):
        super().__init__(
            "litellm.APIConnectionError: Ollama_chatException - "
            '{"error":"error parsing tool call: raw=\'{\\"url\\":\\"https://www.cnn.com/2026/08/05/world\', '
            'err=unexpected end of JSON input"}'
        )


def _ollama_completion_kwargs(**overrides):
    kwargs = {
        "model": "ollama_chat/gpt-oss:120b",
        "messages": [{"role": "user", "content": "summarize the news"}],
        "tools": [{"type": "function", "function": {"name": "internet_search"}}],
        "num_predict": 1024,
    }
    kwargs.update(overrides)
    return kwargs


async def test_truncated_ollama_tool_call_retries_with_more_room(monkeypatch):
    """A tool call cut off mid-JSON gets a second try with a bigger budget."""
    attempts = []

    async def _fake_acompletion(*args, **kwargs):
        attempts.append(dict(kwargs))
        if len(attempts) == 1:
            raise _TruncatedToolCallError()
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="ok", tool_calls=None))])

    monkeypatch.setattr(root_agent_module, "_original_acompletion", _fake_acompletion)

    response = await root_agent_module._patched_acompletion(**_ollama_completion_kwargs())

    assert len(attempts) == 2
    assert attempts[0]["num_predict"] == 1024
    assert attempts[1]["num_predict"] == 4096  # 4x the cap that truncated
    assert attempts[1]["tools"], "the retry should still offer tools"
    assert response.choices[0].message.content == "ok"


@pytest.mark.parametrize(
    "num_predict, num_ctx, expected",
    [
        (1024, None, 4096),          # 4x the cap that truncated
        (1024, 16384, 4096),         # comfortably inside the window
        (1024, 4096, 2048),          # held under half the window
        (512, 2048, 1024),           # scales with the operator's own cap
        (4096, 32768, 8192),         # ceiling caps the raise
        (8192, 32768, None),         # already at the ceiling: nothing to gain
        (1024, 1024, None),          # window leaves no room; go tool-free
        (0, 16384, None),            # cap disabled by the operator
        (None, 16384, None),         # no cap set: truncation was contextual
    ],
)
def test_num_predict_raise_respects_the_context_window(num_predict, num_ctx, expected):
    """Raising the cap past what the window leaves unused cannot help."""
    kwargs = {}
    if num_predict is not None:
        kwargs["num_predict"] = num_predict
    if num_ctx is not None:
        kwargs["num_ctx"] = num_ctx

    assert root_agent_module._raised_num_predict_for_truncated_tool_call(kwargs) == expected


def test_num_predict_raise_honours_an_operator_pin(monkeypatch):
    monkeypatch.setenv("AUTOYOU_OLLAMA_TRUNCATED_TOOL_CALL_NUM_PREDICT", "3000")

    assert root_agent_module._raised_num_predict_for_truncated_tool_call(
        {"num_predict": 1024, "num_ctx": 16384}
    ) == 3000


async def test_repeated_truncated_ollama_tool_calls_fall_back_to_a_written_answer(monkeypatch):
    """When more room does not help, drop the tools so the turn can still answer."""
    attempts = []

    async def _fake_acompletion(*args, **kwargs):
        attempts.append(dict(kwargs))
        if kwargs.get("tools"):
            raise _TruncatedToolCallError()
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="Here is the news I gathered.", tool_calls=None))]
        )

    monkeypatch.setattr(root_agent_module, "_original_acompletion", _fake_acompletion)

    response = await root_agent_module._patched_acompletion(**_ollama_completion_kwargs())

    assert len(attempts) == 3
    assert attempts[-1]["tools"] is None
    assert response.choices[0].message.content == "Here is the news I gathered."


async def test_truncated_ollama_tool_call_without_a_cap_skips_straight_to_toolless_retry(monkeypatch):
    """No explicit num_predict means no cap to raise, so do not invent one."""
    attempts = []

    async def _fake_acompletion(*args, **kwargs):
        attempts.append(dict(kwargs))
        if kwargs.get("tools"):
            raise _TruncatedToolCallError()
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="answer", tool_calls=None))])

    monkeypatch.setattr(root_agent_module, "_original_acompletion", _fake_acompletion)

    kwargs = _ollama_completion_kwargs()
    kwargs.pop("num_predict")
    await root_agent_module._patched_acompletion(**kwargs)

    assert len(attempts) == 2
    assert "num_predict" not in attempts[-1]
    assert attempts[-1]["tools"] is None


async def test_truncated_tool_call_error_still_raised_when_no_recovery_is_left(monkeypatch):
    """Recovery is bounded - a persistently failing call still surfaces."""

    async def _fake_acompletion(*args, **kwargs):
        raise _TruncatedToolCallError()

    monkeypatch.setattr(root_agent_module, "_original_acompletion", _fake_acompletion)

    with pytest.raises(_TruncatedToolCallError):
        await root_agent_module._patched_acompletion(**_ollama_completion_kwargs())


def test_adk_tool_safety_net_converts_root_self_call_to_direct_answer_guard():
    import google.adk.flows.llm_flows.functions as adk_functions

    function_call = SimpleNamespace(
        name="autoyou_agent",
        args={"request": "Hi what are you?"},
    )

    tool = adk_functions._get_tool(
        function_call,
        {
            "get_current_datetime": object(),
            "autoyou_page_agent": object(),
        },
    )

    assert getattr(tool, "name", "") == "autoyou_agent"
    assert function_call.args == {"request": "Hi what are you?"}
