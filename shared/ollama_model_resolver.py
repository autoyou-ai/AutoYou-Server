# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Which Ollama model AutoYou uses right now: one answer for every caller.

The configured model (``ollama.model`` in the config, ``OLLAMA_MODEL`` in the
environment) is a preference. When it is installed, it is used. When it is not
but other chat models are, an installed one is used instead, without asking:
the warm-up, the agent worker, the native gateway, chat and status all ask this
module, so they always name the same model.

The server probes Ollama (``resolve_ollama_model``) and publishes the answer to
the environment, which the agent worker inherits. Callers that must not block
read the published answer with ``effective_ollama_model`` (no I/O).

The fallback prefers, in order: another tag of the configured model, a model on
this computer over an Ollama Cloud reference, the most recently installed, and
then the name. Embedding-only models are never chosen: they cannot chat.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import json
import logging
import os
import re
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from shared.local_model_policy import starter_model
from shared.ollama_capabilities import normalize_ollama_model_name, resolve_installed_ollama_model

logger = logging.getLogger(__name__)

CONFIGURED_MODEL_ENV = "OLLAMA_MODEL"
API_BASE_ENV = "OLLAMA_API_BASE"
EFFECTIVE_MODEL_ENV = "AUTOYOU_EFFECTIVE_OLLAMA_MODEL"
# The configured model the published answer was derived from. A config change
# makes the published answer stale until the next probe.
EFFECTIVE_FOR_ENV = "AUTOYOU_EFFECTIVE_OLLAMA_MODEL_FOR"
DEFAULT_OLLAMA_MODEL = starter_model("")
DEFAULT_API_BASE = "http://localhost:11434"

STATE_READY = "ready"
STATE_NO_MODELS = "no_models"
STATE_UNREACHABLE = "unreachable"

_EMBEDDING_FAMILIES = {"bert", "nomic-bert", "xlm-roberta", "roberta", "jina-bert", "jina-bert-v2"}
_CLOUD_TAG_RE = re.compile(r"(?:^|-)cloud$", re.IGNORECASE)


@dataclass(frozen=True)
class InstalledModel:
    """The fields of one ``/api/tags`` entry the choice depends on."""

    name: str
    modified_at: str = ""
    family: str = ""
    families: Tuple[str, ...] = ()
    capabilities: Tuple[str, ...] = ()
    remote: bool = False

    @property
    def is_cloud(self) -> bool:
        tag = self.name.rsplit(":", 1)[-1] if ":" in self.name else ""
        return self.remote or bool(tag and _CLOUD_TAG_RE.search(tag))

    @property
    def can_chat(self) -> bool:
        caps = {item.lower() for item in self.capabilities}
        if caps:
            # Ollama reports "completion" for every model that can generate text.
            return "completion" in caps or not ("embedding" in caps or "embed" in caps)
        if "embed" in self.name.casefold():
            return False
        families = {item.lower() for item in (self.family, *self.families) if item}
        return not (families and families <= _EMBEDDING_FAMILIES)


def _field(item: Any, key: str) -> Any:
    if isinstance(item, Mapping):
        return item.get(key)
    return getattr(item, key, None)


def installed_model_from(item: Any) -> Optional[InstalledModel]:
    """Read one model entry: a name, an ``/api/tags`` dict, a model-library dict or an SDK object."""
    if isinstance(item, InstalledModel):
        return item
    if isinstance(item, str):
        name = normalize_ollama_model_name(item)
        return InstalledModel(name=name) if name else None
    name = normalize_ollama_model_name(_field(item, "name") or _field(item, "model") or "")
    if not name:
        return None
    details = _field(item, "details") or {}
    family = str(_field(item, "family") or _field(details, "family") or "").strip()
    raw_families = _field(item, "families") or _field(details, "families") or ()
    if isinstance(raw_families, str):
        raw_families = (raw_families,)
    raw_caps = _field(item, "capabilities") or ()
    if isinstance(raw_caps, str):
        raw_caps = (raw_caps,)
    remote = bool(_field(item, "remote_host") or _field(item, "remote_model") or _field(item, "is_cloud"))
    return InstalledModel(
        name=name,
        modified_at=str(_field(item, "modified_at") or ""),
        family=family,
        families=tuple(str(value) for value in raw_families if str(value).strip()),
        capabilities=tuple(str(value) for value in raw_caps if str(value).strip()),
        remote=remote,
    )


def installed_models_from(items: Iterable[Any]) -> List[InstalledModel]:
    seen = set()
    models: List[InstalledModel] = []
    for item in items or ():
        model = installed_model_from(item)
        if model is None or model.name.casefold() in seen:
            continue
        seen.add(model.name.casefold())
        models.append(model)
    return models


def chat_models(items: Iterable[Any]) -> List[InstalledModel]:
    """Installed models that can answer a chat, in no particular order."""
    return [model for model in installed_models_from(items) if model.can_chat]


