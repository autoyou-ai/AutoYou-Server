# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""The server side of the device's MCP tools (the device is the MCP server).

Used on the control link (autoyou-esp32) and, for stock firmware, on the voice
connection. Legacy ``2024-11-05`` requests, which every firmware understands.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import asyncio
from typing import Any, Awaitable, Callable, Dict, List, Optional

MAX_TOOLS = 64
MAX_PAGES = 16
REQUEST_TIMEOUT = 10.0


class McpError(RuntimeError):
    pass


class McpClient:
    def __init__(self, send: Callable[[Dict[str, Any]], Awaitable[None]], *, first_id: int = 1) -> None:
        self._send = send
        self._next_id = first_id
        self._waiting: Dict[int, asyncio.Future] = {}
        self.tools: List[Dict[str, Any]] = []
        self._ready: Optional[asyncio.Task] = None

    async def request(self, method: str, params: Optional[Dict[str, Any]] = None, *, timeout: float = REQUEST_TIMEOUT) -> Any:
        request_id = self._next_id
        self._next_id += 1
        future = asyncio.get_running_loop().create_future()
        self._waiting[request_id] = future
        try:
            payload: Dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
            if params is not None:
                payload["params"] = params
            await self._send(payload)
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError as exc:
            raise McpError("The device did not answer in time.") from exc
        finally:
            self._waiting.pop(request_id, None)

    def handle(self, payload: Any) -> bool:
        """Deliver a response from the device; False when it is not one of ours."""
        if not isinstance(payload, dict):
            return False
        request_id = payload.get("id")
        if not isinstance(request_id, int):
            return False
        future = self._waiting.get(request_id)
        if future is None or future.done():
            return False
        error = payload.get("error")
        if error is not None:
            message = error.get("message") if isinstance(error, dict) else error
            future.set_exception(McpError(str(message or "The device refused the request.")))
        else:
            future.set_result(payload.get("result"))
        return True

    async def discover(self) -> List[Dict[str, Any]]:
        await self.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                          "clientInfo": {"name": "autoyou-server", "version": "1"}})
        tools: List[Dict[str, Any]] = []
        cursor = ""
        for _ in range(MAX_PAGES):
            params: Dict[str, Any] = {"withUserTools": True}
            if cursor:
                params["cursor"] = cursor
            result = await self.request("tools/list", params)
            if not isinstance(result, dict):
                break
            tools.extend(item for item in result.get("tools") or [] if isinstance(item, dict) and item.get("name"))
            cursor = str(result.get("nextCursor") or "")
            if not cursor or len(tools) >= MAX_TOOLS:
                break
        self.tools = tools[:MAX_TOOLS]
        return self.tools

    def start_discovery(self) -> None:
        if self._ready is None:
            self._ready = asyncio.ensure_future(self.discover())
            self._ready.add_done_callback(lambda task: task.cancelled() or task.exception())

    async def ready_tools(self) -> List[Dict[str, Any]]:
        self.start_discovery()
        try:
            return await asyncio.wait_for(asyncio.shield(self._ready), REQUEST_TIMEOUT * 2)
        except (asyncio.TimeoutError, McpError):
            self._ready = None
            raise McpError("The device's tools are not available yet.")

    async def call(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> str:
        """Run one tool; its text result."""
        result = await self.request("tools/call", {"name": name, "arguments": arguments or {}})
        if not isinstance(result, dict):
            return ""
        text = "".join(
            str(item.get("text") or "") for item in result.get("content") or [] if isinstance(item, dict)
        )
        if result.get("isError"):
            raise McpError(text or "The tool failed.")
        return text

    def close(self) -> None:
        if self._ready is not None:
            self._ready.cancel()
        for future in self._waiting.values():
            if not future.done():
                future.set_exception(McpError("The device disconnected."))
        self._waiting.clear()
