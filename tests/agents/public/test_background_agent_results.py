"""Asynchronous tools report their stored outcome into the initiating chat."""

from types import SimpleNamespace

import pytest

from autoyou_agents.shared_tools import outbox


@pytest.mark.parametrize("goal", [False, True])
def test_training_watches_the_actual_job_instead_of_the_start_ack(monkeypatch, goal):
    from autoyou_agents.fine_tuning_agent import agent

    watchers = []
    monkeypatch.setattr(outbox, "watch_background_operation", lambda reader, **kwargs: watchers.append((reader, kwargs)))
    failed = {"status": "failed", "error": "Synthetic accelerator failure"}
    if goal:
        monkeypatch.setattr(agent, "_start_training_goal", lambda *args, **kwargs: {"status": "started", "goal_run_id": "synthetic-goal"})
        monkeypatch.setattr(agent, "_get_training_goal_status", lambda operation_id: failed)
        result = agent.start_training_goal("synthetic-dataset", tool_context=SimpleNamespace(state={}))
    else:
        monkeypatch.setattr(agent, "_start_training_job", lambda **kwargs: {"status": "started", "job": {"id": "synthetic-job", "status": "queued"}})
        monkeypatch.setattr(agent, "_get_training_job", lambda operation_id: {"status": "success", "job": failed})
        result = agent.start_fine_tuning_job("synthetic-dataset", tool_context=SimpleNamespace(state={}))
    assert result["status"] == "started"
    assert watchers[0][0]() == failed


def test_voice_build_watches_failure_without_bypassing_consent(monkeypatch):
    from autoyou_agents.voice_training_agent import agent

    watchers = []
    monkeypatch.setattr(outbox, "watch_background_operation", lambda reader, **kwargs: watchers.append(reader))
    monkeypatch.setattr(agent, "load_voice_clone_consent", lambda: None)
    context = SimpleNamespace(state={})
    assert agent.start_voice_training(tool_context=context)["status"] == "error"
    assert not watchers
    monkeypatch.setattr(agent, "load_voice_clone_consent", lambda: {"consent_id": "synthetic-consent"})
    monkeypatch.setattr(agent.train_model, "start_training_async", lambda **kwargs: True)
    monkeypatch.setattr(agent.train_model, "get_status", lambda: {"status": "failed", "error": "Synthetic missing runtime"})
    assert agent.start_voice_training(tool_context=context)["status"] == "success"
    assert watchers[0]()["status"] == "failed"
