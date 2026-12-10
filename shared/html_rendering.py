# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License. See LICENSE.
"""Preserve application data when rendering HTML for agent browser proxies."""
from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from typing import Any


def serialize_inline_json(payload: Any) -> str:
    """JSON for a script element, including HTML's script/comment parser states."""
    return json.dumps(payload).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


_PAGE_SERVICE_PATHS = (
    "/websites", "/agent-websites", "/agent-frontends", "/api/websites",
    "/api/agent-websites", "/api/agent-frontends", "/api/agent-directory",
)
_TAG_NAME = re.compile(r"<[\w:.-]+")
_ATTRIBUTE = re.compile(r'''([^\s/>=]+)(?:\s*=\s*(?P<value>"[^"]*"|'[^']*'|[^\s>]+))?''')


def rewrite_agent_html_attributes(content: bytes, prefix: str) -> bytes:
    """Prefix actual HTML URL attributes without changing script data or text.

    Offsets come from the parser, but edits apply to the original bytes. This
    keeps entities, whitespace, comments, script/style bodies and encoding intact.
    """
    source = content.decode("latin-1")
    line_starts = [0, *(match.end() for match in re.finditer("\n", source))]
    edits: list[tuple[int, int, str]] = []

    class Attributes(HTMLParser):
        def handle_starttag(self, tag, attrs):
            raw = self.get_starttag_text()
            name = _TAG_NAME.match(raw)
            if name is None:
                return
            line, column = self.getpos()
            offset = line_starts[line - 1] + column
            for attribute in _ATTRIBUTE.finditer(raw, name.end()):
                if attribute.group(1).lower() not in {"src", "href", "action"}:
                    continue
                value = attribute.group("value")
                if value is None:
                    continue
                quoted = value.startswith(('"', "'"))
                path = value[1:-1] if quoted else value
                if not path.startswith("/") or path.startswith(("//", "/agent/")):
                    continue
                if any(path == root or path.startswith(tuple(root + end for end in ("/", "?", "#")))
                       for root in _PAGE_SERVICE_PATHS):
                    continue
                start, end = attribute.span("value")
                edits.append((offset + start + int(quoted), offset + end - int(quoted), prefix + path))

        handle_startendtag = handle_starttag

    parser = Attributes(convert_charrefs=False)
    parser.feed(source)
    parser.close()
    parts = []
    cursor = 0
    for start, end, replacement in edits:
        parts.extend((source[cursor:start], replacement))
        cursor = end
    parts.append(source[cursor:])
    return "".join(parts).encode("latin-1")
