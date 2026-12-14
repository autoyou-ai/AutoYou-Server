# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License. See LICENSE.

"""Telegram Link: AutoPair carried between an app's own bot and this computer's bot."""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from tests.support.paths import ensure_repo_on_path

ensure_repo_on_path()

import server
from pairing_router import PairingRouter
from shared import telegram_link
from shared.pairing_cpace import build_cpace_hello, complete_cpace_handshake, decrypt_cpace_message, encrypt_cpace_message
from shared.telegram_link import (
    ERROR_COMMAND,
    FrameAssembler,
    PONG_COMMAND,
    TelegramLinkService,
    encode_frames,
    parse_frame,
)

# Synthetic Telegram ids and usernames only.
DEVICE_BOT_ID = 5550002001
DEVICE_BOT = "ay_test_phone_bot"
OTHER_BOT_ID = 5550002002


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class RecordingBot:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_message(self, **kwargs):
        self.sent.append(kwargs)


def bot_update(text, *, bot_id=DEVICE_BOT_ID, username=DEVICE_BOT, is_bot=True):
    user = SimpleNamespace(id=bot_id, username=username, is_bot=is_bot)
    return SimpleNamespace(message=SimpleNamespace(text=text, from_user=user), effective_user=user)


def link_cfg(**link):
    cfg = {"telegram": {"bot_token": "5550000000:synthetic", "bot_username": "@ay_test_computer_bot"}}
    if link:
        cfg["telegram"]["link"] = link
    return cfg


def approved_cfg(**link):
    """A computer whose owner already approved the test device bot."""
    cfg = link_cfg(**link)
    telegram_link.approve_device(cfg, str(DEVICE_BOT_ID), DEVICE_BOT, now=1)
    return cfg


def reassemble(sent, request_id):
    assembler = FrameAssembler()
    result = None
    for item in sent:
        frame = parse_frame(item["text"])
        assert frame is not None and frame.request_id == request_id
        result = assembler.add("computer", frame)
    return result


def make_service(cfg, process, *, clock=None, remembered=None):
    async def no_sleep(_seconds):
        return None

    return TelegramLinkService(
        process_pairing=process,
        get_config=lambda: cfg,
        remember_device=lambda bot_id, username: (remembered if remembered is not None else []).append((bot_id, username)),
        clock=clock or Clock(),
        sleep=no_sleep,
    )


# ── Frames ─────────────────────────────────────────────────────────────────


def test_frames_round_trip_in_any_order():
    text = "/autopair\n" + "A" * 9000
    frames = encode_frames("0123456789abcdef", text)
    assert len(frames) == 3
    assert all(len(frame) <= 4096 for frame in frames)
    assembler = FrameAssembler()
    parsed = [parse_frame(frame) for frame in frames]
    assert assembler.add("bot", parsed[2]) is None
    assert assembler.add("bot", parsed[0]) is None
    assert assembler.add("bot", parsed[1]) == text
    assert assembler.pending_count() == 0


@pytest.mark.parametrize(
    "text",
    [
        "AYL1 0123456789abcdef.1/1",  # no body
        "AYL1 0123456789ABCDEF.1/1\nx",  # upper-case id
        "AYL1 0123456789abcdef.2/1\nx",  # index past total
        "AYL1 0123456789abcdef.1/9\nx",  # too many parts
        "AYL2 0123456789abcdef.1/1\nx",
        "/autopair\nabc",
        None,
    ],
)
def test_malformed_frames_are_rejected(text):
    assert parse_frame(text) is None


def test_commands_longer_than_eight_frames_are_refused():
    with pytest.raises(ValueError):
        encode_frames("0123456789abcdef", "x" * (telegram_link.MAX_MESSAGE_CHARS + 1))


def test_incomplete_reassembly_expires():
    clock = Clock()
    assembler = FrameAssembler(clock=clock, ttl_seconds=60)
    frames = [parse_frame(frame) for frame in encode_frames("0123456789abcdef", "y" * 7000)]
    assert assembler.add("bot", frames[0]) is None
    clock.now += 61
    assert assembler.add("bot", frames[1]) is None  # the first half was dropped
    assert assembler.pending_count() == 1


