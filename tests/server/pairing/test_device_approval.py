# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Approve-once pairing: a TV asks, the owner approves, the TV reconnects alone."""

from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace

import pyotp
import pytest

from tests.support.paths import ensure_repo_on_path

ensure_repo_on_path()

import server  # noqa: E402
from shared import device_approval as da  # noqa: E402
import pysodium  # noqa: E402  (loadable once shared.device_approval has run)
from shared.pairing_cpace import (  # noqa: E402
    build_cpace_hello,
    complete_cpace_handshake,
    decrypt_cpace_message,
    encrypt_cpace_message,
)


class _Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


def _memory_store():
    saved = {"entries": []}
    store = da.TrustedDeviceStore(lambda: saved["entries"], lambda entries: saved.__setitem__("entries", list(entries)))
    return store, saved


class _Device:
    """What a TV does, written from the protocol description alone."""

    def __init__(self):
        self.public, self.private = pysodium.crypto_box_keypair()
        self.nonce = os.urandom(32)

    def start_body(self, name="Living room TV"):
        return {
            "name": name,
            "platform": "tvos",
            "public_key": da.b64e(self.public),
            "commitment": da.b64e(da.nonce_commitment(self.nonce)),
        }

    def finish(self, started):
        server_public = da.b64d(started["server_public_key"])
        server_nonce = da.b64d(started["server_nonce"])
        shared = pysodium.crypto_scalarmult_curve25519(self.private, server_public)
        transcript = da.approval_transcript(self.public, server_public, self.nonce, server_nonce)
        self.check = da.check_number(transcript)
        self.key = da.seal_key(shared, transcript)

    def open(self, request_id, sealed):
        plaintext = pysodium.crypto_aead_chacha20poly1305_ietf_decrypt(
            da.b64d(sealed["box"]), request_id.encode("ascii"), da.b64d(sealed["nonce"]), self.key
        )
        return json.loads(plaintext)


def _approve_through_broker(broker, device, address="192.0.2.10"):
    started = broker.start(address=address, **device.start_body())
    device.finish(started)
    revealed = broker.reveal(request_id=started["request_id"], nonce=da.b64e(device.nonce))
    return started, revealed


def test_both_screens_show_the_same_number_and_only_the_device_can_open_its_secret():
    store, saved = _memory_store()
    broker = da.DeviceApprovalBroker(store, clock=_Clock())
    device = _Device()
    started, revealed = _approve_through_broker(broker, device)

    assert revealed["check_code"] == device.check
    assert len(device.check) == 6 and device.check.isdigit()
    [waiting] = broker.waiting()
    assert waiting["check_code"] == device.check and waiting["name"] == "Living room TV"
    assert broker.poll(started["request_id"])["status"] == "waiting"

    approved = broker.approve(started["request_id"], server_name="Synthetic Server")
    assert "secret" not in approved
    result = broker.poll(started["request_id"])
    assert result["status"] == "approved"
    opened = device.open(started["request_id"], result["sealed"])
    assert opened["device_id"] == approved["device_id"]
    assert store.secret_for(opened["device_id"]) == opened["secret"]
    assert all("secret" not in entry for entry in store.list_public())
    # Delivered once; a second poll learns nothing.
    assert broker.poll(started["request_id"]) == {"status": "expired"}

    other = _Device()
    other.key = da.seal_key(os.urandom(32), b"another transcript")
    with pytest.raises(Exception):
        other.open(started["request_id"], result["sealed"])


def test_a_reveal_that_breaks_the_commitment_ends_the_request():
    store, _ = _memory_store()
    broker = da.DeviceApprovalBroker(store, clock=_Clock())
    device = _Device()
    started = broker.start(address="192.0.2.11", **device.start_body())
    with pytest.raises(da.DeviceApprovalError):
        broker.reveal(request_id=started["request_id"], nonce=da.b64e(os.urandom(32)))
    with pytest.raises(da.DeviceApprovalError):
        broker.reveal(request_id=started["request_id"], nonce=da.b64e(device.nonce))
    assert broker.waiting() == []


