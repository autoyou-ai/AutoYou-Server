# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""One voice conversation with a device over the XiaoZhi WebSocket protocol."""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import asyncio
import json
import logging
import secrets
from typing import Any, Dict, List, Optional

from fastapi import WebSocket

from . import audio, protocol
from .mcp import McpClient
from .registry import KIND_AUTOYOU, KIND_XIAOZHI, Device

LOGGER = logging.getLogger(__name__)

HELLO_TIMEOUT = 10.0
# A listening device streams constantly; total silence this long means it is gone.
IDLE_TIMEOUT = 150.0
KEEPALIVE_SECONDS = 15.0
PREBUFFER_FRAMES = 6
FRAME_SECONDS = audio.FRAME_MS / 1000.0
PREROLL_BYTES = audio.UPLINK_RATE * 2  # one second kept before speech starts
MAX_EMPTY_TURNS = 2
# What an autoyou-esp32 speaker sends ahead of listening: the audio around its
# own wake word. A few seconds at most.
MAX_AHEAD_BYTES = audio.UPLINK_RATE * 2 * 8
# Quiet after the wake word that does not yet end the question.
WAKE_PAUSE_SECONDS = 1.2

ASSISTANT_OFF_MESSAGE = "Turn on Assistant mode in AutoYou on your computer."
ERROR_REPLY = "Sorry, I couldn't answer that right now."
GOODBYE_REPLY = "Okay, goodbye."


