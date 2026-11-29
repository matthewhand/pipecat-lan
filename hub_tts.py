"""Pipecat adapter for audio.cpp-hub's WAV-returning /v1/audio/speech endpoint.

Do not assume the hub produces OpenAI PCM or honours all OpenAI voice parameters.
Only WAV PCM 16-bit is accepted. No provider failover or external URLs.
"""
import asyncio
import io
import re
import wave
import time
from collections import deque
from collections.abc import AsyncGenerator

import aiohttp
import numpy as np
import soxr
from pipecat.frames.frames import ErrorFrame, Frame, TTSAudioRawFrame, TTSStartedFrame
from pipecat.services.tts_service import TTSService
from pipecat.services.settings import TTSSettings
from loguru import logger

MAX_WAV_BYTES = 12 * 1024 * 1024
SYNTHESIS_TIMEOUT_SECONDS = 60
# The deployed Mini worker caps each synthesis at 150 audio tokens.
# Keep individual utterances comfortably below the tested clipping point.
ZONOS_SEGMENT_BYTES = 120
ZONOS_CAP_GUARD_SECONDS = 9


def split_zonos_text(text: str, limit: int = ZONOS_SEGMENT_BYTES) -> list[str]:
    """Keep punctuation and whole words, preferring nearby sentence/clause breaks."""
    chunks = []
    remaining = text.strip()
    while len(remaining.encode("utf-8")) > limit:
        last_end = sentence_end = clause_end = 0
        for word in re.finditer(r"\S+", remaining):
            size = len(remaining[:word.end()].encode("utf-8"))
            if size > limit:
                break
            last_end = word.end()
            if size >= limit // 2:
                end = word.group().rstrip("\"'”’)]}")
                if end.endswith((".", "!", "?", "。", "！", "？")):
                    sentence_end = last_end
                elif end.endswith((",", ":", ";", "，", "：", "；")):
                    clause_end = last_end
        split_at = sentence_end or clause_end or last_end
        if not split_at:
            raise ValueError("ZONOS speech segment contains an overlong word")
        chunks.append(remaining[:split_at])
        remaining = remaining[split_at:].lstrip()
    if remaining:
        chunks.append(remaining)
    return chunks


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
            # Keep the context open during a slow later segment. Turn completion
            # and interruptions close it immediately, as with other HTTP services.
            stop_frame_timeout_s=SYNTHESIS_TIMEOUT_SECONDS + 1 if model == "zonos3_mini" else 3,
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
        payload = {"model": self.model, "response_format": "wav"}
        if self.voice:
            payload["voice"] = self.voice
        if self.instructions:
            payload["instructions"] = self.instructions
        started = time.monotonic()
        try:
            zonos = self.model == "zonos3_mini"
            pending = deque(split_zonos_text(text) if zonos else [text])
            pcm_bytes = wav_bytes = segments = 0
            async with (
                asyncio.timeout(SYNTHESIS_TIMEOUT_SECONDS),
                aiohttp.ClientSession(trust_env=False) as session,
            ):
                while pending:
                    chunk = pending.popleft()
                    async with session.post(
                        self.url, json=payload | {"input": chunk}, allow_redirects=False,
                    ) as response:
                        if response.status != 200:
                            yield ErrorFrame(error=f"Local hub TTS returned HTTP {response.status}")
                            return
                        if response.content_length is not None and response.content_length > MAX_WAV_BYTES:
                            yield ErrorFrame(error="Local hub TTS returned oversized WAV")
                            return
                        raw = await read_bounded_audio(response.content)
                    part = wav_to_pcm(raw, self.output_sample_rate)
                    if not part:
                        raise ValueError("TTS returned no output samples")
                    if zonos and len(part) >= ZONOS_CAP_GUARD_SECONDS * self.output_sample_rate * 2:
                        # The native WAV has no stop reason. Discard any result near
                        # the 9.4 s clipping point and retry with a smaller text budget.
                        midpoint = len(chunk.encode("utf-8")) // 2
                        longest_word = max(len(word.encode("utf-8")) for word in chunk.split())
                        smaller = split_zonos_text(chunk, max(midpoint, longest_word))
                        if len(smaller) < 2:
                            raise ValueError("ZONOS segment reached the cap and has no safe split point")
                        pending.extendleft(reversed(smaller))
                        continue
                    if pcm_bytes + len(part) > MAX_WAV_BYTES:
                        raise ValueError("Combined TTS audio exceeds size limit")
                    if segments == 0:
                        await self.start_tts_usage_metrics(text)
                        # Wait until the first validated WAV before opening playback.
                        if not self.audio_context_available(context_id):
                            await self.create_audio_context(context_id)
                            yield TTSStartedFrame(context_id=context_id)
                    pcm_bytes += len(part)
                    wav_bytes += len(raw)
                    segments += 1
                    # Pipecat's audio context plays each frame while this
                    # generator fetches the next piece. No detached producer
                    # survives cancellation of the current synthesis.
                    yield TTSAudioRawFrame(part, self.output_sample_rate, 1, context_id=context_id)
            logger.info(
                "voice_tts model={} context={} text_chars={} wav_bytes={} segments={} audio_ms={:.0f} elapsed_ms={:.0f}",
                self.model, context_id, len(text), wav_bytes, segments,
                pcm_bytes / (self.output_sample_rate * 2) * 1000,
                (time.monotonic() - started) * 1000,
            )
        except (ValueError, EOFError, wave.Error) as exc:
            logger.warning("Local hub TTS audio was rejected: {}", str(exc)[:160])
            yield ErrorFrame(error=f"Local hub TTS failed: {type(exc).__name__}")
        except (aiohttp.ClientError, TimeoutError) as exc:
            yield ErrorFrame(error=f"Local hub TTS failed: {type(exc).__name__}")
