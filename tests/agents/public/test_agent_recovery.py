"""Failures reach their conversation and existing local specialists can recover."""

import asyncio
from types import SimpleNamespace

import pytest
from google.adk.agents import Agent
from google.adk.tools import AgentTool

from autoyou_agents.shared_tools import agent_recovery as recovery
from autoyou_agents.shared_tools.coding_handoff import PENDING_AGENT_HANDOFF_TARGET_STATE_KEY


@pytest.mark.parametrize("response", [
    {"status": "error", "message": "Synthetic dependency missing"},
    {"success": False, "error": "Synthetic failure"},
    {"status": "success", "returncode": 2, "stderr": "Synthetic command failure"},
    {"data": {"exit_code": 1}},
    {"error": "Synthetic tool failure"}, {"errors": ["Synthetic failure"]},
    {"ok": False}, {"status_code": 503}, "Error fetching synthetic data", "Failed to run synthetic tool",
    '{"status":"failed","message":"Synthetic failure"}',
])
def test_explicit_failures_are_detected(response):
    assert recovery.tool_failure(response)


@pytest.mark.parametrize("response", [
    {"status": "success", "stdout": "error: a test printed this"},
    {"status": "started"}, {"status": "not_found"}, "I will check the error logs.",
    {"exit_code": 0},
])
def test_success_progress_and_empty_search_results_are_not_failures(response):
    assert not recovery.tool_failure(response)


def test_failure_message_keeps_the_observed_process_or_http_code():
    assert "exit code 7" in recovery.tool_failure({"status": "error", "exit_code": 7, "stdout": "Synthetic output", "stderr": ""})
    assert "HTTP 503" in recovery.tool_failure({"status_code": 503})


def _context():
    return SimpleNamespace(state={}, invocation_id="synthetic-invocation")


def test_failure_is_reported_once_and_handed_to_available_coding_agent(monkeypatch):
    delivered = []
    monkeypatch.setattr(recovery, "post_follow_up", lambda message, **kwargs: delivered.append(message) or {"status": "success"})
    monkeypatch.setattr(recovery, "_available_repair_agent", lambda source: "autoyou_coding_agent")
    context = _context()
    tool = SimpleNamespace(name="render")
    response = {"status": "error", "message": "Synthetic renderer crashed"}
    for _ in range(2):
        asyncio.run(recovery._record_failure("autoyou_media_generation_agent", tool, {}, context, response))
    assert len(delivered) == 1
    assert "failed" in delivered[0]
    assert context.state[PENDING_AGENT_HANDOFF_TARGET_STATE_KEY] == "autoyou_coding_agent"
    assert context.state[recovery.FAILURES_KEY]["delivery"] == "success"


def test_repair_returns_to_the_original_specialist_once_for_verification(monkeypatch):
    from autoyou_agents.shared_tools.coding_handoff import PENDING_AGENT_HANDOFF_REQUEST_STATE_KEY

    monkeypatch.setattr(recovery, "post_follow_up", lambda *a, **k: {"status": "success"})
    monkeypatch.setattr(recovery, "_available_repair_agent", lambda source: "autoyou_coding_agent")
    context = _context()
    asyncio.run(recovery._record_failure("autoyou_notes_agent", SimpleNamespace(name="synthetic_read"), {}, context, {"status": "error", "message": "Synthetic failure"}))
    context.state[PENDING_AGENT_HANDOFF_TARGET_STATE_KEY] = ""
    asyncio.run(recovery._record_failure("autoyou_agent", SimpleNamespace(name="autoyou_coding_agent"), {}, context, "Repair checked with local tools."))
    assert context.state[PENDING_AGENT_HANDOFF_TARGET_STATE_KEY] == "autoyou_notes_agent"
    assert "Verify the actual result" in context.state[PENDING_AGENT_HANDOFF_REQUEST_STATE_KEY]
    context.state[PENDING_AGENT_HANDOFF_TARGET_STATE_KEY] = ""
    asyncio.run(recovery._record_failure("autoyou_agent", SimpleNamespace(name="autoyou_coding_agent"), {}, context, "Same repair result."))
    assert not context.state[PENDING_AGENT_HANDOFF_TARGET_STATE_KEY]