def test_nothing_is_approved_before_the_number_is_shown_and_denial_is_final():
    store, saved = _memory_store()
    broker = da.DeviceApprovalBroker(store, clock=_Clock())
    device = _Device()
    started = broker.start(address="192.0.2.12", **device.start_body())
    with pytest.raises(da.DeviceApprovalError):
        broker.approve(started["request_id"])
    device.finish(started)
    broker.reveal(request_id=started["request_id"], nonce=da.b64e(device.nonce))
    broker.deny(started["request_id"])
    with pytest.raises(da.DeviceApprovalError):
        broker.approve(started["request_id"])
    assert broker.poll(started["request_id"]) == {"status": "denied"}
    assert saved["entries"] == []


def test_an_approval_nobody_collects_is_withdrawn_and_requests_expire():
    clock = _Clock()
    store, saved = _memory_store()
    broker = da.DeviceApprovalBroker(store, clock=clock)
    device = _Device()
    started, _ = _approve_through_broker(broker, device)
    broker.approve(started["request_id"])
    assert len(saved["entries"]) == 1
    clock.now += da.REQUEST_TTL_SECONDS + 1
    assert broker.poll(started["request_id"]) == {"status": "expired"}
    assert saved["entries"] == []

    waiting = _Device()
    _approve_through_broker(broker, waiting, address="192.0.2.13")
    clock.now += da.REQUEST_TTL_SECONDS + 1
    assert broker.waiting() == []


def test_requests_are_limited_and_asking_again_replaces_the_old_one():
    store, _ = _memory_store()
    broker = da.DeviceApprovalBroker(store, clock=_Clock())
    first = broker.start(address="192.0.2.20", **_Device().start_body())
    broker.start(address="192.0.2.20", **_Device().start_body())
    assert broker.poll(first["request_id"]) == {"status": "expired"}
    for index in range(da.MAX_WAITING_REQUESTS - 1):
        broker.start(address=f"192.0.2.{30 + index}", **_Device().start_body())
    with pytest.raises(da.DeviceApprovalError):
        broker.start(address="192.0.2.99", **_Device().start_body())
    with pytest.raises(da.DeviceApprovalError):
        broker.start(address="192.0.2.98", name="x", platform="tv", public_key=da.b64e(bytes(32)), commitment=da.b64e(bytes(32)))


def test_last_seen_is_written_at_most_every_ten_minutes_and_removal_is_immediate():
    store, saved = _memory_store()
    store.add(device_id=da.new_device_id(), secret=da.new_device_secret(), name="TV", platform="tvos")
    device_id = saved["entries"][0]["device_id"]
    writes = []
    store._save = lambda entries: (writes.append(1), saved.__setitem__("entries", list(entries)))
    store.touch(device_id, now=2_000_000_000)
    store.touch(device_id, now=2_000_000_060)
    assert len(writes) == 1
    assert store.remove(device_id) is True
    assert store.secret_for(device_id) is None
    assert store.remove(device_id) is False


def _fake_request(body, *, host="192.0.2.50", headers=None, query=None):
    raw = body if isinstance(body, (bytes, str)) else json.dumps(body)
    raw = raw.encode("utf-8") if isinstance(raw, str) else raw

    class _Request:
        client = SimpleNamespace(host=host)

        def __init__(self):
            self.headers = headers or {}
            self.query_params = query or {}

        async def body(self):
            return raw

        async def json(self):
            return json.loads(raw)

    return _Request()