def test_bot_usernames_are_normalized():
    assert telegram_link.normalize_bot_username("@AutoYou_Home_bot") == "AutoYou_Home_bot"
    assert telegram_link.normalize_bot_username("https://t.me/autoyou_home_bot") == "autoyou_home_bot"
    assert telegram_link.normalize_bot_username("not a name") == ""


# ── Policy ─────────────────────────────────────────────────────────────────


def test_link_needs_a_bot_token_and_defaults_on():
    assert telegram_link.link_enabled({}) is False
    assert telegram_link.link_enabled(link_cfg()) is True
    assert telegram_link.link_enabled(link_cfg(enabled=False)) is False


def test_locked_link_only_accepts_remembered_devices():
    cfg = link_cfg(enabled=True, allow_new_devices=False, devices={})
    assert telegram_link.sender_allowed(cfg, str(DEVICE_BOT_ID)) is False
    telegram_link.record_device(cfg, str(DEVICE_BOT_ID), DEVICE_BOT, now=5)
    assert telegram_link.sender_allowed(cfg, str(DEVICE_BOT_ID)) is True
    status = telegram_link.public_status(cfg)
    assert status["devices"][0]["username"] == DEVICE_BOT
    assert "bot_token" not in json.dumps(status)


# ── Service ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_messages_from_people_are_left_for_the_normal_handlers():
    service = make_service(link_cfg(), process=None)
    assert await service.handle_update(bot_update("hello", is_bot=False), RecordingBot()) is False


@pytest.mark.asyncio
async def test_ping_answers_the_device_bot_by_username():
    bot = RecordingBot()
    service = make_service(approved_cfg(), process=None)
    [frame] = encode_frames("00000000000000aa", "/ayl_ping")
    assert await service.handle_update(bot_update(frame), bot) is True
    assert bot.sent[0]["chat_id"] == f"@{DEVICE_BOT}"
    reply = reassemble(bot.sent, "00000000000000aa")
    assert reply.startswith(PONG_COMMAND + "\n")
    assert json.loads(reply.split("\n", 1)[1]) == {"v": 1, "enrolled": True}


@pytest.mark.asyncio
async def test_disabled_link_and_plain_bot_chatter_get_no_reply():
    bot = RecordingBot()
    calls = []

    async def process(text, sender):
        calls.append(text)
        return "/autopair_answer\nx"

    disabled = make_service(link_cfg(enabled=False), process)
    [frame] = encode_frames("00000000000000ab", "/autopair\npayload")
    assert await disabled.handle_update(bot_update(frame), bot) is True
    enabled = make_service(link_cfg(), process)
    assert await enabled.handle_update(bot_update("hi there, fellow bot"), bot) is True
    assert bot.sent == [] and calls == []


@pytest.mark.asyncio
async def test_other_commands_are_refused_without_reaching_the_pairing_router():
    bot = RecordingBot()
    calls = []

    async def process(text, sender):
        calls.append(text)
        return "never"

    service = make_service(approved_cfg(), process)
    [frame] = encode_frames("00000000000000ac", "/pair")
    await service.handle_update(bot_update(frame), bot)
    assert calls == []
    assert reassemble(bot.sent, "00000000000000ac") == f"{ERROR_COMMAND}\nunsupported_command"


@pytest.mark.asyncio
async def test_new_device_bots_are_rate_limited_and_errors_are_not_repeated():
    bot = RecordingBot()

    async def process(text, sender):
        return "/autopair_hello_answer\nok"

    clock = Clock()
    service = make_service(link_cfg(require_approval=False), process, clock=clock)
    for attempt in range(telegram_link.NEW_DEVICE_LIMIT[0] + 3):
        [frame] = encode_frames(f"{attempt:016x}", "/autopair_hello\nhello")
        await service.handle_update(bot_update(frame), bot)
    texts = [item["text"].split("\n", 1)[1] for item in bot.sent]
    assert texts.count("/autopair_hello_answer\nok") == telegram_link.NEW_DEVICE_LIMIT[0]
    assert texts.count(f"{ERROR_COMMAND}\nrate_limited") == 1


