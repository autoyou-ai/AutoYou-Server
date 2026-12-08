# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License. See LICENSE.

"""A small local stand-in for the Telegram Bot API, for Telegram Link tests.

It implements only what AutoYou's computer bot (python-telegram-bot) and the
apps' device bots call, and it delivers private messages between bots the
way Bot API 10.0 describes: ``sendMessage(chat_id="@username")`` reaches the
other bot only when both turned on Bot-to-Bot Communication Mode with
``setMySettings(can_communicate_with_bots=True)``.

Run it on its own for an emulator or app check::

    python tests/support/telegram_bot_api_standin.py --port 18081 \\
        --bot 5550000001:<token>=ay_e2e_computer_bot --bot 5550000002:<token>=ay_e2e_phone_bot

Tokens must be synthetic. Point the server at it with
``AUTOYOU_TELEGRAM_BOT_API_URL=http://127.0.0.1:18081`` and an app with its
"Bot API server" setting (``adb reverse tcp:18081 tcp:18081`` on Android).
"""

from __future__ import annotations

import argparse
import itertools
import json
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Deque, Dict, List, Optional, Tuple
from urllib.parse import parse_qs

RAW_STRING_PARAMS = {"text", "chat_id", "username", "description"}


class BotApiStandIn:
    def __init__(self, bots: Dict[str, str]) -> None:
        """``bots`` maps token -> username."""
        self._lock = threading.Condition()
        self._bots: Dict[str, Dict[str, Any]] = {}
        for token, username in bots.items():
            bot_id = int(token.split(":", 1)[0])
            self._bots[token] = {"id": bot_id, "username": username, "settings": {}, "queue": deque()}
        self._update_ids = itertools.count(1)
        self._message_ids = itertools.count(1)
        self.log: List[Tuple[str, str, Dict[str, Any]]] = []
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    # ── lifecycle ──
    def start(self, port: int = 0, host: str = "127.0.0.1") -> str:
        standin = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):  # keep test output quiet
                return

            def do_POST(self):  # noqa: N802 - http.server API
                self._dispatch()

            def do_GET(self):  # noqa: N802
                self._dispatch()

            def _dispatch(self):
                path = self.path.split("?", 1)[0]
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                params = standin._parse_params(self.headers.get("Content-Type", ""), body, self.path)
                status, payload = standin.handle(path, params)
                data = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._server = ThreadingHTTPServer((host, port), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, name="bot-api-standin", daemon=True)
        self._thread.start()
        return f"http://{host}:{self._server.server_address[1]}"

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        with self._lock:
            self._lock.notify_all()

    # ── request handling ──
    @staticmethod
    def _parse_params(content_type: str, body: bytes, raw_path: str) -> Dict[str, Any]:
        params: Dict[str, Any] = {}
        if "?" in raw_path:
            for key, values in parse_qs(raw_path.split("?", 1)[1]).items():
                params[key] = values[-1]
        if body and "application/json" in content_type:
            params.update(json.loads(body.decode("utf-8")))
        elif body and "multipart/form-data" in content_type:
            boundary = content_type.split("boundary=", 1)[1].strip().strip('"').encode()
            for part in body.split(b"--" + boundary):
                head, _, value = part.partition(b"\r\n\r\n")
                if b'name="' not in head:
                    continue
                name = head.split(b'name="', 1)[1].split(b'"', 1)[0].decode()
                params[name] = value.rstrip(b"\r\n").decode("utf-8", "replace")
        elif body:
            for key, values in parse_qs(body.decode("utf-8"), keep_blank_values=True).items():
                params[key] = values[-1]
        decoded: Dict[str, Any] = {}
        for key, value in params.items():
            if isinstance(value, str) and key not in RAW_STRING_PARAMS:
                try:
                    value = json.loads(value)
                except ValueError:
                    pass
            decoded[key] = value
        return decoded

    def _bot_for_token(self, token: str) -> Optional[Dict[str, Any]]:
        return self._bots.get(token)

    def _bot_by_target(self, target: Any) -> Optional[Dict[str, Any]]:
        text = str(target).strip()
        for bot in self._bots.values():
            if text.startswith("@") and bot["username"].lower() == text[1:].lower():
                return bot
            if text.lstrip("-").isdigit() and int(text) == bot["id"]:
                return bot
        return None

    @staticmethod
    def _user(bot: Dict[str, Any]) -> Dict[str, Any]:
        return {"id": bot["id"], "is_bot": True, "first_name": bot["username"], "username": bot["username"]}

    def handle(self, path: str, params: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        parts = path.strip("/").split("/")
        if len(parts) != 2 or not parts[0].startswith("bot"):
            return 404, {"ok": False, "error_code": 404, "description": "Not Found"}
        bot = self._bot_for_token(parts[0][3:])
        method = parts[1]
        if bot is None:
            return 401, {"ok": False, "error_code": 401, "description": "Unauthorized"}
        self.log.append((bot["username"], method, {k: v for k, v in params.items() if k != "text"}))
        handler = getattr(self, f"_m_{method}", None)
        if handler is None:
            # Unknown methods answer True, as setters do; nothing here depends on them.
            return 200, {"ok": True, "result": True}
        return handler(bot, params)

    def _m_getMe(self, bot, _params):
        return 200, {"ok": True, "result": {**self._user(bot), "can_join_groups": False,
                                            "can_read_all_group_messages": False, "supports_inline_queries": False}}

    def _m_getWebhookInfo(self, _bot, _params):
        return 200, {"ok": True, "result": {"url": "", "has_custom_certificate": False, "pending_update_count": 0}}

    def _m_deleteWebhook(self, bot, params):
        if params.get("drop_pending_updates") in (True, "true"):
            with self._lock:
                bot["queue"].clear()
        return 200, {"ok": True, "result": True}

    def _m_setMySettings(self, bot, params):
        bot["settings"].update({k: v for k, v in params.items()})
        return 200, {"ok": True, "result": True}

    def bot_to_bot_enabled(self, username: str) -> bool:
        for bot in self._bots.values():
            if bot["username"].lower() == username.lower():
                return bot["settings"].get("can_communicate_with_bots") in (True, "true")
        return False

    def _m_sendMessage(self, bot, params):
        target = self._bot_by_target(params.get("chat_id"))
        text = str(params.get("text") or "")
        if target is None:
            return 400, {"ok": False, "error_code": 400, "description": "Bad Request: chat not found"}
        if not (self.bot_to_bot_enabled(bot["username"]) and self.bot_to_bot_enabled(target["username"])):
            return 403, {"ok": False, "error_code": 403, "description": "Forbidden: bot-to-bot communication is disabled"}
        if not 1 <= len(text) <= 4096:
            return 400, {"ok": False, "error_code": 400, "description": "Bad Request: message is too long"}
        now = int(time.time())
        message_id = next(self._message_ids)
        with self._lock:
            target["queue"].append({
                "update_id": next(self._update_ids),
                "message": {
                    "message_id": message_id,
                    "date": now,
                    "chat": {"id": bot["id"], "type": "private", "first_name": bot["username"], "username": bot["username"]},
                    "from": self._user(bot),
                    "text": text,
                },
            })
            self._lock.notify_all()
        return 200, {"ok": True, "result": {
            "message_id": message_id,
            "date": now,
            "chat": {"id": target["id"], "type": "private", "first_name": target["username"], "username": target["username"]},
            "from": self._user(bot),
            "text": text,
        }}

    def _m_getUpdates(self, bot, params):
        offset = params.get("offset")
        timeout = float(params.get("timeout") or 0)
        limit = int(params.get("limit") or 100)
        deadline = time.monotonic() + min(timeout, 50.0)
        with self._lock:
            queue: Deque[Dict[str, Any]] = bot["queue"]
            if isinstance(offset, int) and offset < 0:
                while len(queue) > -offset:
                    queue.popleft()
            elif offset not in (None, ""):
                while queue and queue[0]["update_id"] < int(offset):
                    queue.popleft()
            while not queue and time.monotonic() < deadline and self._server is not None:
                self._lock.wait(timeout=max(0.0, deadline - time.monotonic()))
            return 200, {"ok": True, "result": list(itertools.islice(queue, 0, limit))}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--port", type=int, default=18081)
    parser.add_argument("--bot", action="append", required=True, help="TOKEN=username (synthetic tokens only)")
    args = parser.parse_args()
    bots = dict(item.rsplit("=", 1) for item in args.bot)
    standin = BotApiStandIn(bots)
    print(f"Telegram Bot API stand-in on {standin.start(args.port)} for {', '.join('@' + name for name in bots.values())}", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        standin.stop()


if __name__ == "__main__":
    main()