@pytest.fixture
def secure_professional_server(monkeypatch):
    original_config = server.STATE.config
    original_router = server.pairing_router
    original_session = (server.STATE.server_password, server.STATE.config_unlock_password, server.STATE.config_store)
    totp_secret = pyotp.random_base32()
    cfg = server._default_config()
    cfg.setdefault("security", {})["mode"] = "secure_professional"
    cfg["security"]["tier"] = "B"
    cfg["security"]["totp_secret"] = totp_secret
    server.STATE.config = cfg
    server._set_config_session(
        config_store=server.CONFIG_STORE_NONE,
        server_password=server.DEFAULT_SERVER_PASSWORD,
        config_unlock_password=None,
    )
    server.pairing_router = original_router.__class__()
    monkeypatch.setattr(server, "_TRUSTED_DEVICE_STORE", None)
    monkeypatch.setattr(server, "_DEVICE_APPROVALS", None)
    # Persisting would write the encrypted config: keep it in memory here.
    monkeypatch.setattr(server, "_persist_state_config", lambda cfg, **_: "memory")
    monkeypatch.setattr(server, "_has_loaded_config_session", lambda: True)
    monkeypatch.setattr(server, "AUTOPAIR_RATE_LIMITER", server.RateLimiter(max_requests=50, window_seconds=60))
    captured = {}

    async def fake_handle_autopair_offer(sender_id, payload):
        captured["payload"] = dict(payload)
        return {"type": "answer", "sdp": "v=0", "pairing_mode": payload.get("_autoyou_pairing_mode")}

    monkeypatch.setattr(server.WEBRTC, "handle_autopair_offer", fake_handle_autopair_offer)
    try:
        yield SimpleNamespace(captured=captured, totp_secret=totp_secret)
    finally:
        server.STATE.config = original_config
        server.pairing_router = original_router
        server._set_config_session(
            config_store=original_session[2], server_password=original_session[0], config_unlock_password=original_session[1]
        )


def _signed_in(monkeypatch, value: bool):
    monkeypatch.setattr(server, "_require_login", (lambda request: None) if value else (lambda request: "redirect"))


def _hello_and_offer(secret, *, device_id, sender_id, totp_code=None):
    hello_env, handshake = build_cpace_hello(secret, purpose="autopair", device_id=device_id, totp_code=totp_code)
    headers = {"X-AutoYou-Platform": "local", "X-AutoYou-Session-Id": sender_id}
    hello = asyncio.run(server.autopair_hello_api(_fake_request(hello_env, headers=headers, query={"session_id": sender_id})))
    if hello.status_code != 200:
        return hello, None
    session = complete_cpace_handshake(hello.body.decode().split("\n", 1)[1], handshake)
    offer = {
        "hash": server._server_generate_hash(secret),
        "offer": {"type": "offer", "sdp": "v=0"},
        "iceServers": [],
        "_autoyou_pairing_platform": "local",
        "_autoyou_sender_id": sender_id,
        # A device can never name itself trusted; only the server sets this.
        "_autoyou_trusted_device": "dev_forged_by_the_client_000",
    }
    sealed = encrypt_cpace_message(json.dumps(offer), session)
    answer = asyncio.run(server.autopair_api(_fake_request(sealed, headers=headers, query={"session_id": sender_id})))
    return answer, session