@pytest.mark.asyncio
async def test_flood_control_is_waited_out():
    waits = []

    class FloodedBot(RecordingBot):
        def __init__(self):
            super().__init__()
            self.failures = 1

        async def send_message(self, **kwargs):
            if self.failures:
                self.failures -= 1
                raise type("RetryAfter", (Exception,), {"retry_after": 2})()
            await super().send_message(**kwargs)

    async def record_sleep(seconds):
        waits.append(seconds)

    service = TelegramLinkService(
        process_pairing=None, get_config=link_cfg, remember_device=lambda *_: None, sleep=record_sleep,
    )
    bot = FloodedBot()
    assert await service.send(bot, DEVICE_BOT, "00000000000000ad", "/ayl_pong\n{}") is True
    assert waits == [2.0] and len(bot.sent) == 1


@pytest.mark.asyncio
async def test_tier_a_pairing_round_trip_through_two_bots():
    """A real CPace Tier A exchange split into several frames each way."""
    answers = []

    async def answer_offer(_sender_id, payload):
        answers.append(payload)
        lines = [
            f"a=candidate:{hashlib.sha256(str(index).encode()).hexdigest()[:24]} 1 udp {2113937151 - index} "
            f"192.0.2.{index % 250 + 1} {50000 + index} typ host\r\n"
            for index in range(120)
        ]
        return {"type": "answer", "sdp": "v=0\r\n" + "".join(lines)}

    async def noop_async(*_args, **_kwargs):
        return True

    router = PairingRouter()
    router.configure(
        generate_hash=lambda password: f"hash::{password}",
        aead_encrypt=lambda payload, password: payload,
        aead_decrypt=lambda payload, password: payload,
        get_current_password=lambda: "autoyou123",
        get_security_mode=lambda: "secure",
        get_totp_secret_for_sender=lambda *_: None,
        get_all_totp_secrets=lambda: {},
        get_tunnelmole_status=lambda: {"status": "stopped"},
        extend_tunnelmole_timer=noop_async,
        start_tunnelmole_service_with_timer=noop_async,
        generate_otp_hash_and_cache=lambda *_: "otp-hash",
        handle_autopair_offer=answer_offer,
        get_pairing_tier=lambda: "A",
    )

    async def process(text, sender):
        return await router.process_message(text, platform="telegram", sender_id=sender)

    cfg = approved_cfg()
    remembered = []
    service = make_service(cfg, process, remembered=remembered)
    computer_bot = RecordingBot()

    async def exchange(request_id, command):
        computer_bot.sent.clear()
        for frame in encode_frames(request_id, command, chunk_chars=700):
            await service.handle_update(bot_update(frame), computer_bot)
        assert all(item["chat_id"] == f"@{DEVICE_BOT}" for item in computer_bot.sent)
        return reassemble(computer_bot.sent, request_id)

    hello, handshake = build_cpace_hello("autoyou123", purpose="autopair")
    hello_answer = await exchange("1111111111111111", f"/autopair_hello\n{hello}")
    assert hello_answer.startswith("/autopair_hello_answer\n")
    assert remembered == []  # a hello proves nothing yet
    session = complete_cpace_handshake(hello_answer.split("\n", 1)[1], handshake)

    offer = {"hash": "hash::autoyou123", "offer": {"type": "offer", "sdp": "v=0\r\n" + "a=x\r\n" * 300}, "iceServers": []}
    encrypted = encrypt_cpace_message(json.dumps(offer, separators=(",", ":")), session)
    answer = await exchange("2222222222222222", f"/autopair\n{encrypted}")
    assert answer.startswith("/autopair_answer\n")
    assert len(computer_bot.sent) > 1
    plaintext = decrypt_cpace_message(answer.split("\n", 1)[1], session)
    decoded = json.loads(PairingRouter._decode_compressed_payload_if_needed(plaintext))
    assert decoded["answer"]["sdp"].count("a=candidate:") == 120
    assert answers and answers[0]["offer"]["sdp"].count("a=x") == 300
    assert remembered == [(str(DEVICE_BOT_ID), DEVICE_BOT)]