class VoiceSession:
    def __init__(self, websocket: WebSocket, device: Device, hub: Any, backend: Any, *, version: int = 1) -> None:
        self.ws = websocket
        self.device = device
        self.hub = hub
        self.backend = backend
        self.version = version if version in (1, 2, 3) else 1
        self.session_id = secrets.token_hex(8)
        self.mcp: Optional[McpClient] = None
        self.listening = False
        self.mode = "auto"
        self.woke_by_voice = False
        self.follow_up = True
        self.listen_seconds = 8
        self.empty_turns = 0
        self.answered = False
        self.turn_task: Optional[asyncio.Task] = None
        self.speaking = False
        self.closed = False
        self._send_lock = asyncio.Lock()
        self._buffer: List[bytes] = []
        self._buffered = 0
        self._decoder = audio.OpusDecoder()
        self._detector = audio.EndpointDetector()
        self._ahead = bytearray()  # audio received before listening started
        self._lead = b""           # the wake word audio that begins the next question
        self._confirm = False      # its transcript must start with the wake word

    # -- sending --------------------------------------------------------------

    async def send_json(self, payload: Dict[str, Any]) -> None:
        if self.closed:
            return
        async with self._send_lock:
            await self.ws.send_text(json.dumps(payload, ensure_ascii=False))

    async def send_audio(self, packet: bytes) -> None:
        if self.closed:
            return
        async with self._send_lock:
            await self.ws.send_bytes(protocol.wrap_opus(packet, self.version))

    async def send(self, kind: str, **fields: Any) -> None:
        await self.send_json(protocol.message(kind, self.session_id, **fields))

    async def alert(self, status: str, message: str, emotion: str = "sad") -> None:
        await self.send("alert", status=status, message=message, emotion=emotion)

    async def close(self, code: int = 1000) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            await self.ws.close(code)
        except Exception:  # noqa: BLE001 - already gone
            pass

    # -- lifecycle -------------------------------------------------------------

    async def run(self) -> None:
        try:
            if not await self._handshake():
                return
            self.hub.attach_voice(self)
            while not self.closed:
                try:
                    event = await asyncio.wait_for(self.ws.receive(), IDLE_TIMEOUT)
                except asyncio.TimeoutError:
                    if self.turn_task and not self.turn_task.done():
                        continue
                    break
                if event.get("type") == "websocket.disconnect":
                    break
                data = event.get("bytes")
                if data is not None:
                    self._on_audio(data)
                    continue
                payload = protocol.parse_text(event.get("text") or "")
                if payload is not None:
                    await self._on_message(payload)
        except Exception as exc:  # noqa: BLE001 - a broken connection ends the session
            if not self.closed:
                LOGGER.info("Assistant device %s session ended: %s", self.device.device_id, type(exc).__name__)
        finally:
            self._cancel_turn()
            if self.mcp is not None:
                self.mcp.close()
            self.hub.detach_voice(self)
            await self.close()

    async def _handshake(self) -> bool:
        try:
            event = await asyncio.wait_for(self.ws.receive(), HELLO_TIMEOUT)
        except asyncio.TimeoutError:
            await self.close(1002)
            return False
        hello = protocol.parse_text(event.get("text") or "")
        if hello is None or hello.get("type") != "hello":
            await self.close(1002)
            return False
        declared = hello.get("version")
        if isinstance(declared, int) and declared in (1, 2, 3):
            self.version = declared
        await self.send_json(protocol.server_hello(self.session_id))
        settings = await asyncio.to_thread(self.backend.settings)
        if not settings.get("enabled"):
            await self.alert("Assistant is off", ASSISTANT_OFF_MESSAGE)
            await asyncio.sleep(0.3)
            await self.close()
            return False
        self.follow_up = bool(settings.get("follow_up", True))
        self.listen_seconds = int(settings.get("listen_seconds") or 8)
        features = hello.get("features") if isinstance(hello.get("features"), dict) else {}
        # autoyou-esp32 offers its tools on the control link; stock firmware
        # only here.
        if features.get("mcp") and self.device.kind == KIND_XIAOZHI:
            self.mcp = McpClient(self._send_mcp)
            self.mcp.start_discovery()
        self.backend.warm_up()
        return True

    async def _send_mcp(self, payload: Dict[str, Any]) -> None:
        await self.send("mcp", payload=payload)

    # -- receiving -------------------------------------------------------------

    async def _on_message(self, payload: Dict[str, Any]) -> None:
        kind = payload.get("type")
        if kind == "listen":
            state = payload.get("state")
            if state == "start":
                await self._start_listening(str(payload.get("mode") or "auto"))
            elif state == "stop":
                if self.listening and self.mode == "manual":
                    self._finish_utterance()
                self.listening = False
            elif state == "detect":
                self.woke_by_voice = True
                await self._take_wake_word(str(payload.get("text") or ""))
                # Only a new conversation competes with other listeners. Within
                # one, the wake word is the owner talking to this device again
                # (often right after its own answer, which the arbiter ignores).
                if not self.answered and self.turn_task is None and not await self.backend.claim_wake(self.device):
                    # Another listener in the home is answering this wake word.
                    await self.close()
        elif kind == "abort":
            if self.speaking:
                reason = "wake" if payload.get("reason") == "wake_word_detected" else "other"
                LOGGER.info("Assistant device %s: speech interrupted by device (%s)", self.device.device_id, reason)
            await self._interrupt()
        elif kind == "mcp":
            if self.mcp is not None:
                self.mcp.handle(payload.get("payload"))

    async def _take_wake_word(self, heard: str) -> None:
        """Keep the audio around the server's wake word, which the speaker detected."""
        ahead = bytes(self._ahead)
        self._ahead.clear()
        if self.device.kind != KIND_AUTOYOU:
            return
        confirm = await asyncio.to_thread(self.backend.wake_check, heard)
        if confirm:
            self._lead = ahead
            self._confirm = confirm in ("both", "text")

    async def _start_listening(self, mode: str) -> None:
        await self._interrupt()
        self.mode = mode if mode in ("auto", "manual", "realtime") else "auto"
        # After an answer the follow-up window is the owner's listening time.
        timeout = float(self.listen_seconds) + (0.0 if self.answered else 3.0)
        self._detector = audio.EndpointDetector(start_timeout=max(3.0, timeout))
        if self._lead:
            self._detector.assume_speech(grace=WAKE_PAUSE_SECONDS)
        self._ahead.clear()
        self._buffer = []
        self._buffered = 0
        self.listening = True

    def _on_audio(self, data: bytes) -> None:
        if not self.listening and (self.device.kind != KIND_AUTOYOU or self.turn_task is not None):
            return
        pcm = self._decoder.decode(protocol.opus_payload(data, self.version))
        if not pcm:
            return
        if not self.listening:
            self._ahead.extend(pcm)
            del self._ahead[:-MAX_AHEAD_BYTES]
            return
        self._buffer.append(pcm)
        self._buffered += len(pcm)
        if self.mode == "manual":
            if self._buffered >= audio.UPLINK_RATE * 2 * 30:
                self._finish_utterance()
            return
        state = self._detector.feed(pcm)
        if state == audio.EndpointDetector.WAITING:
            while self._buffered - len(self._buffer[0]) >= PREROLL_BYTES:
                self._buffered -= len(self._buffer.pop(0))
        elif state == audio.EndpointDetector.END:
            self._finish_utterance()
        elif state == audio.EndpointDetector.TIMEOUT:
            self.listening = False
            # Silence: end the conversation so the device goes back to idle.
            asyncio.ensure_future(self.close())

    def _finish_utterance(self) -> None:
        self.listening = False
        lead = self._lead
        pcm = lead + b"".join(self._buffer)
        confirm, self._lead, self._confirm = self._confirm, b"", False
        self._buffer = []
        self._buffered = 0
        self._cancel_turn()
        self.turn_task = asyncio.ensure_future(self._turn(pcm, confirm=confirm, wake_audio=lead))
        self.turn_task.add_done_callback(self._turn_done)

    def _turn_done(self, task: asyncio.Task) -> None:
        if not task.cancelled() and task.exception() is not None and not self.closed:
            LOGGER.warning("Assistant device turn failed: %r", task.exception())

    def _cancel_turn(self) -> None:
        if self.turn_task is not None and not self.turn_task.done():
            self.turn_task.cancel()
        self.turn_task = None

    async def _interrupt(self) -> None:
        was_speaking = self.speaking
        task = self.turn_task
        self._cancel_turn()
        if task is not None:
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001 - interrupted on purpose
                pass
        if was_speaking:
            self.speaking = False
            self.backend.speaking(self.device, 0)
            await self.send("tts", state="stop")

    # -- one question ----------------------------------------------------------

    async def _turn(self, pcm: bytes, *, confirm: bool = False, wake_audio: bytes = b"") -> None:
        transcript = await self.backend.transcribe(pcm)
        if confirm and not (transcript and self.backend.confirms_wake(transcript)):
            # A proper name can be missed by the speech model even when the
            # speaker detected it. Retry with the configured phrase as a
            # vocabulary hint, then still require a matching spoken prefix.
            hinted = await self.backend.transcribe(pcm, wake_hint=True)
            if hinted and self.backend.confirms_wake(hinted):
                transcript = hinted
                LOGGER.info("Assistant device %s: wake word confirmed on recognition retry", self.device.device_id)
        if confirm and wake_audio and not (transcript and self.backend.confirms_wake(transcript)):
            # A short wake clip can be recognized more accurately on its own.
            # Use the recognized word's timestamp so a question already in
            # the clip is retained instead of discarding the whole pre-roll.
            result = await self.backend.transcribe_wake_prefix(wake_audio)
            if result:
                prefix, boundary = result
                if (isinstance(boundary, int) and 0 < boundary <= len(wake_audio) and boundary % 2 == 0
                        and self.backend.confirms_wake(prefix)):
                    question = await self.backend.transcribe(pcm[boundary:])
                    transcript = (prefix + " " + question).strip()
                    LOGGER.info("Assistant device %s: wake word confirmed from recorded prefix", self.device.device_id)
        if confirm and not (transcript and self.backend.confirms_wake(transcript)):
            # The owner's setting: the words must confirm the wake word. Say nothing.
            LOGGER.info("Assistant device %s: the wake word was not confirmed", self.device.device_id)
            await self.close()
            return
        if not transcript:
            self.empty_turns += 1
            if self.mode == "manual":
                return
            if self.empty_turns >= MAX_EMPTY_TURNS:
                await self.close()
                return
            self._detector.reset()
            self.listening = True
            return
        self.empty_turns = 0
        text = self.backend.strip_wake_phrase(transcript)
        await self.send("stt", text=transcript)
        self.hub.touch(self.device.device_id)
        await self.send("llm", emotion="thinking", text="🤔")
        if not text.strip(" .,!?"):
            await self._speak("Yes?")
            return
        if protocol.is_stop_phrase(text):
            await self._speak(GOODBYE_REPLY, last=True)
            return
        keepalive = asyncio.ensure_future(self._keepalive())
        try:
            reply = await self.backend.ask(text, self.device, wake="voice" if self.woke_by_voice else "button")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - said aloud, logged here
            LOGGER.warning("Assistant device question failed: %r", exc)
            reply = ERROR_REPLY
        finally:
            keepalive.cancel()
        self.answered = True
        await self._speak(reply or "Done.", last=not self.follow_up or self.mode == "manual")

    async def _keepalive(self) -> None:
        while True:
            await asyncio.sleep(KEEPALIVE_SECONDS)
            await self.send("llm", emotion="thinking", text="🤔")

    async def _speak(self, reply: str, *, last: bool = False) -> None:
        """Say ``reply`` sentence by sentence, paced to the device's playback."""
        parts = protocol.sentences(reply) or [protocol.speakable(reply)[:200] or "Done."]
        loop = asyncio.get_running_loop()
        started: Optional[float] = None
        sent = 0
        pending = asyncio.ensure_future(self.backend.synthesize(parts[0]))
        try:
            for index, sentence in enumerate(parts):
                try:
                    pcm = await pending
                except Exception as exc:  # noqa: BLE001 - shown as text instead
                    LOGGER.warning("Assistant device speech failed: %r", exc)
                    pcm = None
                if index + 1 < len(parts):
                    pending = asyncio.ensure_future(self.backend.synthesize(parts[index + 1]))
                if not self.speaking:
                    self.speaking = True
                    await self.send("tts", state="start")
                    await self.send("llm", emotion=protocol.emotion_for(reply), text="")
                await self.send("tts", state="sentence_start", text=sentence)
                if not pcm:
                    LOGGER.warning("Assistant device %s: speech part %d/%d has no audio",
                                   self.device.device_id, index + 1, len(parts))
                    # No voice: leave the text up long enough to read.
                    await asyncio.sleep(min(6.0, 1.0 + 0.05 * len(sentence)))
                    continue
                packets = await asyncio.to_thread(audio.encode_opus_packets, pcm)
                LOGGER.info("Assistant device %s: speech part %d/%d audio_ms=%d packets=%d",
                            self.device.device_id, index + 1, len(parts),
                            round(audio.pcm_seconds(pcm, audio.DOWNLINK_RATE) * 1000), len(packets))
                # A gap while synthesizing is real silence on the device.
                now = loop.time()
                if started is None or now > started + sent * FRAME_SECONDS:
                    started = now - sent * FRAME_SECONDS
                self.backend.speaking(self.device, (started + (sent + len(packets)) * FRAME_SECONDS) - now)
                for packet in packets:
                    due = started + max(0, sent - PREBUFFER_FRAMES) * FRAME_SECONDS
                    delay = due - loop.time()
                    if delay > 0:
                        await asyncio.sleep(delay)
                    await self.send_audio(packet)
                    sent += 1
            if started is not None:
                remaining = started + sent * FRAME_SECONDS - loop.time()
                if remaining > 0:
                    await asyncio.sleep(remaining)
        finally:
            if not pending.done():
                pending.cancel()
        self.speaking = False
        self.backend.speaking(self.device, 0)
        await self.send("tts", state="stop")
        if last:
            await asyncio.sleep(0.4)
            await self.close()
        elif self.mode == "realtime":
            # A device with echo cancellation keeps streaming and does not
            # announce that it is listening again.
            self._detector = audio.EndpointDetector(start_timeout=float(self.listen_seconds))
            self._buffer, self._buffered = [], 0
            self.listening = True