def test_a_tv_joins_without_typing_and_reconnects_with_its_own_secret(secure_professional_server, monkeypatch):
    device = _Device()
    _signed_in(monkeypatch, False)
    monkeypatch.setattr(server, "_local_pair_network_error", lambda request, count_attempt=True: None)
    started = json.loads(asyncio.run(server.device_pair_start(_fake_request(device.start_body()))).body)
    device.finish(started)
    revealed = json.loads(
        asyncio.run(
            server.device_pair_reveal(
                _fake_request({"request_id": started["request_id"], "nonce": da.b64e(device.nonce)})
            )
        ).body
    )
    assert revealed["check_code"] == device.check

    # The device cannot approve itself.
    refused = asyncio.run(server.device_pair_approve(_fake_request({}), started["request_id"]))
    assert refused.status_code == 401

    _signed_in(monkeypatch, True)
    listed = json.loads(asyncio.run(server.device_pair_waiting(_fake_request({}))).body)
    assert [entry["check_code"] for entry in listed["requests"]] == [device.check]
    approved = asyncio.run(server.device_pair_approve(_fake_request({}), started["request_id"]))
    assert approved.status_code == 200

    _signed_in(monkeypatch, False)
    status = json.loads(
        asyncio.run(server.device_pair_status(_fake_request({}, query={"request_id": started["request_id"]}))).body
    )
    credential = device.open(started["request_id"], status["sealed"])

    # No authenticator code: the approval stands in for it.
    answer, session = _hello_and_offer(credential["secret"], device_id=credential["device_id"], sender_id="tv-synthetic-1")
    assert answer.status_code == 200, answer.body
    opened = decrypt_cpace_message(answer.body.decode().split("\n", 1)[1], session)
    assert opened
    payload = secure_professional_server.captured["payload"]
    assert payload["_autoyou_trusted_device"] == credential["device_id"]
    assert payload["_autoyou_pairing_mode"] == "totp_pair"

    # The server password does not stand in for the device's secret, and back.
    wrong, _ = _hello_and_offer(server.DEFAULT_SERVER_PASSWORD, device_id=credential["device_id"], sender_id="tv-synthetic-2")
    assert wrong.status_code != 200

    _signed_in(monkeypatch, True)
    removed = asyncio.run(server.trusted_device_remove(_fake_request({}), credential["device_id"]))
    assert removed.status_code == 200
    _signed_in(monkeypatch, False)
    after, _ = _hello_and_offer(credential["secret"], device_id=credential["device_id"], sender_id="tv-synthetic-3")
    assert after.status_code == 400
    assert da.NOT_APPROVED_MESSAGE in after.body.decode()


def test_password_pairing_still_needs_the_authenticator_code(secure_professional_server, monkeypatch):
    _signed_in(monkeypatch, False)
    monkeypatch.setattr(server, "_local_pair_network_error", lambda request, count_attempt=True: None)
    without_code, _ = _hello_and_offer(server.DEFAULT_SERVER_PASSWORD, device_id=None, sender_id="phone-synthetic-1")
    assert without_code.status_code == 400
    with_code, _ = _hello_and_offer(
        server.DEFAULT_SERVER_PASSWORD,
        device_id=None,
        sender_id="phone-synthetic-2",
        totp_code=pyotp.TOTP(secure_professional_server.totp_secret).now(),
    )
    assert with_code.status_code == 200
    assert "_autoyou_trusted_device" not in secure_professional_server.captured["payload"]


def test_join_requests_are_refused_from_outside_the_home_network_and_in_normal_mode(monkeypatch):
    _signed_in(monkeypatch, False)
    blocked = server.JSONResponse({"error": "blocked"}, status_code=403)
    monkeypatch.setattr(server, "_local_pair_network_error", lambda request, count_attempt=True: blocked)
    response = asyncio.run(server.device_pair_start(_fake_request(_Device().start_body(), host="203.0.113.5")))
    assert response.status_code == 403

    monkeypatch.setattr(server, "_local_pair_network_error", lambda request, count_attempt=True: None)
    monkeypatch.setattr(server, "get_security_mode", lambda: "normal")
    response = asyncio.run(server.device_pair_start(_fake_request(_Device().start_body())))
    assert response.status_code == 409


def test_native_join_requests_may_omit_origin_only_on_the_private_network():
    assert server._csrf_allows_native_local_pair_autopair_without_origin("/api/device-pair/start", "192.168.1.30")
    assert server._csrf_allows_native_local_pair_autopair_without_origin("/api/device-pair/reveal", "10.0.0.8")
    assert not server._csrf_allows_native_local_pair_autopair_without_origin("/api/device-pair/start", "8.8.4.4")
    assert not server._csrf_allows_native_local_pair_autopair_without_origin("/admin/devices/requests/x/approve", "192.168.1.30")
