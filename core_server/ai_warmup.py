# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Warm the AI worker and the model as soon as the worker is up.

The first message after a start took 53.8 s (owner report 2026-11-03): ADK
builds the agent tree (the root and its specialists) on first use, and Ollama
loads the model. Both happen here in the background once the worker answers
its health check, so the first message does not pay for them.

- The tree is built by `GET /apps/<app>/app-info`, which loads the app into
  ADK's agent cache (the instance the first chat then uses) without a session
  or a model call.
- The model is loaded by a prompt-less `/api/generate`, with the same `num_ctx`
  the agent will ask for (a different context size would make Ollama load the
  model again on the first chat) and the same keep-alive. Automatic sizing
  waits for the agent tree to record its hardware-dependent choice first.
- Ollama then reports (`/api/ps`) how much of the model went onto the GPU. If
  part spilled onto the CPU, warm-up tries a smaller window and records it
  after Ollama loads it. Chat then uses the window that is already warm.

Set `AUTOYOU_WARM_AI_ON_START=0` to turn it off.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import asyncio
import json
import logging
import os
import time
import urllib.request
from typing import Any, Callable, Dict, Optional

from shared.ollama_context_policy import (
    MIN_NUM_CTX,
    context_limit,
    context_sizing_mode,
    ollama_cpu_only,
    record_context_limit,
    resolve_ollama_keep_alive,
)

logger = logging.getLogger(__name__)

WARMUP_ENV = "AUTOYOU_WARM_AI_ON_START"
# A model with less than this share of its bytes on the GPU counts as spilled.
_ON_GPU_SHARE = 0.97
AGENT_APP_NAME = "autoyou_agents"


def warmup_enabled() -> bool:
    return str(os.environ.get(WARMUP_ENV, "1")).strip().lower() not in {"0", "false", "no", "off"}


def _request(url: str, *, payload: Optional[Dict[str, Any]] = None, timeout: float) -> int:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
        method="POST" if data is not None else "GET",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        response.read()
        return int(response.status)


def build_agent_tree(host: str, port: int, *, timeout: float = 300.0) -> Dict[str, Any]:
    """Make the ADK worker load the app, building every agent, without running one."""
    started = time.monotonic()
    try:
        status = _request(f"http://{host}:{port}/apps/{AGENT_APP_NAME}/app-info", timeout=timeout)
        return {"ok": 200 <= status < 300, "status": status, "seconds": round(time.monotonic() - started, 1)}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "seconds": round(time.monotonic() - started, 1)}


def _installed_substitute(api_base: str, model: str) -> str:
    """An installed model to load instead of ``model``, which Ollama does not have."""
    try:
        from shared.ollama_model_resolver import resolve_ollama_model

        choice = resolve_ollama_model(configured=model, api_base=api_base, max_age=0.0, publish=False).effective
    except Exception:
        return ""
    return choice if choice and choice != model else ""


def load_ollama_model(api_base: str, model: str, *, num_ctx: Optional[int] = None, timeout: float = 600.0) -> Dict[str, Any]:
    """Load a model into Ollama's memory: a generate call without a prompt only loads it.

    The caller passes the model the agent uses (``effective_ollama_model``).
    Should Ollama still not have it, an installed model is loaded instead.
    """
    report = _load_ollama_model(api_base, model, num_ctx=num_ctx, timeout=timeout)
    if report.get("status") == 404 or "404" in str(report.get("error") or ""):
        substitute = _installed_substitute(api_base, model)
        if substitute:
            report = {**_load_ollama_model(api_base, substitute, num_ctx=num_ctx, timeout=timeout), "name": substitute}
    return report


def _load_ollama_model(api_base: str, model: str, *, num_ctx: Optional[int] = None, timeout: float = 600.0) -> Dict[str, Any]:
    started = time.monotonic()
    limit = context_limit(model)
    if num_ctx and limit:
        num_ctx = min(num_ctx, limit)
    payload: Dict[str, Any] = {"model": model}
    if num_ctx:
        payload["options"] = {"num_ctx": int(num_ctx)}
    if ollama_cpu_only(model):
        payload.setdefault("options", {})["num_gpu"] = 0
    keep_alive = resolve_ollama_keep_alive()
    if keep_alive is not None:
        payload["keep_alive"] = keep_alive
    try:
        status = _request(f"{api_base.rstrip('/')}/api/generate", payload=payload, timeout=timeout)
        return {"ok": 200 <= status < 300, "status": status, "num_ctx": num_ctx,
                "seconds": round(time.monotonic() - started, 1)}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "num_ctx": num_ctx,
                "seconds": round(time.monotonic() - started, 1)}