@pytest.mark.asyncio
async def test_wrong_password_gets_an_error_and_is_not_remembered():
    router = PairingRouter()

    async def noop_async(*_args, **_kwargs):
        return True

    async def never(*_args):
        raise AssertionError("offer must not be answered")

    router.configure(
        generate_hash=lambda password: f"hash::{password}",
        aead_encrypt=lambda payload, password: payload,
        aead_decrypt=lambda payload, password: payload,
        get_current_password=lambda: "autoyou123",
        get_security_mode=lambda: "secure",
        get_totp_secret_for_sender=lambda *_: None,
        get_all_totp_secrets=lambda: {},
        get_tunnelmole_status=lambda: {"status": "stopped"},
        extend_tunnelmole_timer=noop_async,
        start_tunnelmole_service_with_timer=noop_async,
        generate_otp_hash_and_cache=lambda *_: "otp-hash",
        handle_autopair_offer=never,
        get_pairing_tier=lambda: "A",
    )

    async def process(text, sender):
        return await router.process_message(text, platform="telegram", sender_id=sender)

    remembered = []
    service = make_service(approved_cfg(), process, remembered=remembered)
    bot = RecordingBot()
    hello, handshake = build_cpace_hello("wrong-password", purpose="autopair")
    [frame] = encode_frames("3333333333333333", f"/autopair_hello\n{hello}")
    await service.handle_update(bot_update(frame), bot)
    hello_answer = reassemble(bot.sent, "3333333333333333")
    bot.sent.clear()
    session = complete_cpace_handshake(hello_answer.split("\n", 1)[1], handshake)
    offer = {"hash": "hash::wrong-password", "offer": {"type": "offer", "sdp": "v=0\r\n"}, "iceServers": []}
    encrypted = encrypt_cpace_message(json.dumps(offer, separators=(",", ":")), session)
    for frame in encode_frames("4444444444444444", f"/autopair\n{encrypted}"):
        await service.handle_update(bot_update(frame), bot)
    reply = reassemble(bot.sent, "4444444444444444")
    assert not reply.startswith("/autopair_answer\n")
    assert remembered == []


# ── Owner approval ─────────────────────────────────────────────────────────


async def send_command(service, bot, request_id, command, **sender):
    bot.sent.clear()
    [frame] = encode_frames(request_id, command)
    await service.handle_update(bot_update(frame, **sender), bot)
    return reassemble(bot.sent, request_id) if bot.sent else None


@pytest.mark.asyncio
async def test_an_unknown_bot_waits_for_approval_and_never_reaches_pairing():
    calls = []

    async def process(text, sender):
        calls.append(text)
        return "/autopair_answer\nx"

    cfg = link_cfg()
    service = make_service(cfg, process)
    bot = RecordingBot()

    pong = await send_command(service, bot, "00000000000000b1", "/ayl_ping")
    assert json.loads(pong.split("\n", 1)[1]) == {"v": 1, "enrolled": False, "approval": "required"}
    refused = await send_command(service, bot, "00000000000000b2", "/autopair\npayload")
    assert refused == f"{ERROR_COMMAND}\napproval_required"
    assert calls == []
    [request] = service.pending_requests()
    assert request["bot_id"] == str(DEVICE_BOT_ID) and request["username"] == DEVICE_BOT
    # Nothing a stranger sends is written into the configuration.
    assert "link" not in cfg["telegram"]

    telegram_link.approve_device(cfg, str(DEVICE_BOT_ID), service.pending_username(str(DEVICE_BOT_ID)))
    service.clear_request(str(DEVICE_BOT_ID))
    assert service.pending_requests() == []
    assert await send_command(service, bot, "00000000000000b3", "/autopair\npayload") == "/autopair_answer\nx"
    assert calls == ["/autopair\npayload"]


@pytest.mark.asyncio
async def test_strangers_cannot_flood_requests_or_replies():
    clock = Clock()
    service = make_service(link_cfg(), process=None, clock=clock)
    bot = RecordingBot()
    for index in range(100):
        [frame] = encode_frames(f"{index:016x}", "/ayl_ping")
        await service.handle_update(bot_update(frame, bot_id=6000 + index, username=f"ay_flood_{index}_bot"), bot)
    assert len(service.pending_requests()) == telegram_link.MAX_REQUESTS
    assert len(bot.sent) == telegram_link.STRANGER_REPLY_POOL_LIMIT[0]
    clock.now += telegram_link.REQUEST_TTL_SECONDS + 1
    assert service.pending_requests() == []


@pytest.mark.asyncio
async def test_one_stranger_gets_only_a_few_replies_and_chatter_is_not_listed():
    service = make_service(link_cfg(), process=None)
    bot = RecordingBot()
    assert await send_command(service, bot, "00000000000000b4", "/pair") is None
    assert service.pending_requests() == []
    replies = [await send_command(service, bot, f"{index:016x}", "/ayl_ping") for index in range(10)]
    assert sum(1 for reply in replies if reply) == telegram_link.STRANGER_REPLY_LIMIT[0]


