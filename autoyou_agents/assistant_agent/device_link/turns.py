# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""What a spoken question needs from this server.

Everything here goes through the same code as the Assistant website and phone
wake words - speech recognition, noise filtering, the voice, the wake arbiter
and the Assistant mode chat turn - so a change to the Assistant agent or its
settings reaches devices without touching them.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import asyncio
import logging
import time
from typing import Any, Dict, Optional

from . import audio
from .registry import KIND_AUTOYOU, Device

LOGGER = logging.getLogger(__name__)

TRANSPORT = "autoyou-device"
AI_TURN_TIMEOUT_SECONDS = 240.0


class AssistantBackend:
    """The server side of one spoken question. Tests substitute this."""

    def __init__(self, server: Any) -> None:
        self.server = server
        self._arbiter_fallback: Any = None

    @staticmethod
    def _assistant_mode():
        from shared import assistant_mode as am

        return am

    @staticmethod
    def _website():
        from autoyou_agents.assistant_agent.website.backend import app as website

        return website

    def server_name(self) -> str:
        try:
            return str(self.server.get_configured_server_name() or "AutoYou")
        except Exception:
            return "AutoYou"

    def settings(self) -> Dict[str, Any]:
        am = self._assistant_mode()
        stored = am.load_settings()
        return {
            "enabled": bool(stored.get("enabled")),
            "follow_up": bool(stored.get("web_follow_up", True)),
            "listen_seconds": int(stored.get("listen_seconds") or 8),
            "wake_phrase": am.effective_phrase(stored, self.server_name()),
        }

    # -- the wake word speakers listen for ----------------------------------------

    def wake_revision(self) -> str:
        """Changes whenever the wake word a speaker should use does."""
        am = self._assistant_mode()
        return am.model_revision(am.public_status(self.server_name()))

    def wake_summary(self) -> Dict[str, Any]:
        """For the admin page: the word, and whether speakers can listen for it."""
        am = self._assistant_mode()
        status = am.public_status(self.server_name())
        revision = am.model_revision(status)
        return {"phrase": status["wake_phrase"], "revision": revision,
                "on_device": bool(revision and status["confirm"] != "text")}

    def wake_word(self) -> Dict[str, Any]:
        """The trained model, or none while the speaker should keep its built-in word."""
        from . import wake_model

        am = self._assistant_mode()
        return {"revision": self.wake_revision(),
                "model": wake_model.compact(am.device_model_payload(self.server_name()))}

    def wake_check(self, heard: str) -> str:
        """For a word the speaker detected itself: how it is confirmed.

        "voice", "text" or "both" when ``heard`` is the server's wake word with a
        trained model; "" for any other word (the speaker's built-in one).
        """
        from shared import wake_word as ww

        am = self._assistant_mode()
        stored = am.load_settings()
        phrase = am.effective_phrase(stored, self.server_name())
        if ww.normalize_phrase(heard) != ww.normalize_phrase(phrase) or am.load_model() is None:
            return ""
        return str(stored.get("confirm") or "both")

    def confirms_wake(self, transcript: str) -> bool:
        """Whether what was said starts with the wake word."""
        from shared import wake_word as ww

        return ww.match_wake_prefix(self.settings()["wake_phrase"], transcript).matched

    def warm_up(self) -> None:
        """Load speech recognition, the voice and the model before they are needed."""
        website = self._website()
        try:
            website.start_warm_up(website.assistant_status())
            website.start_ai_warm_up()
        except Exception as exc:  # noqa: BLE001 - a warm-up never fails a turn
            LOGGER.debug("Assistant device warm-up skipped: %s", exc)

    def voiced_seconds(self, pcm: bytes) -> float:
        return float(self._website().voiced_seconds(pcm))

    async def transcribe(self, pcm: bytes, *, wake_hint: bool = False) -> str:
        """What was said, or "" for silence, noise and Whisper's inventions."""
        website = self._website()
        voiced = await asyncio.to_thread(self.voiced_seconds, pcm)
        if voiced < website.MIN_VOICED_SECONDS:
            return ""
        await website.wait_for_speech_warm_up()
        mode = self._assistant_mode()
        transcriber = (mode.local_transcriber(hotwords=self.settings()["wake_phrase"], vad_filter=False)
                       if wake_hint else mode.local_transcriber())
        transcript = str(await asyncio.to_thread(transcriber, pcm) or "").strip()
        if website.is_silence_phrase(transcript, voiced):
            return ""
        return transcript

    async def transcribe_wake_prefix(self, pcm: bytes) -> Optional[tuple[str, int]]:
        """Confirm just the recorded wake and return where its speech ends."""
        website = self._website()
        if not pcm or await asyncio.to_thread(self.voiced_seconds, pcm) < website.MIN_VOICED_SECONDS:
            return None
        await website.wait_for_speech_warm_up()
        from shared.voice_messaging import transcribe_wake_prefix

        return await asyncio.to_thread(transcribe_wake_prefix, pcm, self.settings()["wake_phrase"])

    def strip_wake_phrase(self, transcript: str) -> str:
        from shared import wake_word as ww

        match = ww.match_wake_prefix(self.settings()["wake_phrase"], transcript)
        return match.remainder.strip() if match.matched else transcript

    async def ask(self, text: str, device: Device, *, wake: str) -> str:
        """Ask the Assistant agent as a wake-word turn and return its reply."""
        from rest_api import ChatRequest, process_chat_message
        from shared.chat_session_identity import bind_transport_chat_owner
        from shared.session_execution import get_session_execution_manager

        server = self.server
        identity = bind_transport_chat_owner(TRANSPORT, device.device_id)
        identity = server._resolve_conversation_identity(identity)
        metadata: Dict[str, Any] = {
            "source": "assistant_device",
            "is_transcription": True,
            "client": "autoyou-esp32" if device.kind == KIND_AUTOYOU else "xiaozhi-esp32",
            "client_display_name": device.name,
            "assistant_mode": True,
            "assistant_turn": {"text": text, "at": time.time(), "wake": wake[:16], "live_frame": False,
                               "device": device.device_id},
            "assistant_device": {"id": device.device_id, "name": device.name},
            # Reminders and scheduled messages come back to this speaker.
            "reply_target": {"transport": "speaker", "device": device.device_id},
            "canonical_owner_key": identity.owner_key,
            **server._build_conversation_metadata(identity),
        }
        request = ChatRequest(
            message=text,
            user_id=identity.canonical_user_id,
            session_id=identity.canonical_session_id,
            metadata=metadata,
        )
        port_of = getattr(server, "_get_ai_agent_api_port", None)
        port = port_of() if callable(port_of) else (server.STATE.main_server_port or server.AI_AGENT_SERVER_PORT)

        async def run() -> Any:
            return await process_chat_message(request, ai_agent_url=f"http://127.0.0.1:{port}")

        response = await asyncio.wait_for(
            get_session_execution_manager().submit_turn(
                identity, run, label="assistant-device", cancel_on_abandon=True
            ),
            AI_TURN_TIMEOUT_SECONDS,
        )
        return str(getattr(response, "response", "") or "").strip()

    async def synthesize(self, text: str) -> Optional[bytes]:
        """One stretch of speech as 24 kHz PCM, or None when the voice is unavailable."""
        result = await asyncio.to_thread(self._website().synthesize_speech, text)
        if not result:
            return None
        data, _media_type = result
        try:
            return await asyncio.to_thread(audio.audio_file_to_pcm, data, audio.DOWNLINK_RATE)
        except Exception as exc:  # noqa: BLE001 - reported on the device as text
            LOGGER.warning("Assistant device could not read the synthesized speech: %s", exc)
            return None

    # -- the wake arbiter shared with phones and pages --------------------------

    def _arbiter(self) -> Any:
        hub = getattr(getattr(self.server, "WEBRTC", None), "assistant_mode", None)
        arbiter = getattr(hub, "wake_arbiter", None)
        if arbiter is not None:
            return arbiter
        if self._arbiter_fallback is None:
            self._arbiter_fallback = self._assistant_mode().WakeArbiter()
        return self._arbiter_fallback

    def _listener(self, device: Device) -> Any:
        am = self._assistant_mode()
        key = f"esp32:{device.device_id}"
        return am.WakeListener(key=key, kind=am.LISTENER_DEVICE, device=key, place=am.HOME)

    async def claim_wake(self, device: Device) -> bool:
        """Whether this device answers the wake word it just heard."""
        try:
            arbiter = self._arbiter()
            listener = self._listener(device)
            claim = arbiter.contend(listener)
            claim = await arbiter.settle(claim, listener)
            return bool(claim.accepted)
        except Exception as exc:  # noqa: BLE001 - arbitration never silences a device
            LOGGER.debug("Assistant device wake arbitration skipped: %s", exc)
            return True

    def speaking(self, device: Device, seconds: float) -> None:
        try:
            self._arbiter().speaking(self._listener(device), seconds)
        except Exception as exc:  # noqa: BLE001
            LOGGER.debug("Assistant device speaking notice skipped: %s", exc)
