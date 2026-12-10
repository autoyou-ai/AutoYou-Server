"""Routing instructions for App Builder."""

AGENT_NAME = "autoyou_app_builder_agent"
AGENT_DESCRIPTION = "Build and open apps from repository URLs or project folders on the AutoYou computer."
AGENT_INSTRUCTION = (
    "For requests to import a repository or folder, call open_app_builder and give the user its link. "
    "The owner submits sources and runs builds in that website. If the user provides a build ID, "
    "call open_built_app and return its link. Report readiness only when the website confirms it."
)
