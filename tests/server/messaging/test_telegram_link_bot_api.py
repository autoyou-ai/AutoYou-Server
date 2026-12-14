# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License. See LICENSE.

"""Telegram Link through the real python-telegram-bot polling loop and a local Bot API stand-in."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from tests.support.paths import ensure_repo_on_path

ensure_repo_on_path()

import server
from pairing_router import PairingRouter
from shared.pairing_cpace import build_cpace_hello, complete_cpace_handshake, decrypt_cpace_message, encrypt_cpace_message
from shared import telegram_link
from shared.telegram_link import FrameAssembler, encode_frames, parse_frame
from tests.support.telegram_bot_api_standin import BotApiStandIn

# Synthetic tokens and usernames only.
COMPUTER_TOKEN = "5550000001:AAEsyntheticComputerTokenForTestsOnly000"
DEVICE_TOKEN = "5550000002:AAEsyntheticDeviceTokenForTestsOnly00000"
COMPUTER_BOT = "ay_test_computer_bot"
DEVICE_BOT = "ay_test_phone_bot"


class Device:
    """This app's bot, speaking to the stand-in over HTTP like a real client."""

    def __init__(self, base_url: str) -> None:
        self.base = f"{base_url}/bot{DEVICE_TOKEN}"
        self.offset = None

    async def call(self, client: httpx.AsyncClient, method: str, **params):
        response = await client.post(f"{self.base}/{method}", json=params, timeout=30)
        body = response.json()
        assert body["ok"], body
        return body["result"]

    async def exchange(self, client: httpx.AsyncClient, request_id: str, command: str, timeout: float = 20.0) -> str:
        for frame in encode_frames(request_id, command, chunk_chars=900):
            await self.call(client, "sendMessage", chat_id=f"@{COMPUTER_BOT}", text=frame)
        assembler = FrameAssembler()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            params = {"timeout": 2}
            if self.offset is not None:
                params["offset"] = self.offset
            for update in await self.call(client, "getUpdates", **params):
                self.offset = update["update_id"] + 1
                message = update["message"]
                assert message["from"]["username"] == COMPUTER_BOT
                frame = parse_frame(message["text"])
                if frame and frame.request_id == request_id:
                    reply = assembler.add("computer", frame)
                    if reply is not None:
                        return reply
        raise AssertionError("no reply from the computer bot")


def _router() -> PairingRouter:
    async def noop_async(*_args, **_kwargs):
        return True

    async def answer(_sender, payload):
        return {"type": "answer", "sdp": "v=0\r\na=answered-for:" + str(len(payload["offer"]["sdp"])) + "\r\n"}

    router = PairingRouter()
    router.configure(
        generate_hash=lambda password: f"hash::{password}",
        aead_encrypt=lambda payload, password: payload,
        aead_decrypt=lambda payload, password: payload,
        get_current_password=lambda: "synthetic-pairing-password",
        get_security_mode=lambda: "secure",
        get_totp_secret_for_sender=lambda *_: None,
        get_all_totp_secrets=lambda: {},
        get_tunnelmole_status=lambda: {"status": "stopped"},
        extend_tunnelmole_timer=noop_async,
        start_tunnelmole_service_with_timer=noop_async,
        generate_otp_hash_and_cache=lambda *_: "otp-hash",
        handle_autopair_offer=answer,
        get_pairing_tier=lambda: "A",
    )
    return router


@pytest.mark.asyncio
async def test_device_bot_pairs_through_the_running_computer_bot(monkeypatch):
    standin = BotApiStandIn({COMPUTER_TOKEN: COMPUTER_BOT, DEVICE_TOKEN: DEVICE_BOT})
    base_url = standin.start()
    original = (server.STATE.config, server.STATE.telegram_app, server.STATE.last_telegram_token)
    people_messages = []

    async def record_person(update, _context):
        people_messages.append(update.message.text)

    try:
        monkeypatch.setenv("AUTOYOU_TELEGRAM_BOT_API_URL", base_url)
        monkeypatch.delenv("AUTOYOU_DISABLE_TELEGRAM_ON_STARTUP", raising=False)
        monkeypatch.setattr(server, "pairing_router", _router())
        monkeypatch.setattr(server, "_TELEGRAM_LINK_SERVICE", None)
        monkeypatch.setattr(server, "log_any_text", record_person)
        monkeypatch.setattr(server, "_config_write_block_reason", lambda: "test config is not persisted")
        monkeypatch.setattr(server, "TELEGRAM_READ_TIMEOUT_SECONDS", 5)
        server.STATE.config = {"telegram": {"bot_token": COMPUTER_TOKEN, "acl_sender_ids": ["5550009999"]}}
        server.STATE.telegram_app = None
        server.STATE.last_telegram_token = None

        await server.start_or_restart_telegram()
        assert server.STATE.telegram_app is not None
        # The computer turned on Bot-to-Bot Communication Mode itself.
        assert standin.bot_to_bot_enabled(COMPUTER_BOT)
        assert server._get_telegram_link_service().bot_to_bot == {"state": "enabled"}

        device = Device(base_url)
        async with httpx.AsyncClient() as client:
            # Before the device bot turns the mode on, Telegram refuses to deliver.
            refused = await client.post(f"{device.base}/sendMessage", json={"chat_id": f"@{COMPUTER_BOT}", "text": "x"})
            assert refused.status_code == 403
            await device.call(client, "setMySettings", can_communicate_with_bots=True)

            pong = await device.exchange(client, "00000000000000a1", "/ayl_ping")
            assert json.loads(pong.split("\n", 1)[1])["approval"] == "required"
            # The owner approves the request the ping created.
            service = server._get_telegram_link_service()
            [request] = service.pending_requests()
            assert request["username"] == DEVICE_BOT
            telegram_link.approve_device(server.STATE.config, request["bot_id"], request["username"])
            service.clear_request(request["bot_id"])

            hello, handshake = build_cpace_hello("synthetic-pairing-password", purpose="autopair")
            hello_answer = await device.exchange(client, "00000000000000a2", f"/autopair_hello\n{hello}")
            assert hello_answer.startswith("/autopair_hello_answer\n")
            session = complete_cpace_handshake(hello_answer.split("\n", 1)[1], handshake)
            offer = {"hash": "hash::synthetic-pairing-password",
                     "offer": {"type": "offer", "sdp": "v=0\r\n" + "a=x\r\n" * 300}, "iceServers": []}
            sealed = encrypt_cpace_message(json.dumps(offer, separators=(",", ":")), session)
            answer = await device.exchange(client, "00000000000000a3", f"/autopair\n{sealed}")
            assert answer.startswith("/autopair_answer\n")
            plain = json.loads(PairingRouter._decode_compressed_payload_if_needed(
                decrypt_cpace_message(answer.split("\n", 1)[1], session)))
            assert "a=answered-for:" in plain["answer"]["sdp"]
            # A locked config keeps the paired device bot in memory.
            assert str(5550000002) in server.STATE.config["telegram"]["link"]["devices"]

        # Every reply went to the device bot by @username, never to a person.
        replies = [entry for entry in standin.log if entry[0] == COMPUTER_BOT and entry[1] == "sendMessage"]
        assert replies and all(entry[2]["chat_id"] == f"@{DEVICE_BOT}" for entry in replies)
        assert people_messages == []
    finally:
        await server.stop_telegram()
        server.STATE.config, server.STATE.telegram_app, server.STATE.last_telegram_token = original
        standin.stop()
