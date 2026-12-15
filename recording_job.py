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
    except asyncio.CancelledError:
        logger.warning("recording handoff cancelled before the hub accepted it")
        raise
    except (TypeError, ValueError, wave.Error):
        logger.warning("recording could not be encoded for the hub handoff")
    except (httpx.HTTPError, OSError):
        logger.warning("recording job could not reach hub")


DRAIN_TIMEOUT_S = 20.0  # matches the hub submit timeout; a viable handoff is not cut short


class SessionRecording(FrameProcessor):
    """Capture mono microphone audio only. No network I/O during voice turns."""

    def __init__(self, origin):
        super().__init__()
        self.origin = origin
        self.resampler = create_stream_resampler()
        self.pcm = bytearray()
        self.active = False
        self.finished = False
        self._warned_non_mono = False
        self._submit_task = None

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, StartFrame):
            self.active = not self.finished and len(self.pcm) < MAX_BYTES
        elif isinstance(frame, AudioBufferStopRecordingFrame):
            self.active = False
        elif isinstance(frame, (EndFrame, CancelFrame)):
            self.finish()
        elif self.active and isinstance(frame, InputAudioRawFrame) and frame.num_channels != 1:
            if not self._warned_non_mono:
                self._warned_non_mono = True
                logger.warning(
                    "recording: ignoring non-mono microphone audio ({} channels); "
                    "this session will not be transcribed", frame.num_channels)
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
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            logger.warning("recording handoff dropped: no running event loop at teardown")
            return
        task = asyncio.create_task(submit_recording(self.origin, audio))
        self._submit_task = task
        PENDING.add(task)
        task.add_done_callback(self._submit_done)

    def _submit_done(self, task):
        PENDING.discard(task)
        if self._submit_task is task:
            self._submit_task = None
        # Retrieve (and log) unexpected failures instead of leaking them to GC.
        if not task.cancelled() and task.exception() is not None:
            logger.warning("recording handoff failed unexpectedly")

    async def drain(self, timeout=DRAIN_TIMEOUT_S):
        """Await this session's own handoff at teardown.

        Scoped to this session's task only: one session's teardown must never
        wait on, or cancel, another session's in-flight submission.
        """
        task = self._submit_task
        if task is None:
            return
        _done, pending = await asyncio.wait({task}, timeout=timeout)
        if pending:
            logger.warning("recording handoff drain timed out; cancelling this session's submission")
            task.cancel()
            _done, pending = await asyncio.wait({task}, timeout=1.0)
            if pending:
                # Keep the live task in PENDING until its callback can release it.
                # Releasing the slot here would bypass the global queue bound.
                logger.warning("recording handoff is still pending after cancellation")
