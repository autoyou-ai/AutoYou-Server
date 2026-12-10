"""Publish the frontend descriptor for an isolated repository-backed agent."""

from html import escape

from autoyou_agents.shared_tools.frontend_manifest import build_frontend_manifest


def imported_app_frontend(agent: dict[str, str]) -> dict:
    manifest = build_frontend_manifest(
        agent_name=agent["agent_name"], title=agent["title"], description=agent["description"],
        requires_proxy_registration=False, category="create", keywords=["app builder", "imported project"],
    )
    path = agent["launch_path"]
    return {**manifest, "imported_app": True, "has_frontend": True, "frontend_port_registered": True,
            "proxy_path": path, "launch_path": path, "open_url": path}


def imported_app_page(job: dict, preview_path: str = "") -> str:
    title = escape(job["title"])
    base = "/agent/app_builder_agent/"
    if preview_path and job.get("app_view") == "api":
        content = (
            f'<main class="cli"><form id="api-form" data-preview="{escape(preview_path, quote=True)}">'
            '<label for="api-path">API request</label><div class="source-row">'
            '<select id="api-method" aria-label="HTTP method"><option>GET</option><option>POST</option>'
            '<option>PUT</option><option>PATCH</option><option>DELETE</option></select>'
            f'<input id="api-path" aria-label="API path" value="{escape(job["app_entry"], quote=True)}" required>'
            '<button type="submit">Send</button></div>'
            '<label class="body-label" for="request-json" hidden>Request JSON</label>'
            '<textarea id="request-json" placeholder="{}" maxlength="64000" hidden></textarea>'
            '</form><pre id="run-output" aria-live="polite"></pre></main>'
            f'<script src="{base}assets/app.js" defer></script>'
        )
    elif preview_path:
        link = preview_path.rstrip("/") + job.get("app_entry", "/")
        content = (f'<iframe title="{title}" src="{escape(link, quote=True)}" '
                   'sandbox="allow-scripts allow-forms allow-downloads" referrerpolicy="no-referrer"></iframe>')
    else:
        content = (f'<main class="cli"><form id="run-form" data-job="{job["id"]}">'
                   '<label for="run-input">Arguments (optional)</label>'
                   '<input id="run-input" autocomplete="off" maxlength="1024" placeholder="--help">'
                   '<button type="submit">Run</button></form><pre id="run-output" aria-live="polite"></pre></main>'
                   f'<script src="{base}assets/app.js" defer></script>')
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{title}</title><link rel="stylesheet" href="{base}assets/styles.css"></head>'
            f'<body class="app-view"><header class="top"><a href="{base}">App Builder</a><h1>{title}</h1>'
            '<a href="/websites">Website Apps</a></header>' + content + '</body></html>')
