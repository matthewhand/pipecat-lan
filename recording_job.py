"""Opt-in microphone recording and a bounded, nonblocking handoff to the hub."""

import asyncio
import io
import ipaddress
import os
from urllib.parse import urlsplit
import wave

import httpx
from loguru import logger
from pipecat.audio.utils import create_stream_resampler
from pipecat.frames.frames import (
    AudioBufferStopRecordingFrame,
    CancelFrame,
    EndFrame,
    InputAudioRawFrame,
    StartFrame,
)
from pipecat.processors.frame_processor import FrameProcessor


RATE = 16000
MAX_BYTES = 600 * RATE * 2
PENDING = set()


def recordings_origin():
    origin = os.getenv("PIPECAT_RECORDINGS_HUB_URL", "").strip().rstrip("/")
    if not origin:
        return None
    try:
        parts = urlsplit(origin)
        if (parts.scheme == "http" and parts.port and ipaddress.ip_address(parts.hostname).is_loopback
                and not any((parts.username, parts.password, parts.path, parts.query, parts.fragment))):
            return origin
    except (TypeError, ValueError):
        pass
    return None


async def submit_recording(origin, pcm):
    try:
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as file:
            file.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            file.writeframes(pcm)
        async with httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=2.0), trust_env=False) as client:
            response = await client.post(
                origin + "/api/recordings",
                data={"mode": "transcribe-speakers", "source": "pipecat"},
                files={"file": ("session.wav", buffer.getvalue(), "audio/wav")},
            )
            if response.status_code != 202:
                logger.warning("recording job rejected by hub (HTTP {})", response.status_code)
                return
            logger.info("recording job accepted by hub")
    except (httpx.HTTPError, OSError):
        logger.warning("recording job could not reach hub")


class SessionRecording(FrameProcessor):
    """Capture mono microphone audio only. No network I/O during voice turns."""

    def __init__(self, origin):
        super().__init__()
        self.origin = origin
        self.resampler = create_stream_resampler()
        self.pcm = bytearray()
        self.active = False
        self.finished = False

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, StartFrame):
            self.active = not self.finished and len(self.pcm) < MAX_BYTES
        elif isinstance(frame, AudioBufferStopRecordingFrame):
            self.active = False
        elif isinstance(frame, (EndFrame, CancelFrame)):
            self.finish()
        elif self.active and isinstance(frame, InputAudioRawFrame) and frame.num_channels == 1:
            audio = await self.resampler.resample(frame.audio, frame.sample_rate, RATE)
            # A disconnect can finish the session while resampling is in flight.
            if self.active:
                self.pcm.extend(audio[:MAX_BYTES - len(self.pcm)])
                # Reaching the cap stops capture. Only teardown may submit audio.
                if len(self.pcm) >= MAX_BYTES:
                    self.active = False
        await self.push_frame(frame, direction)

    def finish(self):
        if self.finished:
            return
        self.finished = True
        self.active = False
        audio, self.pcm = self.pcm, bytearray()
        if not audio:
            return
        if len(PENDING) >= 3:
            logger.warning("recording handoff queue is full")
            return
        task = asyncio.create_task(submit_recording(self.origin, audio))
        PENDING.add(task)
        task.add_done_callback(PENDING.discard)
