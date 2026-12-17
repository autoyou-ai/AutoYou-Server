"""Keep specialist checkpoints in the owning conversation during long runs.

ADK AgentTool's child session is disposable. Persist AutoYou's checkpoint state
through the parent's existing session service before each next model call,
without creating a separate history or plaintext store.
"""

from __future__ import annotations

import hashlib
import json
import time
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.events import Event, EventActions
from google.adk.tools import AgentTool
from google.adk.tools.tool_context import ToolContext


_EVENT_CACHE_SIZE = 256
_CHECKPOINT_PREFIXES = ("_autoyou_coding_", "_autoyou_active_coding_", "_autoyou_pending_")
_CHECKPOINT_KEYS = {"_autoyou_session_control", "_autoyou_web_research_scope"}
_WORK_PREFIX = "_autoyou_specialist_work_"
RESUMING_SPECIALIST_KEY = "temp:_autoyou_resuming_specialist"
DURABLE_SPECIALISTS = frozenset({
    "coding_agent", "website_agent", "agent_builder_agent", "cli_agent", "app_builder_agent",
    "files_agent", "media_generation_agent",
})


@dataclass
class _Scope:
    parent: Any
    digest: str = ""
    specialist: str = ""
    continuing: bool = False


_PARENT_SCOPE: ContextVar[_Scope | None] = ContextVar("autoyou_parent_agent_tool", default=None)


def continuing_specialist_work(agent_name: str) -> bool:
    """The saved request is context, not a new one-shot command to replay."""
    scope = _PARENT_SCOPE.get()
    return bool(scope and scope.continuing and scope.specialist == agent_name)


def latest_resumable_work(state: Any) -> dict[str, Any] | None:
    data = state.to_dict() if hasattr(state, "to_dict") else dict(state)
    candidates = (
        record for key, record in data.items()
        if key.startswith(_WORK_PREFIX) and isinstance(record, dict)
        and key == f"{_WORK_PREFIX}{record.get('specialist')}"
        and record.get("status") in {"running", "waiting"}
    )
    return max(candidates, key=lambda record: record.get("updated_at", 0), default=None)


def specialist_waiting_message(record: dict[str, Any]) -> str:
    return f"Waiting for {record['wait_for']}. Send `/resume` followed by your update to continue."


def specialist_resume_request(record: dict[str, Any], update: str) -> str:
    wait_for = record.get("wait_for")
    waiting = f"Required update: {wait_for}\n" if wait_for else ""
    return (
        f"Resume the saved task. Original request: {record['request']}\n"
        f"Recorded progress: {record.get('progress') or 'No completed step was recorded.'}\n"
        f"Next step: {record.get('next_step') or 'Inspect the current state and continue the original task.'}\n"
        f"{waiting}"
        f"User update: {update or 'Continue from the checkpoint.'}\n"
        "If a required update is still missing, save the waiting checkpoint again. "
        "Check the current workspace before repeating a write or any other operation that may already have completed."
    )


async def _append_checkpoint(parent: Any, author: str, delta: dict[str, Any]) -> None:
    invocation = parent._invocation_context
    await invocation.session_service.append_event(
        invocation.session,
        Event(author=author, invocation_id=invocation.invocation_id,
              actions=EventActions(state_delta=delta), custom_metadata={"autoyou_specialist_checkpoint": True}),
    )
    parent.state.update(delta)
    bound_session_event_cache(parent)


async def _save_work(scope: _Scope, record: dict[str, Any]) -> dict[str, Any]:
    record = {**record, "updated_at": time.time()}
    await _append_checkpoint(scope.parent, scope.specialist, {_WORK_PREFIX + scope.specialist: record})
    return record


async def checkpoint_specialist_work(
    progress: str, next_step: str, tool_context: ToolContext, wait_for: str = ""
) -> dict[str, Any]:
    """Save verified progress and the next action for a task that spans turns.

    Leave wait_for empty to keep working. Set wait_for only when the user asks
    to pause or a real user update is required. Call it on its own when pausing.
    """
    scope = _PARENT_SCOPE.get()
    if scope is None or not scope.specialist or tool_context.agent_name != scope.specialist:
        return {"status": "unavailable", "message": "This task has no owning specialist checkpoint."}
    record = scope.parent.state.get(_WORK_PREFIX + scope.specialist)
    if not record or record.get("status") != "running":
        return {"status": "unavailable", "message": "This specialist has no active task to checkpoint."}
    waiting_for = wait_for.strip()[:500]
    record = await _save_work(scope, {
        **record,
        "progress": progress.strip()[:2000],
        "next_step": next_step.strip()[:1000],
        "wait_for": waiting_for,
        "status": "waiting" if waiting_for else "running",
    })
    if waiting_for:
        tool_context.actions.skip_summarization = True
        tool_context._invocation_context.end_invocation = True
        return {"status": "waiting", "message": specialist_waiting_message(record)}
    scope.continuing = True
    return {"status": "checkpoint_saved"}


def execution_invocation_id(context: Any) -> str:
    """Use one incident owner across disposable nested specialist sessions."""
    scope = _PARENT_SCOPE.get()
    owner = scope.parent if scope is not None else context
    invocation = getattr(owner, "_invocation_context", None)
    return str(getattr(owner, "invocation_id", "") or getattr(invocation, "invocation_id", "") or "")


