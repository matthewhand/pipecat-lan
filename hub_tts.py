"""Pipecat adapter for audio.cpp-hub's WAV-returning /v1/audio/speech endpoint.

Do not assume the hub produces OpenAI PCM or honours all OpenAI voice parameters.
Only WAV PCM 16-bit is accepted. No provider failover or external URLs.
"""
import io
import wave
import time
from collections.abc import AsyncGenerator

import aiohttp
import numpy as np
import soxr
from pipecat.frames.frames import ErrorFrame, Frame, TTSAudioRawFrame, TTSStartedFrame
from pipecat.services.tts_service import TTSService
from pipecat.services.settings import TTSSettings
from loguru import logger

MAX_WAV_BYTES = 12 * 1024 * 1024

async def read_bounded_audio(content, limit: int = MAX_WAV_BYTES) -> bytes:
    # Stream through EOF: StreamReader.read(n) may return a partial body early.
    data = bytearray()
    async for chunk in content.iter_chunked(64 * 1024):
        if len(data) + len(chunk) > limit:
            raise ValueError("TTS response exceeds size limit")
        data.extend(chunk)
    return bytes(data)

def wav_to_pcm(data: bytes, target_rate: int = 24000) -> bytes:
    if len(data) > MAX_WAV_BYTES or not data.startswith(b"RIFF"):
        raise ValueError("TTS response must be bounded RIFF/WAV")
    with wave.open(io.BytesIO(data), "rb") as w:
        if w.getcomptype() != "NONE" or w.getsampwidth() != 2 or w.getnchannels() not in (1, 2):
            raise ValueError("unsupported WAV format (requires PCM 16-bit mono/stereo)")
        rate = w.getframerate()
        if not 8000 <= rate <= 96000:
            raise ValueError("invalid WAV sample rate")
        samples = w.readframes(w.getnframes())
        expected = w.getnframes() * w.getnchannels() * w.getsampwidth()
        if not samples or len(samples) != expected:
            raise ValueError("TTS returned empty or truncated WAV audio")
        pcm = np.frombuffer(samples, dtype="<i2").astype(np.float32)
        if w.getnchannels() == 2:
            pcm = pcm.reshape(-1, 2).mean(axis=1)
    if rate != target_rate:
        pcm = soxr.resample(pcm, rate, target_rate)
    return np.clip(np.rint(pcm), -32768, 32767).astype("<i2").tobytes()

class HubWavTTSService(TTSService):
    def __init__(self, *, base_url: str, model: str, voice: str, instructions: str = ""):
        if model == "qwen3-vd" and not instructions.strip():
            raise ValueError("Qwen3 VoiceDesign requires voice instructions")
        super().__init__(
            sample_rate=24000, push_start_frame=False, push_stop_frames=True,
            settings=TTSSettings(model=model, voice=voice or None, language=None),
        )
        # Pipecat sets TTSService.sample_rate on StartFrame, and it is initially 0.
        # Keep a concrete output contract even for isolated/mock service tests.
        self.output_sample_rate = 24000
        self.url = base_url.rstrip("/") + "/audio/speech"
        self.model = model
        self.voice = voice
        self.instructions = instructions

    def can_generate_metrics(self) -> bool:
        return True

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame, None]:
        if not text.strip():
            return
        if len(text) > 2000:
            yield ErrorFrame(error="TTS text too long")
            return
        payload = {"model": self.model, "input": text, "response_format": "wav"}
        if self.voice:
            payload["voice"] = self.voice
        if self.instructions:
            payload["instructions"] = self.instructions
        started = time.monotonic()
        try:
            timeout = aiohttp.ClientTimeout(total=60)
            async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as session:
                async with session.post(self.url, json=payload, allow_redirects=False) as response:
                    if response.status != 200:
                        yield ErrorFrame(error=f"Local hub TTS returned HTTP {response.status}")
                        return
                    if response.content_length is not None and response.content_length > MAX_WAV_BYTES:
                        yield ErrorFrame(error="Local hub TTS returned oversized WAV")
                        return
                    raw = await read_bounded_audio(response.content)
            pcm = wav_to_pcm(raw, self.output_sample_rate)
            await self.start_tts_usage_metrics(text)
            if not pcm:
                raise ValueError("TTS returned no output samples")
            # The hub buffers a whole WAV. Create playback only when it is ready,
            # so Pipecat cannot expire a silent context during synthesis.
            if not self.audio_context_available(context_id):
                await self.create_audio_context(context_id)
                yield TTSStartedFrame(context_id=context_id)
            yield TTSAudioRawFrame(pcm, self.output_sample_rate, 1, context_id=context_id)
            logger.info(
                "voice_tts model={} context={} text_chars={} wav_bytes={} audio_ms={:.0f} elapsed_ms={:.0f}",
                self.model, context_id, len(text), len(raw),
                len(pcm) / (self.output_sample_rate * 2) * 1000,
                (time.monotonic() - started) * 1000,
            )
        except (ValueError, wave.Error) as exc:
            logger.warning("Local hub TTS audio was rejected: {}", str(exc)[:160])
            yield ErrorFrame(error=f"Local hub TTS failed: {type(exc).__name__}")
        except (aiohttp.ClientError, TimeoutError) as exc:
            yield ErrorFrame(error=f"Local hub TTS failed: {type(exc).__name__}")
