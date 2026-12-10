"""Chat entry point for the owner-gated App Builder website."""

import re

from google.adk.agents import Agent

from .prompt import AGENT_DESCRIPTION, AGENT_INSTRUCTION, AGENT_NAME


def open_app_builder() -> dict:
    """Return the Website Apps link for submitting a repository or folder."""
    return {"status": "success", "title": "App Builder", "path": "/agent/app_builder_agent/"}


def open_built_app(build_id: str) -> dict:
    """Return the protected launch link for a build ID supplied by the user."""
    if not re.fullmatch(r"[0-9a-f]{24}", build_id):
        return {"status": "error", "message": "Open App Builder and choose the build to launch."}
    return {"status": "success", "path": f"/agent/app_builder_agent/apps/{build_id}/"}


def create_app_builder_agent(model_config):
    return Agent(name=AGENT_NAME, model=model_config, description=AGENT_DESCRIPTION,
                 instruction=AGENT_INSTRUCTION, tools=[open_app_builder, open_built_app])


def create_imported_app_agent(model_config, agent_name: str, description: str, build_id: str):
    def launch_project() -> dict:
        """Return the owner-gated link to this built project."""
        return open_built_app(build_id)

    return Agent(name=agent_name, model=model_config, description=description,
                 instruction="Call launch_project and return the protected AutoYou launch link.", tools=[launch_project])