@pytest.mark.parametrize("agent,response", [
    ("autoyou_coding_agent", {"status": "error", "message": "Synthetic crash"}),
    ("autoyou_cli_agent", {"status": "error", "message": "Synthetic crash"}),
    ("autoyou_media_generation_agent", {"status": "error", "message": "Missing dependency", "install_required": True}),
    ("autoyou_notes_agent", {"status": "error", "message": "Permission denied"}),
])
def test_repair_agents_do_not_loop_or_bypass_missing_user_approval(monkeypatch, agent, response):
    monkeypatch.setattr(recovery, "post_follow_up", lambda *a, **k: {"status": "success"})
    monkeypatch.setattr(recovery, "_available_repair_agent", lambda source: pytest.fail("Must not start another agent"))
    context = _context()
    asyncio.run(recovery._record_failure(agent, SimpleNamespace(name="synthetic"), {}, context, response))
    assert not context.state.get(PENDING_AGENT_HANDOFF_TARGET_STATE_KEY)


def test_recursive_install_preserves_agent_callbacks_and_is_idempotent(monkeypatch):
    called = []

    def existing(tool, args, tool_context, tool_response):
        called.append(True)

    nested = Agent(name="nested", model="synthetic", after_tool_callback=existing)
    native = Agent(name="native", model="synthetic")
    root = Agent(name="root", model="synthetic", sub_agents=[native], tools=[AgentTool(nested)])
    recovery.install_agent_recovery(root)
    recovery.install_agent_recovery(root)
    for agent in (root, native, nested):
        assert len(agent.on_tool_error_callback) == 1
        assert len(agent.before_model_callback) == 1
    assert len(nested.after_tool_callback) == 2
    monkeypatch.setattr(recovery, "post_follow_up", lambda *a, **k: {"status": "success"})
    monkeypatch.setattr(recovery, "_available_repair_agent", lambda source: "")
    context = _context()
    args = (SimpleNamespace(name="synthetic"), {}, context, {"status": "error", "message": "Synthetic failure"})
    assert asyncio.run(nested.after_tool_callback[0](*args)) is None
    nested.after_tool_callback[1](*args)
    assert called == [True]


def test_unverified_failure_overrides_a_models_invented_success_and_clears_after_retry(monkeypatch):
    from google.adk.models import LlmResponse
    from google.genai import types

    monkeypatch.setattr(recovery, "post_follow_up", lambda *a, **k: {"status": "success"})
    monkeypatch.setattr(recovery, "_available_repair_agent", lambda source: "")
    agent = Agent(name="synthetic_agent", model="synthetic")
    recovery.install_agent_recovery(agent)
    context = _context()
    tool = SimpleNamespace(name="render")
    asyncio.run(recovery._record_failure(agent.name, tool, {}, context, {"status": "error", "message": "Synthetic renderer missing"}))
    response = LlmResponse(content=types.Content(role="model", parts=[types.Part.from_text(text="Successfully processed!")]))
    # Rewritten in place and not returned, so later after-model callbacks still run.
    assert asyncio.run(agent.after_model_callback[0](context, response)) is None
    assert "Synthetic renderer missing" in response.content.parts[0].text
    assert "Successfully processed!" not in response.content.parts[0].text
    asyncio.run(recovery._record_failure(agent.name, tool, {}, context, {"status": "success"}))
    assert asyncio.run(agent.after_model_callback[0](context, response)) is None


def test_nested_agent_incidents_keep_the_parent_invocation_id():
    from autoyou_agents.shared_tools import agent_execution as execution

    token = execution._PARENT_SCOPE.set(execution._Scope(SimpleNamespace(invocation_id="synthetic-parent")))
    try:
        assert execution.execution_invocation_id(SimpleNamespace(invocation_id="synthetic-child")) == "synthetic-parent"
    finally:
        execution._PARENT_SCOPE.reset(token)
