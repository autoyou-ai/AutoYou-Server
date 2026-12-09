# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Local AI status and one-consent setup, for the admin page and the desktop apps.

- ``GET  /api/local-ai/status``: what local AI needs, the model in use, and
  the setup's progress (``shared.local_ai_setup``).
- ``POST /api/local-ai/setup`` with ``{"consent": true}``: install Ollama if
  needed, start it, download a model if needed, then restart the assistant.
- ``POST /api/local-ai/setup/cancel``: stop a running setup.
- ``POST /api/local-ai/prompt/dismiss``: "Not now"; the offer is not shown
  again on its own, and stays available in AI & Models.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

from typing import Any, Callable, Dict

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from shared.local_ai_setup import SetupSettings
from shared.ollama_capabilities import normalize_ollama_model_name

_OLLAMA_PROVIDERS = {"ollama", "ollama_gateway"}


def local_ai_settings(server: Any) -> SetupSettings:
    """The setup's view of the configuration, read fresh each time."""
    cfg = server.STATE.config or server._default_config()
    ollama_cfg = cfg.get("ollama") if isinstance(cfg.get("ollama"), dict) else {}
    provider_cfg = cfg.get("ai_provider") if isinstance(cfg.get("ai_provider"), dict) else {}
    provider = str(provider_cfg.get("provider") or server.os.getenv("AI_PROVIDER") or "ollama").strip().lower()
    api_base = str(ollama_cfg.get("api_base") or server.os.getenv("OLLAMA_API_BASE") or "http://localhost:11434").strip()
    configured = normalize_ollama_model_name(ollama_cfg.get("model") or server.os.getenv("OLLAMA_MODEL") or "")
    setup_cfg = cfg.get("local_ai_setup") if isinstance(cfg.get("local_ai_setup"), dict) else {}
    return SetupSettings(
        api_base=api_base.rstrip("/"),
        configured_model=configured,
        starter_model=str(server.DEFAULT_WIZARD_MODEL or "").strip(),
        uses_ollama=provider in _OLLAMA_PROVIDERS,
        local=bool(server._is_local_ollama_api_base(api_base)),
        dismissed=bool(setup_cfg.get("prompt_dismissed")) or bool(getattr(server.STATE, "local_ai_prompt_dismissed", False)),
    )


def register_routes(admin_app: FastAPI, auth_app: FastAPI, server: Any) -> Dict[str, Callable[..., Any]]:
    def _unauthorized() -> JSONResponse:
        return JSONResponse({"success": False, "error": "Not authenticated"}, status_code=401)

    async def _status_payload() -> Dict[str, Any]:
        settings = local_ai_settings(server)
        payload = await server.asyncio.to_thread(server.local_ai_setup.status, settings)
        payload["success"] = True
        return payload

    def _on_ready(loop: Any, api_base: str) -> Callable[[Any], None]:
        """Point every model consumer at the new model and restart the assistant on it."""
        def handler(resolution: Any) -> None:
            server.model_library_service.forget_local_models(api_base, notify=False)
            server._on_local_models_changed(api_base, restart_agent=True, wait=True, loop=loop)
        return handler

    @admin_app.get("/api/local-ai/status")
    async def admin_local_ai_status(request: Request):
        if server._require_login(request):
            return _unauthorized()
        return JSONResponse(await _status_payload())

    @admin_app.post("/api/local-ai/setup")
    async def admin_local_ai_setup(request: Request):
        if server._require_login(request):
            return _unauthorized()
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict) or body.get("consent") is not True:
            return JSONResponse(
                {"success": False, "error": "Setting up local AI downloads software; it starts only when you agree."},
                status_code=400,
            )
        settings = local_ai_settings(server)
        if not settings.uses_ollama:
            return JSONResponse({"success": False, "error": "Local AI is not the selected AI provider."}, status_code=409)
        server.local_ai_setup.start(
            settings,
            on_ready=_on_ready(server.asyncio.get_running_loop(), settings.api_base),
        )
        return JSONResponse(await _status_payload())

    @admin_app.post("/api/local-ai/setup/cancel")
    async def admin_local_ai_setup_cancel(request: Request):
        if server._require_login(request):
            return _unauthorized()
        server.local_ai_setup.cancel()
        return JSONResponse(await _status_payload())

    @admin_app.post("/api/local-ai/prompt/dismiss")
    async def admin_local_ai_prompt_dismiss(request: Request):
        if server._require_login(request):
            return _unauthorized()
        server.STATE.local_ai_prompt_dismissed = True
        if not server._config_write_block_reason():
            try:
                cfg = server._loaded_config_for_update()
                cfg.setdefault("local_ai_setup", {})["prompt_dismissed"] = True
                server._persist_state_config(cfg)
            except Exception as exc:
                # The answer still holds until AutoYou restarts.
                server.LOGGER.debug("Local AI prompt answer was not saved: %s", exc)
        return JSONResponse(await _status_payload())

    return {
        "admin_local_ai_status": admin_local_ai_status,
        "admin_local_ai_setup": admin_local_ai_setup,
        "admin_local_ai_setup_cancel": admin_local_ai_setup_cancel,
        "admin_local_ai_prompt_dismiss": admin_local_ai_prompt_dismiss,
    }
