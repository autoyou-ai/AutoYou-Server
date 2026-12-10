"""Describe a repository-backed agent without importing repository code."""

from __future__ import annotations

import re
from pathlib import Path


def imported_app_command(message: str, steering_target: str = "") -> str:
    """Resolve only the generated app name or its chat picker command."""
    name = str(steering_target or "").strip().lower()
    if not name:
        text = " ".join(str(message or "").lower().split()).rstrip(".!")
        if text.startswith("@"):
            name = text[1:]
        elif text.startswith("go to app ") and text.endswith(" agent"):
            name = text.removeprefix("go to ").replace(" ", "_")
    return name if re.fullmatch(r"app_[a-z0-9_]{1,50}_[0-9a-f]{8}_agent", name) else ""


def scaffold_imported_app(job_id: str, title: str, output: Path) -> dict[str, str]:
    if not re.fullmatch(r"[0-9a-f]{24}", job_id):
        raise ValueError("Invalid App Builder ID")
    slug = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")[:50].strip("_") or "project"
    name = f"app_{slug}_{job_id[:8]}_agent"
    package = output / name
    package.mkdir(parents=True, exist_ok=True)
    (package / "__init__.py").write_text('"""AutoYou agent generated from an imported project."""\n', encoding="utf-8")
    (package / "prompt.py").write_text(
        f"AGENT_NAME = {name!r}\n"
        'AGENT_DESCRIPTION = "Opens the verified project in AutoYou Website Apps."\n', encoding="utf-8",
    )
    # The only interpolated code values are identifiers and IDs validated above.
    # Neither README instructions nor repository files become host-side Python.
    (package / "agent.py").write_text(
        'from autoyou_agents.app_builder_agent.agent import create_imported_app_agent\n'
        'from .prompt import AGENT_NAME, AGENT_DESCRIPTION\n\n\n'
        f'def create_{name}(model_config):\n'
        f'    return create_imported_app_agent(model_config, AGENT_NAME, AGENT_DESCRIPTION, {job_id!r})\n',
        encoding="utf-8",
    )
    return {
        "agent_name": name,
        "title": title,
        "description": f"Open {title} on your AutoYou computer.",
        "launch_path": f"/agent/app_builder_agent/apps/{job_id}/",
    }
