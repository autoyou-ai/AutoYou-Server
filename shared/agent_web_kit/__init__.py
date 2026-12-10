# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License. See LICENSE.

"""AutoYou Web Kit: the shared design system and runtime for agent websites.

Every agent website reaches the browser through the page service's
``/agent/<name>/`` proxy, which adds two tags to each HTML page: the kit
stylesheet and its script. Both are served from ``/agent/<name>/__autoyou/``
(same origin, so a website's ``'self'`` Content-Security-Policy admits them)
under a content-hashed name with a one-year immutable cache, so a phone on a
slow link downloads them once.

A page keeps its own design: the stylesheet's page rules sit in a cascade
layer, so any style the website sets wins. A page opts out entirely with
``<meta name="autoyou-kit" content="off">``.
"""

from __future__ import annotations

import gzip
import hashlib
import re
from functools import lru_cache
from pathlib import Path
from typing import Optional, Tuple

ASSET_PREFIX = "__autoyou/"
_HERE = Path(__file__).resolve().parent
_SOURCES = {"css": ("kit.css", "text/css; charset=utf-8"), "js": ("kit.js", "text/javascript; charset=utf-8")}
_OPT_OUT = re.compile(rb'<meta\b[^>]*\bname\s*=\s*["\']autoyou-kit["\'][^>]*\bcontent\s*=\s*["\']off["\']', re.IGNORECASE)
_SANDBOX = re.compile(r"(^|;)\s*sandbox\b", re.IGNORECASE)


@lru_cache(maxsize=None)
def _source(kind: str) -> bytes:
    name, _ = _SOURCES[kind]
    return (_HERE / name).read_bytes()


@lru_cache(maxsize=None)
def version() -> str:
    """A short content hash of both files: a new kit gets a new URL."""
    digest = hashlib.sha256(_source("css") + b"\0" + _source("js")).hexdigest()
    return digest[:12]


def asset_name(kind: str) -> str:
    return f"kit-{version()}.{kind}"


def asset_path(prefix: str, kind: str) -> str:
    return f"{prefix}/{ASSET_PREFIX}{asset_name(kind)}"


def is_asset_request(proxy_path: str) -> bool:
    return str(proxy_path or "").startswith(ASSET_PREFIX)


@lru_cache(maxsize=None)
def _gzipped(kind: str) -> bytes:
    return gzip.compress(_source(kind), compresslevel=9, mtime=0)


def asset(proxy_path: str, accept_encoding: str = "") -> Optional[Tuple[bytes, dict]]:
    """The kit file a ``__autoyou/`` path names, with its headers; None for any other name.

    Only the exact current names are served (``kit-<hash>.css`` / ``.js``) plus
    the unversioned ``kit.css`` / ``kit.js`` for tools; nothing else under the
    prefix resolves, so the path cannot reach the filesystem.
    """
    name = str(proxy_path or "")[len(ASSET_PREFIX):]
    kind = None
    immutable = False
    for candidate in _SOURCES:
        if name == asset_name(candidate):
            kind, immutable = candidate, True
        elif name == f"kit.{candidate}":
            kind = candidate
    if kind is None:
        return None
    etag = f'"ayk-{version()}-{kind}"'
    headers = {
        "Content-Type": _SOURCES[kind][1],
        "Cache-Control": "public, max-age=31536000, immutable" if immutable else "no-cache",
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
        "Vary": "Accept-Encoding",
    }
    if "gzip" in str(accept_encoding or "").lower():
        headers["Content-Encoding"] = "gzip"
        return _gzipped(kind), headers
    return _source(kind), headers


def etag(kind_path: str) -> str:
    kind = "css" if kind_path.endswith(".css") else "js"
    return f'"ayk-{version()}-{kind}"'


def wants_kit(html_bytes: bytes, content_security_policy: str = "") -> bool:
    """False for pages that opted out, and for sandboxed documents (user files shown as pages)."""
    if content_security_policy and _SANDBOX.search(content_security_policy):
        return False
    return not _OPT_OUT.search(html_bytes[:16384])


def injection(prefix: str) -> str:
    """The tags added to each agent page's <head>, after the proxy shim."""
    css = asset_path(prefix, "css")
    js = asset_path(prefix, "js")
    return (
        f'<link rel="stylesheet" href="{css}" data-autoyou-kit>'
        f'<script src="{js}" data-css="{css}" defer data-autoyou-kit></script>'
    )
