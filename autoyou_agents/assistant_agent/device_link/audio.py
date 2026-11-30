# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Device audio: Opus both ways, and finding where a spoken question ends.

Devices send 16 kHz mono Opus and play 24 kHz mono Opus, 60 ms per packet
(XiaoZhi framing). PyAV's libopus does the coding; AutoYou already ships it.
"""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import io
from collections import deque
from typing import Iterable, List

import numpy as np

UPLINK_RATE = 16000
DOWNLINK_RATE = 24000
FRAME_MS = 60
DOWNLINK_FRAME_SAMPLES = DOWNLINK_RATE * FRAME_MS // 1000
# An Opus packet from a device is a few hundred bytes; anything far larger is not one.
MAX_OPUS_PACKET_BYTES = 4000


class OpusDecoder:
    """Device packets to 16 kHz mono 16-bit PCM."""

    def __init__(self, rate: int = UPLINK_RATE) -> None:
        import av

        self._av = av
        self._ctx = av.CodecContext.create("libopus", "r")
        self._ctx.sample_rate = 48000
        self._ctx.layout = "mono"
        self._resampler = av.AudioResampler(format="s16", layout="mono", rate=rate)

    def decode(self, packet: bytes) -> bytes:
        if not packet or len(packet) > MAX_OPUS_PACKET_BYTES:
            return b""
        try:
            frames = self._ctx.decode(self._av.Packet(packet))
        except self._av.FFmpegError:
            return b""  # one damaged packet never ends a conversation
        out = []
        for frame in frames:
            frame.pts = None
            for converted in self._resampler.resample(frame):
                out.append(converted.to_ndarray().tobytes())
        return b"".join(out)


class OpusEncoder:
    """16-bit mono PCM to 60 ms Opus packets for the device speaker."""

    def __init__(self, rate: int = DOWNLINK_RATE, bit_rate: int = 32000) -> None:
        import av

        self._av = av
        self.rate = rate
        self.frame_samples = rate * FRAME_MS // 1000
        self._ctx = av.CodecContext.create("libopus", "w")
        self._ctx.sample_rate = rate
        self._ctx.layout = "mono"
        self._ctx.format = "s16"
        self._ctx.bit_rate = bit_rate
        self._ctx.options = {"frame_duration": str(FRAME_MS), "application": "voip"}
        self._pending = b""
        self._pts = 0

    def _encode_frame(self, chunk: bytes) -> List[bytes]:
        samples = np.frombuffer(chunk, dtype=np.int16).reshape(1, -1)
        frame = self._av.AudioFrame.from_ndarray(samples, format="s16", layout="mono")
        frame.sample_rate = self.rate
        frame.pts = self._pts
        self._pts += samples.shape[1]
        return [bytes(packet) for packet in self._ctx.encode(frame)]

    def encode(self, pcm: bytes) -> List[bytes]:
        """Packets for every whole frame; a remainder waits for more audio."""
        data = self._pending + pcm
        size = self.frame_samples * 2
        packets: List[bytes] = []
        offset = 0
        while offset + size <= len(data):
            packets.extend(self._encode_frame(data[offset:offset + size]))
            offset += size
        self._pending = data[offset:]
        return packets

    def flush(self) -> List[bytes]:
        """The rest, padded to a whole frame, and what the encoder still holds."""
        packets: List[bytes] = []
        if self._pending:
            size = self.frame_samples * 2
            packets.extend(self._encode_frame(self._pending.ljust(size, b"\0")))
            self._pending = b""
        try:
            packets.extend(bytes(packet) for packet in self._ctx.encode(None))
        except self._av.FFmpegError:
            pass
        return packets


def encode_opus_packets(pcm: bytes, rate: int = DOWNLINK_RATE) -> List[bytes]:
    encoder = OpusEncoder(rate)
    return encoder.encode(pcm) + encoder.flush()


def audio_file_to_pcm(data: bytes, rate: int) -> bytes:
    """Any audio file PyAV can read (the voice's WAV or AIFF) as 16-bit mono PCM."""
    import av

    out = []
    with av.open(io.BytesIO(data)) as source:
        resampler = av.AudioResampler(format="s16", layout="mono", rate=rate)
        for frame in source.decode(audio=0):
            frame.pts = None
            for converted in resampler.resample(frame):
                out.append(converted.to_ndarray().tobytes())
        for converted in resampler.resample(None):
            out.append(converted.to_ndarray().tobytes())
    return b"".join(out)


def pcm_to_ogg_opus(pcm: bytes, rate: int = DOWNLINK_RATE) -> bytes:
    """An Ogg Opus file for the device's announcement player."""
    import av

    buffer = io.BytesIO()
    with av.open(buffer, mode="w", format="ogg") as target:
        stream = target.add_stream("libopus", rate=rate)
        stream.layout = "mono"
        stream.options = {"frame_duration": str(FRAME_MS), "application": "voip"}
        size = rate * FRAME_MS // 1000 * 2
        pts = 0
        for offset in range(0, len(pcm), size):
            chunk = pcm[offset:offset + size].ljust(size, b"\0")
            frame = av.AudioFrame.from_ndarray(
                np.frombuffer(chunk, dtype=np.int16).reshape(1, -1), format="s16", layout="mono"
            )
            frame.sample_rate = rate
            frame.pts = pts
            pts += frame.samples
            for packet in stream.encode(frame):
                target.mux(packet)
        for packet in stream.encode(None):
            target.mux(packet)
    return buffer.getvalue()


def pcm_seconds(pcm: bytes, rate: int) -> float:
    return len(pcm) / (2.0 * rate)


class EndpointDetector:
    """Finds the end of a spoken question in a live stream.

    Speech is audio clearly above a slowly adapting noise floor. A question ends
    after ``silence_end`` seconds of quiet following speech, or at
    ``max_seconds``; ``timeout`` means nobody spoke within ``start_timeout``.
    """

    WAITING = "waiting"
    SPEECH = "speech"
    END = "end"
    TIMEOUT = "timeout"

    _SUBFRAME = UPLINK_RATE // 50  # 20 ms

    def __init__(
        self,
        *,
        silence_end: float = 0.9,
        min_speech: float = 0.12,
        max_seconds: float = 30.0,
        start_timeout: float = 10.0,
        margin_db: float = 10.0,
        min_level_dbfs: float = -48.0,
    ) -> None:
        self.silence_end = silence_end
        self.min_speech_frames = max(1, int(round(min_speech / 0.02)))
        self.max_seconds = max_seconds
        self.start_timeout = start_timeout
        self.margin_db = margin_db
        self.min_level_dbfs = min_level_dbfs
        self.reset()

    def reset(self) -> None:
        self._rest = np.zeros(0, dtype=np.int16)
        self._recent: deque = deque(maxlen=10)
        self._floor = -55.0
        self.elapsed = 0.0
        self.speaking = False
        self._silence = 0.0
        self._grace = 0.0
        self.state = self.WAITING

    @staticmethod
    def level_dbfs(samples: np.ndarray) -> float:
        if samples.size == 0:
            return -120.0
        rms = float(np.sqrt(np.mean(np.square(samples.astype(np.float64) / 32768.0))))
        return 20.0 * np.log10(max(rms, 1e-6))

    def _speech_frame(self, level: float) -> bool:
        if level < self._floor:
            self._floor = 0.5 * self._floor + 0.5 * level  # quieter room: follow quickly
        else:
            # Louder room: creep up (about 2 dB a second), so speech itself
            # never becomes the floor within one question.
            self._floor += min(0.04, level - self._floor)
        return level > max(self._floor + self.margin_db, self.min_level_dbfs)

    def assume_speech(self, grace: float = 0.0) -> None:
        """Speech already began (the wake word was heard before this stream).

        Quiet is counted only after ``grace`` seconds, so a pause after the wake
        word does not end the question.
        """
        self.speaking = True
        self.state = self.SPEECH
        self._silence = 0.0
        self._grace = grace

    def feed(self, pcm: bytes) -> str:
        if self.state in (self.END, self.TIMEOUT):
            return self.state
        samples = np.concatenate([self._rest, np.frombuffer(pcm, dtype=np.int16)])
        count = samples.size // self._SUBFRAME
        for index in range(count):
            frame = samples[index * self._SUBFRAME:(index + 1) * self._SUBFRAME]
            speech = self._speech_frame(self.level_dbfs(frame))
            self.elapsed += 0.02
            self._recent.append(speech)
            if not self.speaking:
                if sum(self._recent) >= self.min_speech_frames:
                    self.speaking = True
                    self._silence = 0.0
                    self.state = self.SPEECH
                elif self.elapsed >= self.start_timeout:
                    self.state = self.TIMEOUT
                    break
            else:
                self._silence = 0.0 if speech or self.elapsed <= self._grace else self._silence + 0.02
                if self._silence >= self.silence_end - 1e-9:
                    self.state = self.END
                    break
            if self.elapsed >= self.max_seconds:
                self.state = self.END if self.speaking else self.TIMEOUT
                break
        self._rest = samples[count * self._SUBFRAME:].copy()
        return self.state


def concat(parts: Iterable[bytes]) -> bytes:
    return b"".join(parts)