@pytest.mark.asyncio
async def test_locked_link_lists_no_requests():
    service = make_service(link_cfg(allow_new_devices=False), process=None)
    bot = RecordingBot()
    assert await send_command(service, bot, "00000000000000b5", "/ayl_ping") is None
    assert service.pending_requests() == []


def test_approval_is_on_for_new_and_existing_settings():
    assert telegram_link.needs_approval(link_cfg(), str(DEVICE_BOT_ID)) is True
    # A configuration saved before approval existed is covered too.
    saved_earlier = link_cfg(enabled=True, allow_new_devices=True, devices={})
    assert telegram_link.needs_approval(saved_earlier, str(DEVICE_BOT_ID)) is True
    assert telegram_link.needs_approval(approved_cfg(), str(DEVICE_BOT_ID)) is False


def test_admin_approves_only_a_bot_that_asked(monkeypatch):
    from fastapi.testclient import TestClient

    original_config = server.STATE.config
    original_sessions = dict(server.ADMIN_SESSIONS)

    def fake_save(cfg, **_kwargs):
        server.STATE.config = cfg
        return cfg

    try:
        server.STATE.config = link_cfg()
        service = make_service(server.STATE.config, process=None)
        service._note_request(str(DEVICE_BOT_ID), DEVICE_BOT)
        monkeypatch.setattr(server, "_get_telegram_link_service", lambda: service)
        monkeypatch.setattr(server, "_config_write_block_reason", lambda: None)
        monkeypatch.setattr(server, "_save_and_reload_state_config", fake_save)
        monkeypatch.setattr(server, "_loaded_config_for_update",
                            lambda copy_config=False: json.loads(json.dumps(server.STATE.config)))
        monkeypatch.setattr(server.STATE, "telegram_app", None)
        server.ADMIN_SESSIONS["test-admin-session"] = True
        client = TestClient(server.admin_app)
        client.cookies.set("admin_session", "test-admin-session")
        client.headers.update({"Origin": "http://testserver", "Referer": "http://testserver/admin"})

        assert client.get("/api/telegram/link").json()["requests"][0]["username"] == DEVICE_BOT
        refused = client.post("/api/telegram/link", json={"approve_device": str(OTHER_BOT_ID)})
        assert refused.status_code == 404
        approved = client.post("/api/telegram/link", json={"approve_device": str(DEVICE_BOT_ID)}).json()
        assert approved["requests"] == []
        assert [item["bot_id"] for item in approved["devices"]] == [str(DEVICE_BOT_ID)]
        assert approved["devices"][0]["pair_count"] == 0

        service._note_request(str(OTHER_BOT_ID), "ay_test_tablet_bot")
        ignored = client.post("/api/telegram/link", json={"dismiss_request": str(OTHER_BOT_ID)}).json()
        assert ignored["requests"] == [] and len(ignored["devices"]) == 1
    finally:
        server.STATE.config = original_config
        server.ADMIN_SESSIONS.clear()
        server.ADMIN_SESSIONS.update(original_sessions)


# ── Server wiring ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_server_handler_stops_bot_updates_and_passes_people_through(monkeypatch):
    seen = []

    class FakeService:
        @staticmethod
        def is_bot_update(update):
            return TelegramLinkService.is_bot_update(update)

        async def handle_update(self, update, bot):
            seen.append(update)
            return True

    monkeypatch.setattr(server, "_get_telegram_link_service", lambda: FakeService())
    context = SimpleNamespace(bot=RecordingBot())
    assert await server.telegram_link_update(bot_update("hi", is_bot=False), context) is None
    with pytest.raises(server.ApplicationHandlerStop):
        await server.telegram_link_update(bot_update("AYL1 x"), context)
    assert len(seen) == 1


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("", ""),
        ("https://bots.example.test/", "https://bots.example.test"),
        ("http://127.0.0.1:8081", "http://127.0.0.1:8081"),
        ("http://192.0.2.5:8081", ""),
        ("ftp://bots.example.test", ""),
    ],
)
def test_bot_api_server_address_rules(monkeypatch, value, expected):
    monkeypatch.setenv("AUTOYOU_TELEGRAM_BOT_API_URL", value)
    assert server._telegram_bot_api_base_url() == expected


