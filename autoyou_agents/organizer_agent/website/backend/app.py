from pathlib import Path
from autoyou_agents.shared_tools.scheduler_mission_control import create_agent_website_app, _api_auth_error
from shared.content_library_api import register_content_routes


def authorize(request):
    # The manifest's required authentication policy is shared with the shell,
    # login/status endpoints and admin controls. Source permissions stay scoped.
    if hasattr(request, "state"):
        request.state.content_auth_agent = "organizer_agent"
    return _api_auth_error("organizer_agent", request)


def routes(app, agent_name):
    register_content_routes(app, authorize, prefix="/api/content")
    from shared.content_native import register_collection
    register_collection(app,authorize)


app = create_agent_website_app(agent_name="organizer_agent", title="My Content",
    auth_required=True,
    description="A private home for your content across AutoYou agents.",
    index_path=Path(__file__).resolve().parents[1] / "frontend" / "index.html",
    extra_routes_fn=routes)


from shared.paired_content import install_collection_sync
install_collection_sync(app, "organizer_agent")
