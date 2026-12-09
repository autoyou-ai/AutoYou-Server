# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""A stand-in for Ollama's HTTP API on a free loopback port.

It answers ``/api/tags``, ``/api/pull`` (streamed progress), ``/api/generate``,
``/api/chat`` and ``/api/show`` from an in-memory model list, so tests exercise the real HTTP
code without a real Ollama and without downloading anything. ``start`` may be
called late to play an Ollama that is installed but not running yet.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Optional


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class FakeOllama:
    def __init__(self, models: Optional[List[Dict]] = None, *, pullable: Optional[Dict[str, int]] = None) -> None:
        self.port = free_port()
        self.models: List[Dict] = list(models or [])
        # Models a pull can fetch, with their size in bytes; others answer "not found".
        self.pullable: Dict[str, int] = dict(pullable or {})
        self.requests: List[tuple] = []
        self.pull_chunks = 4
        self.chat_reply = "Synthetic reply from the installed model."
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def api_base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def running(self) -> bool:
        return self._server is not None

    def names(self) -> List[str]:
        return [str(item.get("name") or item.get("model")) for item in self.models]

    def start(self) -> "FakeOllama":
        if self._server is not None:
            return self
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):  # keep test output quiet
                return

            def _json(self, status: int, payload: Dict) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _body(self) -> Dict:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    return json.loads(raw or b"{}")
                except ValueError:
                    return {}

            def do_GET(self):  # noqa: N802
                fake.requests.append(("GET", self.path, None))
                if self.path == "/api/tags":
                    self._json(200, {"models": fake.models})
                elif self.path == "/api/version":
                    self._json(200, {"version": "0.0.0-test"})
                else:
                    self._json(404, {"error": "not found"})

            def do_POST(self):  # noqa: N802
                body = self._body()
                fake.requests.append(("POST", self.path, body))
                name = str(body.get("model") or body.get("name") or "")
                if self.path == "/api/generate":
                    if name in fake.names():
                        self._json(200, {"model": name, "done": True, "response": ""})
                    else:
                        self._json(404, {"error": f"model '{name}' not found"})
                elif self.path == "/api/show":
                    if name in fake.names():
                        self._json(200, {"capabilities": ["completion"], "details": {"family": "synthetic"}})
                    else:
                        self._json(404, {"error": f"model '{name}' not found"})
                elif self.path == "/api/pull":
                    fake._stream_pull(self, name)
                elif self.path == "/api/chat":
                    if name not in fake.names():
                        self._json(404, {"error": f"model '{name}' not found"})
                    else:
                        fake._answer_chat(self, name, bool(body.get("stream", True)))
                else:
                    self._json(404, {"error": "not found"})

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, name="fake-ollama", daemon=True)
        self._thread.start()
        return self

    def _answer_chat(self, handler: BaseHTTPRequestHandler, name: str, stream: bool) -> None:
        message = {"role": "assistant", "content": self.chat_reply}
        final = {"model": name, "created_at": "2026-12-01T00:00:00Z", "done": True, "done_reason": "stop",
                 "prompt_eval_count": 8, "eval_count": 4}
        if not stream:
            payload = json.dumps({**final, "message": message}).encode("utf-8")
            handler.send_response(200)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(payload)))
            handler.end_headers()
            handler.wfile.write(payload)
            return
        handler.send_response(200)
        handler.send_header("Content-Type", "application/x-ndjson")
        handler.end_headers()
        for event in ({"model": name, "created_at": final["created_at"], "message": message, "done": False},
                      {**final, "message": {"role": "assistant", "content": ""}}):
            handler.wfile.write((json.dumps(event) + "\n").encode("utf-8"))
            handler.wfile.flush()

    def _stream_pull(self, handler: BaseHTTPRequestHandler, name: str) -> None:
        handler.send_response(200)
        handler.send_header("Content-Type", "application/x-ndjson")
        handler.end_headers()

        def emit(event: Dict) -> None:
            handler.wfile.write((json.dumps(event) + "\n").encode("utf-8"))
            handler.wfile.flush()

        emit({"status": "pulling manifest"})
        if name not in self.pullable:
            emit({"error": "pull model manifest: file does not exist"})
            return
        total = int(self.pullable[name])
        for step in range(1, self.pull_chunks + 1):
            emit({"status": "pulling synthetic-layer", "digest": "sha256:synthetic", "total": total,
                  "completed": total * step // self.pull_chunks})
        emit({"status": "verifying sha256 digest"})
        emit({"status": "writing manifest"})
        if name not in self.names():
            self.models.append({"name": name, "model": name, "modified_at": "2026-12-01T00:00:00Z",
                                "size": total, "details": {"family": "synthetic"}})
        emit({"status": "success"})

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
