# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.

"""Ephemeral, bounded snapshots for one chat request. No history or tool data."""

from __future__ import annotations

from typing import Any

MAX_PREVIEW = 32_768


class ChatPreview:
    def __init__(self) -> None:
        self.text = ""
        self.progress = ""
        self.revision = 0

    def update(self, event: dict[str, Any]) -> bool:
        """Consume sanitized events. ADK finals and gateway replies replace deltas."""
        if event.get("_autoyou_stream_reset"):
            text, progress = "", "Continuing..."
        elif event.get("_autoyou_progress"):
            text = self.text
            progress = str(event.get("progress_text") or "Still working...")[:160]
        else:
            content = event.get("content") or event.get("message")
            if isinstance(content, dict) and content.get("role") != "user":
                parts = content.get("parts") or []
                value = "".join(p["text"] for p in parts if isinstance(p, dict)
                                and isinstance(p.get("text"), str) and not p.get("thought"))
            elif event.get("type") == "content" and isinstance(content, str):
                value = content
            else:
                return False
            if not value:
                return False
            text = ((self.text if event.get("partial") else "") + value)[:MAX_PREVIEW]
            progress = ""
        if (text, progress) == (self.text, self.progress):
            return False
        self.text, self.progress = text, progress
        self.revision += 1
        return True