def bound_session_event_cache(context: Any) -> None:
    """Bound the working event list; the owning session service retains history."""
    invocation = getattr(context, "_invocation_context", None)
    session = getattr(invocation, "session", None)
    events = getattr(session, "events", None)
    if not isinstance(events, list) or len(events) <= _EVENT_CACHE_SIZE + 32:
        return
    # Plain InMemorySessionService is itself the history store. Only prune it
    # for an explicitly owned, disposable AgentTool child.
    scope = _PARENT_SCOPE.get()
    is_owned_child = scope is not None and context is not scope.parent
    if not is_owned_child and type(getattr(invocation, "session_service", None)).__name__ == "InMemorySessionService":
        return
    cut = len(events) - _EVENT_CACHE_SIZE
    # Retain the function-call/response group at the boundary, omitting its
    # already persisted checkpoint-only events (a single tool may run for months).
    anchor = cut
    while anchor > 0 and getattr(getattr(events[anchor], "content", None), "role", None) != "model":
        anchor -= 1
    group = [event for event in events[anchor:cut] if getattr(event, "content", None) is not None]
    goal = None
    for event in events[:cut]:
        content = getattr(event, "content", None)
        if getattr(content, "role", None) == "user" and any(getattr(p, "text", None) for p in (getattr(content, "parts", None) or [])):
            goal = event
    events[:] = ([goal] if goal is not None and all(goal is not event for event in group) else []) + group + events[cut:]


async def checkpoint_agent_state(callback_context: Any, llm_request: Any = None) -> None:
    """Flush a specialist's checkpoint before it asks the model for more work."""
    del llm_request
    scope = _PARENT_SCOPE.get()
    if scope is not None:
        state = callback_context.state
        data = state.to_dict() if hasattr(state, "to_dict") else dict(state)
        delta = {key: value for key, value in data.items()
                 if key in _CHECKPOINT_KEYS or key.startswith(_CHECKPOINT_PREFIXES)}
        serialized = json.dumps(delta, sort_keys=True, ensure_ascii=True, allow_nan=False)
        digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        if delta and digest != scope.digest:
            # append_event commits through the same protected/persistent session
            # service used by chat. A failed checkpoint stops before more work.
            await _append_checkpoint(scope.parent, callback_context.agent_name, json.loads(serialized))
            scope.digest = digest
    bound_session_event_cache(callback_context)


class CheckpointedAgentTool(AgentTool):
    """An ADK AgentTool with a durable checkpoint owner and bounded child cache."""

    def __init__(self, agent, *args, durable_work: bool = False, **kwargs):
        super().__init__(agent, *args, **kwargs)
        self.durable_work = durable_work and isinstance(agent, LlmAgent) and agent.input_schema is None
        if isinstance(agent, LlmAgent):
            callbacks = agent.before_model_callback
            callbacks = callbacks if isinstance(callbacks, list) else ([callbacks] if callbacks else [])
            if checkpoint_agent_state not in callbacks:
                agent.before_model_callback = [checkpoint_agent_state, *callbacks]
            if self.durable_work and checkpoint_specialist_work not in agent.tools:
                agent.tools = [*agent.tools, checkpoint_specialist_work]

    async def run_async(self, *, args, tool_context):
        existing = _PARENT_SCOPE.get()
        scope = _Scope(
            existing.parent if existing else tool_context,
            specialist=existing.specialist if existing else (self.name if self.durable_work else ""),
        )
        token = _PARENT_SCOPE.set(scope)
        try:
            if scope.specialist and existing is None:
                return await self._run_with_checkpoint(args, scope)
            return await super().run_async(args=args, tool_context=tool_context)
        finally:
            _PARENT_SCOPE.reset(token)

    async def _run_with_checkpoint(self, args: dict[str, Any], scope: _Scope) -> Any:
        parent = scope.parent
        key = _WORK_PREFIX + self.name
        running_key = f"temp:{key}_running"
        if parent.state.get(running_key):
            return "This specialist is already running the task."
        request = args.get("request")
        if not isinstance(request, str) or not request.strip():
            return await super().run_async(args=args, tool_context=parent)
        if self.name == "autoyou_files_agent":
            from autoyou_agents.admin_agent.admin_tool import _extract_totp_reply_code

            # Authentication replies belong to the existing Files auth flow.
            # Never save a one-time code as a task or overwrite a pending task.
            if _extract_totp_reply_code(request):
                scope.specialist = ""
                return await super().run_async(args=args, tool_context=parent)
        previous = parent.state.get(key) or {}
        invocation_id = execution_invocation_id(parent)
        resuming = parent.state.get(RESUMING_SPECIALIST_KEY) == self.name
        if resuming:
            parent.state[RESUMING_SPECIALIST_KEY] = ""
            scope.continuing = True
        elif previous.get("status") == "waiting":
            return specialist_waiting_message(previous)
        elif previous.get("status") == "running" and previous.get("invocation_id") == invocation_id:
            return "This specialist is already running the task."
        record = {
            **(previous if resuming else {"request": request[:8000]}),
            "specialist": self.name,
            "invocation_id": invocation_id,
            "status": "running",
            "wait_for": "",
        }
        parent.state[running_key] = True
        try:
            record = await _save_work(scope, record)
            result = await super().run_async(args=args, tool_context=parent)
            record = parent.state.get(key) or record
            if record["status"] == "waiting":
                return specialist_waiting_message(record)
            await _save_work(scope, {**record, "status": "completed"})
            return result
        finally:
            parent.state[running_key] = False