def _base_name(name: str) -> str:
    return normalize_ollama_model_name(name).partition(":")[0].casefold()


def choose_ollama_model(configured: Any, installed: Iterable[Any]) -> str:
    """The configured model when installed, otherwise the best installed chat model.

    Returns ``""`` only when no chat model is installed.
    """
    candidates = chat_models(installed)
    if not candidates:
        return ""
    requested = normalize_ollama_model_name(configured)
    if requested:
        try:
            return resolve_installed_ollama_model(requested, [model.name for model in candidates])
        except ValueError:
            pass
    requested_base = _base_name(requested) if requested else ""
    ordered = sorted(candidates, key=lambda model: model.name.casefold())
    ordered.sort(key=lambda model: model.modified_at, reverse=True)
    ordered.sort(key=lambda model: (
        0 if requested_base and _base_name(model.name) == requested_base else 1,
        1 if model.is_cloud else 0,
    ))
    return ordered[0].name


def same_model(a: Any, b: Any) -> bool:
    """True when two references name the same installed tag (``x`` is ``x:latest``)."""
    def key(value: Any) -> str:
        name = normalize_ollama_model_name(value).casefold()
        return name if ":" in name else f"{name}:latest" if name else ""
    return bool(key(a)) and key(a) == key(b)


@dataclass(frozen=True)
class OllamaModelResolution:
    configured: str
    effective: str
    installed: Tuple[str, ...]
    reachable: bool
    api_base: str
    checked_at: float = field(default_factory=time.time, compare=False)

    @property
    def state(self) -> str:
        if not self.reachable:
            return STATE_UNREACHABLE
        return STATE_READY if self.effective else STATE_NO_MODELS

    @property
    def substituted(self) -> bool:
        """The configured model is not installed and another one is used."""
        if not self.effective or not self.configured:
            return False
        if same_model(self.configured, self.effective):
            return False
        try:
            return not same_model(resolve_installed_ollama_model(self.configured, [self.effective]), self.effective)
        except ValueError:
            return True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "state": self.state,
            "configured": self.configured,
            "effective": self.effective,
            "substituted": self.substituted,
            "installed": list(self.installed),
            "reachable": self.reachable,
            "api_base": self.api_base,
        }


def configured_ollama_model(default: str = DEFAULT_OLLAMA_MODEL) -> str:
    tag = normalize_ollama_model_name(os.environ.get(CONFIGURED_MODEL_ENV) or default)
    return DEFAULT_OLLAMA_MODEL if tag.casefold() == "auto" else tag


def ollama_api_base() -> str:
    return str(os.environ.get(API_BASE_ENV) or DEFAULT_API_BASE).strip().rstrip("/") or DEFAULT_API_BASE


def effective_ollama_model(configured: Any = None, *, default: str = DEFAULT_OLLAMA_MODEL) -> str:
    """The model to call, from the last published answer; never does I/O.

    Before the first probe, or after the configured model changed, this is the
    configured model.
    """
    wanted = normalize_ollama_model_name(configured) if configured else configured_ollama_model(default)
    if wanted.casefold() == "auto":
        wanted = DEFAULT_OLLAMA_MODEL
    published = normalize_ollama_model_name(os.environ.get(EFFECTIVE_MODEL_ENV) or "")
    published_for = normalize_ollama_model_name(os.environ.get(EFFECTIVE_FOR_ENV) or "")
    if published and published_for.casefold() == wanted.casefold():
        return published
    return wanted