def _get_json(url: str, *, timeout: float) -> Any:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read() or b"null")


def _same_model(a: str, b: str) -> bool:
    def norm(value: str) -> str:
        value = str(value or "").strip().lower()
        return value if ":" in value else f"{value}:latest"
    return norm(a) == norm(b)


def model_placement(api_base: str, model: str, *, timeout: float = 10.0) -> Optional[Dict[str, int]]:
    """Where Ollama put a loaded model: its size in memory and the part on the GPU."""
    try:
        data = _get_json(f"{api_base.rstrip('/')}/api/ps", timeout=timeout)
    except Exception:
        return None
    for entry in (data or {}).get("models") or []:
        if _same_model(str(entry.get("model") or entry.get("name") or ""), model):
            try:
                return {"size": int(entry.get("size") or 0), "size_vram": int(entry.get("size_vram") or 0)}
            except (TypeError, ValueError):
                return None
    return None


def limit_context_if_spilled(api_base: str, model: str, num_ctx: Optional[int]) -> Optional[Dict[str, Any]]:
    """Warm and record a smaller window for a partially offloaded model.

    A model entirely on the CPU has no GPU to fit, so nothing is recorded.
    """
    placement = model_placement(api_base, model)
    if not placement or placement["size"] <= 0:
        return None
    size, on_gpu = placement["size"], placement["size_vram"]
    report: Dict[str, Any] = {**placement, "on_gpu_share": round(on_gpu / size, 3), "num_ctx": num_ctx}
    if 0 < on_gpu < size * _ON_GPU_SHARE and num_ctx and int(num_ctx) > MIN_NUM_CTX:
        smaller = max(MIN_NUM_CTX, (int(num_ctx) // 2) // 1024 * 1024)
        result = _load_ollama_model(api_base, model, num_ctx=smaller)
        report["reload"] = result
        if result["ok"]:
            smaller = result["num_ctx"]
            record_context_limit(model, smaller, f"spilled_to_cpu ({on_gpu / size:.0%} on the GPU at num_ctx={num_ctx})")
            report["next_num_ctx"] = smaller
            logger.info("Ollama warmed %s with num_ctx=%s after a partial GPU load at num_ctx=%s", model, smaller, num_ctx)
    return report


async def warm_ai_runtime(
    *,
    host: str,
    port: int,
    ollama_api_base: Optional[str] = None,
    ollama_model: Optional[str] = None,
    num_ctx: Optional[int] = None,
    resolve_num_ctx: Optional[Callable[[], Optional[int]]] = None,
    log: Optional[Callable[..., None]] = None,
) -> Dict[str, Any]:
    """Warm the agent tree and model in the background with matching context sizes."""
    if not warmup_enabled():
        return {"skipped": True}
    tree = asyncio.to_thread(build_agent_tree, host, port)
    model_result = None
    if ollama_api_base and ollama_model:
        if resolve_num_ctx is not None:
            tree_result = await tree
            num_ctx = await asyncio.to_thread(resolve_num_ctx)
            model_result = await asyncio.to_thread(load_ollama_model, ollama_api_base, ollama_model, num_ctx=num_ctx)
        else:
            tree_result, model_result = await asyncio.gather(
                tree, asyncio.to_thread(load_ollama_model, ollama_api_base, ollama_model, num_ctx=num_ctx),
            )
    else:
        tree_result = await tree
    report: Dict[str, Any] = {"agent_tree": tree_result}
    if model_result is not None:
        loaded_model = str(model_result.get("name") or ollama_model)
        num_ctx = model_result.get("num_ctx", num_ctx)
        report["model"] = {**model_result, "name": loaded_model, "num_ctx": num_ctx}
        if model_result.get("ok") and context_sizing_mode() == "auto":
            placement = await asyncio.to_thread(limit_context_if_spilled, ollama_api_base, loaded_model, num_ctx)
            if placement is not None:
                reload_result = placement.pop("reload", None)
                if reload_result is not None:
                    report["model"].update(reload_result)
                    report["model"]["seconds"] = round(model_result.get("seconds", 0) + reload_result["seconds"], 1)
                report["model"]["placement"] = placement
    if log is not None:
        log("Warmed the AI runtime at start: %s", report)
    return report


# Running warm-ups, kept referenced until they finish.
_TASKS: "set[asyncio.Task[Dict[str, Any]]]" = set()


def schedule(**kwargs: Any) -> Optional["asyncio.Task[Dict[str, Any]]"]:
    """Start `warm_ai_runtime` in the background; the caller does not wait for it."""
    if not warmup_enabled():
        return None
    task = asyncio.get_running_loop().create_task(warm_ai_runtime(**kwargs))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return task
