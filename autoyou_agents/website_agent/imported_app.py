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
    login = ""
    if preview_path and job.get("app_view") == "api":
        schema = escape(job.get("app_openapi_path", "/openapi.json") or "", quote=True)
        content = (
            f'<main class="cli api-console"><form id="api-form" data-preview="{escape(preview_path, quote=True)}"'
            f' data-schema="{schema}">'
            '<div id="api-operations" hidden><label for="api-operation">Operation</label>'
            '<select id="api-operation"></select></div>'
            '<fieldset id="api-manual"><label for="api-path">Request path</label><div class="source-row">'
            '<select id="api-method" aria-label="HTTP method"><option>GET</option><option>POST</option>'
            '<option>PUT</option><option>PATCH</option><option>DELETE</option></select>'
            f'<input id="api-path" aria-label="API path" value="{escape(job["app_entry"], quote=True)}" required>'
            '</div></fieldset>'
            '<fieldset id="api-parameters" hidden><legend>Parameters</legend><div class="api-fields"></div></fieldset>'
            '<fieldset id="api-properties" hidden><legend>Request body</legend><div class="api-fields"></div></fieldset>'
            '<div id="api-json" hidden><label for="request-json">Request JSON</label>'
            '<textarea id="request-json" placeholder="{}" maxlength="64000" disabled></textarea></div>'
            '<button id="api-send" type="submit">Send request</button></form>'
            '<pre id="run-output" aria-live="polite" hidden></pre></main>'
            f'<script src="{base}assets/api.js" defer></script>'
        )
    elif preview_path:
        link = preview_path.rstrip("/") + job.get("app_entry", "/")
        content = (f'<iframe title="{title}" src="{escape(link, quote=True)}" '
                   'sandbox="allow-scripts allow-forms allow-downloads" referrerpolicy="no-referrer"></iframe>')
        if (job.get("plan") or {}).get("framework") == "fastapi-project":
            login = (
                f'<details id="initial-app-login" class="initial-login" data-job="{escape(job["id"], quote=True)}">'
                '<summary>Initial app login</summary><div>'
                '<p id="initial-login-status" role="status"></p>'
                '<dl id="initial-login-values" hidden><dt>Email</dt><dd><code id="initial-login-email"></code></dd>'
                '<dt>Password</dt><dd><code id="initial-login-password"></code></dd></dl>'
                f'</div></details><script src="{base}assets/app.js" defer></script>'
            )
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
            '<a href="/websites">Website Apps</a></header>' + login + content + '</body></html>')