def fetch_installed_ollama_models(api_base: str, *, timeout: float = 1.5) -> Optional[List[Dict[str, Any]]]:
    """``/api/tags`` entries, or ``None`` when Ollama does not answer."""
    base = str(api_base or DEFAULT_API_BASE).strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        return None
    request = urllib.request.Request(f"{base}/api/tags", headers={"User-Agent": "AutoYou-Ollama-Healthcheck"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # nosec B310 - local Ollama API
            payload = json.loads(response.read().decode("utf-8", errors="replace") or "{}")
    except Exception:
        return None
    items = payload.get("models") if isinstance(payload, dict) else None
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


_LOCK = threading.Lock()
_CACHE: Dict[str, Tuple[float, Optional[List[Dict[str, Any]]]]] = {}
_LOGGED: Dict[str, Tuple[str, str]] = {}
# Tests replace this with a fake Ollama.
_fetch: Callable[..., Optional[List[Dict[str, Any]]]] = fetch_installed_ollama_models


def forget_installed_models(api_base: Optional[str] = None) -> None:
    """Drop the cached model list, after a pull or delete."""
    with _LOCK:
        if api_base:
            _CACHE.pop(str(api_base).strip().rstrip("/"), None)
        else:
            _CACHE.clear()


def cached_installed_models(api_base: Optional[str] = None) -> Optional[List[Dict[str, Any]]]:
    with _LOCK:
        entry = _CACHE.get(str(api_base or ollama_api_base()).strip().rstrip("/"))
    return None if entry is None else entry[1]


def resolve_ollama_model(
    *,
    configured: Any = None,
    api_base: Optional[str] = None,
    installed: Optional[Sequence[Any]] = None,
    reachable: Optional[bool] = None,
    max_age: float = 5.0,
    publish: bool = True,
    timeout: float = 1.5,
) -> OllamaModelResolution:
    """Probe Ollama (or use ``installed``) and decide the model to use.

    ``installed`` skips the probe; ``reachable`` defaults to True with it.
    ``publish`` writes the answer to the environment for other callers and
    child processes, and logs a substitution once.
    """
    wanted = normalize_ollama_model_name(configured) if configured else configured_ollama_model()
    if wanted.casefold() == "auto":
        wanted = DEFAULT_OLLAMA_MODEL
    base = str(api_base or ollama_api_base()).strip().rstrip("/")
    if installed is None:
        now = time.monotonic()
        with _LOCK:
            entry = _CACHE.get(base)
        if entry is not None and now - entry[0] <= max_age:
            items = entry[1]
        else:
            items = _fetch(base, timeout=timeout)
            with _LOCK:
                _CACHE[base] = (now, items)
        is_reachable = items is not None
        entries = list(items or [])
    else:
        entries = list(installed)
        is_reachable = True if reachable is None else bool(reachable)
        with _LOCK:
            _CACHE[base] = (time.monotonic(), entries if is_reachable else None)
    usable = chat_models(entries) if is_reachable else []
    resolution = OllamaModelResolution(
        configured=wanted,
        effective=choose_ollama_model(wanted, usable) if usable else "",
        installed=tuple(model.name for model in usable),
        reachable=is_reachable,
        api_base=base,
    )
    if publish:
        publish_resolution(resolution)
    return resolution


def publish_resolution(resolution: OllamaModelResolution) -> None:
    """Make ``effective_ollama_model`` return this answer, here and in child processes.

    An unreachable Ollama keeps the last answer: it is usually restarting.
    """
    inherited = (
        normalize_ollama_model_name(os.environ.get(EFFECTIVE_FOR_ENV) or ""),
        normalize_ollama_model_name(os.environ.get(EFFECTIVE_MODEL_ENV) or ""),
    )
    if resolution.effective:
        os.environ[EFFECTIVE_MODEL_ENV] = resolution.effective
        os.environ[EFFECTIVE_FOR_ENV] = resolution.configured
    elif resolution.reachable:
        os.environ.pop(EFFECTIVE_MODEL_ENV, None)
        os.environ.pop(EFFECTIVE_FOR_ENV, None)
    _log_once(resolution, inherited)


def _log_once(resolution: OllamaModelResolution, inherited: Tuple[str, str]) -> None:
    if resolution.state == STATE_UNREACHABLE:
        return
    key = resolution.api_base
    current = (resolution.configured, resolution.effective)
    with _LOCK:
        if _LOGGED.get(key) == current:
            return
        _LOGGED[key] = current
    # A worker started by the server inherits the answer it already logged.
    if current == inherited and resolution.effective:
        return
    if resolution.substituted:
        logger.info(
            "Using installed Ollama model %s (the configured %s is not installed)",
            resolution.effective,
            resolution.configured,
        )
    elif resolution.effective:
        logger.info("Using Ollama model %s", resolution.effective)
    else:
        logger.info("Ollama at %s has no chat models yet; local AI setup can download one", resolution.api_base)


def republish_from_cache(configured: Any = None, api_base: Optional[str] = None) -> Optional[OllamaModelResolution]:
    """Re-decide from the cached model list after a config change, without I/O."""
    base = str(api_base or ollama_api_base()).strip().rstrip("/")
    with _LOCK:
        entry = _CACHE.get(base)
    if entry is None or entry[1] is None:
        return None
    return resolve_ollama_model(configured=configured, api_base=base, installed=entry[1])


def reset_for_tests() -> None:
    global _fetch
    with _LOCK:
        _CACHE.clear()
        _LOGGED.clear()
    _fetch = fetch_installed_ollama_models
    os.environ.pop(EFFECTIVE_MODEL_ENV, None)
    os.environ.pop(EFFECTIVE_FOR_ENV, None)


__all__ = [
    "CONFIGURED_MODEL_ENV",
    "DEFAULT_OLLAMA_MODEL",
    "EFFECTIVE_FOR_ENV",
    "EFFECTIVE_MODEL_ENV",
    "InstalledModel",
    "OllamaModelResolution",
    "STATE_NO_MODELS",
    "STATE_READY",
    "STATE_UNREACHABLE",
    "cached_installed_models",
    "chat_models",
    "choose_ollama_model",
    "configured_ollama_model",
    "effective_ollama_model",
    "fetch_installed_ollama_models",
    "forget_installed_models",
    "installed_models_from",
    "ollama_api_base",
    "publish_resolution",
    "republish_from_cache",
    "resolve_ollama_model",
    "same_model",
]