def test_locked_config_keeps_a_new_device_in_memory(monkeypatch):
    original = server.STATE.config
    try:
        server.STATE.config = link_cfg(enabled=True, allow_new_devices=True, devices={})
        monkeypatch.setattr(server, "_config_write_block_reason", lambda: "locked")
        monkeypatch.setattr(server, "_save_and_reload_state_config",
                            lambda *_a, **_k: pytest.fail("must not write a locked config"))
        server._remember_telegram_link_device(str(DEVICE_BOT_ID), DEVICE_BOT)
        assert telegram_link.is_known_device(server.STATE.config, str(DEVICE_BOT_ID))
    finally:
        server.STATE.config = original


def test_admin_can_lock_new_devices_and_forget_one(monkeypatch):
    from fastapi.testclient import TestClient

    original_config = server.STATE.config
    original_sessions = dict(server.ADMIN_SESSIONS)
    saved = []

    def fake_save(cfg, **_kwargs):
        saved.append(cfg)
        server.STATE.config = cfg
        return cfg

    try:
        cfg = link_cfg(enabled=True, allow_new_devices=True, devices={})
        telegram_link.record_device(cfg, str(DEVICE_BOT_ID), DEVICE_BOT, now=10)
        telegram_link.record_device(cfg, str(OTHER_BOT_ID), "ay_test_tablet_bot", now=11)
        server.STATE.config = cfg
        monkeypatch.setattr(server, "_config_write_block_reason", lambda: None)
        monkeypatch.setattr(server, "_save_and_reload_state_config", fake_save)
        monkeypatch.setattr(server, "_loaded_config_for_update",
                            lambda copy_config=False: json.loads(json.dumps(server.STATE.config)))
        server.ADMIN_SESSIONS["test-admin-session"] = True
        client = TestClient(server.admin_app)
        client.cookies.set("admin_session", "test-admin-session")
        client.headers.update({"Origin": "http://testserver", "Referer": "http://testserver/admin"})

        status = client.get("/api/telegram/link").json()
        assert status["enabled"] is True and len(status["devices"]) == 2
        assert status["bot_username"] == "ay_test_computer_bot"

        response = client.post("/api/telegram/link", json={"allow_new_devices": False, "remove_device": str(OTHER_BOT_ID)})
        assert response.status_code == 200
        body = response.json()
        assert body["allow_new_devices"] is False
        assert [item["bot_id"] for item in body["devices"]] == [str(DEVICE_BOT_ID)]
        assert saved and "5550000000:synthetic" not in json.dumps(body)
    finally:
        server.STATE.config = original_config
        server.ADMIN_SESSIONS.clear()
        server.ADMIN_SESSIONS.update(original_sessions)


# ── Who can connect ────────────────────────────────────────────────────────


def test_policy_maps_to_the_stored_switches():
    for policy, allow_new, approval in (("approve", True, True), ("listed", False, True), ("anyone", True, False)):
        link = {"allow_new_devices": True, "require_approval": True}
        telegram_link.apply_policy(link, policy)
        if policy != "listed":
            assert link == {"allow_new_devices": allow_new, "require_approval": approval}
        assert telegram_link.link_policy(link_cfg(**link)) == policy
    with pytest.raises(ValueError):
        telegram_link.apply_policy({}, "everyone")


@pytest.mark.asyncio
async def test_a_bot_added_by_name_connects_without_a_request_and_is_pinned_to_its_id():
    calls = []

    async def process(text, sender):
        calls.append(sender)
        return "/autopair_hello_answer\nok"

    cfg = link_cfg(allow_new_devices=False, require_approval=True)
    telegram_link.add_username(cfg, "@" + DEVICE_BOT)
    bound = []

    def bind(bot_id, username):
        telegram_link.bind_added_device(cfg, bot_id, username)
        bound.append((bot_id, username))

    service = TelegramLinkService(process_pairing=process, get_config=lambda: cfg, remember_device=lambda *_: None,
                                  bind_device=bind, clock=Clock())
    bot = RecordingBot()
    assert await send_command(service, bot, "00000000000000e1", "/autopair_hello\nhello") == "/autopair_hello_answer\nok"
    assert bound == [(str(DEVICE_BOT_ID), DEVICE_BOT)]
    assert telegram_link.public_status(cfg)["added_usernames"] == []
    assert telegram_link.is_known_device(cfg, str(DEVICE_BOT_ID))
    # Another bot that later takes the same name is a stranger.
    assert await send_command(service, bot, "00000000000000e2", "/autopair_hello\nhello", bot_id=OTHER_BOT_ID) is None
    assert calls == [str(DEVICE_BOT_ID)]


@pytest.mark.asyncio
async def test_a_strangers_later_frames_never_reach_the_reassembly_buffer():
    service = make_service(link_cfg(), process=None)
    bot = RecordingBot()
    frames = encode_frames("00000000000000e3", "/autopair\n" + "A" * 9000)
    for frame in frames[1:]:
        await service.handle_update(bot_update(frame), bot)
    assert service._assembler.pending_count() == 0 and bot.sent == []
    await service.handle_update(bot_update(frames[0]), bot)
    assert reassemble(bot.sent, "00000000000000e3") == f"{ERROR_COMMAND}\napproval_required"
    assert service._assembler.pending_count() == 0


def test_admin_sets_the_policy_and_adds_a_device_by_name(monkeypatch):
    from fastapi.testclient import TestClient

    original_config = server.STATE.config
    original_sessions = dict(server.ADMIN_SESSIONS)

    def fake_save(cfg, **_kwargs):
        server.STATE.config = cfg
        return cfg

    try:
        server.STATE.config = link_cfg()
        monkeypatch.setattr(server, "_config_write_block_reason", lambda: None)
        monkeypatch.setattr(server, "_save_and_reload_state_config", fake_save)
        monkeypatch.setattr(server, "_loaded_config_for_update",
                            lambda copy_config=False: json.loads(json.dumps(server.STATE.config)))
        monkeypatch.setattr(server.STATE, "telegram_app", None)
        server.ADMIN_SESSIONS["test-admin-session"] = True
        client = TestClient(server.admin_app)
        client.cookies.set("admin_session", "test-admin-session")
        client.headers.update({"Origin": "http://testserver", "Referer": "http://testserver/admin"})

        assert client.get("/api/telegram/link").json()["policy"] == "approve"
        body = client.post("/api/telegram/link", json={"policy": "listed"}).json()
        assert body["policy"] == "listed" and body["allow_new_devices"] is False
        assert client.post("/api/telegram/link", json={"policy": "everyone"}).status_code == 400
        body = client.post("/api/telegram/link", json={"add_device_username": "https://t.me/" + DEVICE_BOT}).json()
        assert body["added_usernames"] == [DEVICE_BOT]
        assert client.post("/api/telegram/link", json={"add_device_username": "bad name"}).status_code == 400
        body = client.post("/api/telegram/link", json={"remove_added_username": "@" + DEVICE_BOT}).json()
        assert body["added_usernames"] == []
    finally:
        server.STATE.config = original_config
        server.ADMIN_SESSIONS.clear()
        server.ADMIN_SESSIONS.update(original_sessions)


def test_the_first_pairing_after_approval_is_saved(monkeypatch):
    original = server.STATE.config
    saved = []
    try:
        cfg = link_cfg()
        telegram_link.approve_device(cfg, str(DEVICE_BOT_ID), DEVICE_BOT, now=1)
        server.STATE.config = cfg
        monkeypatch.setattr(server, "_config_write_block_reason", lambda: None)
        monkeypatch.setattr(server, "_loaded_config_for_update",
                            lambda copy_config=False: json.loads(json.dumps(server.STATE.config)))

        def fake_save(new_cfg, **_kwargs):
            saved.append(new_cfg)
            return new_cfg

        monkeypatch.setattr(server, "_save_and_reload_state_config", fake_save)
        server._remember_telegram_link_device(str(DEVICE_BOT_ID), DEVICE_BOT)
        assert len(saved) == 1
        assert telegram_link.link_config(server.STATE.config)["devices"][str(DEVICE_BOT_ID)]["pair_count"] == 1
        # Later pairings only refresh the counters in memory.
        server._remember_telegram_link_device(str(DEVICE_BOT_ID), DEVICE_BOT)
        assert len(saved) == 1
    finally:
        server.STATE.config = original
