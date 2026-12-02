"""Bounded PCM SSE contract for opt-in Ming phrase streaming.

This consumes audio.cpp-hub's sentence chunks, not native token streaming.
No background producer or whole-utterance audio buffer is created.
"""
import base64
import binascii
import json
from dataclasses import dataclass

import numpy as np
import soxr

MING_PROTOCOL_HEADER = "X-AudioHub-Ming-Protocol"
MING_PROTOCOL = "phrase-lease-v1"
NATIVE_PROTOCOL = "lease-v1"
MAX_STREAM_BYTES = 12 * 1024 * 1024
MAX_EVENT_BYTES = 64 * 1024
MAX_DELTA_BYTES = 32 * 1024
MAX_CAPABILITY_BYTES = 4096


def one_header(headers, name: str) -> str:
    if hasattr(headers, "getall"):
        values = headers.getall(name, [])
    else:
        value = headers.get(name)
        values = [] if value is None else [value]
    if len(values) != 1 or not isinstance(values[0], str):
        raise ValueError("Missing or ambiguous Ming protocol header")
    return values[0]


@dataclass(frozen=True)
class PCMFormat:
    rate: int
    channels: int
    bits: int = 16


def stream_format(headers) -> PCMFormat:
    if one_header(headers, MING_PROTOCOL_HEADER) != MING_PROTOCOL:
        raise ValueError("Ming speech protocol acknowledgement missing")
    if one_header(headers, "Content-Type").split(";", 1)[0].strip().lower() != "text/event-stream":
        raise ValueError("Ming stream must be SSE")
    if one_header(headers, "X-Hub-Stream") != "sentence-chunked":
        raise ValueError("Ming stream mode is unsupported")
    values = []
    for name in ("X-Audio-Sample-Rate", "X-Audio-Channels", "X-Audio-Bits-Per-Sample"):
        value = one_header(headers, name)
        if not value.isascii() or not value.isdecimal() or len(value) > 6:
            raise ValueError("Invalid Ming PCM format")
        values.append(int(value))
    rate, channels, bits = values
    if not 8000 <= rate <= 96000 or channels not in (1, 2) or bits != 16:
        raise ValueError("Unsupported Ming PCM format")
    return PCMFormat(rate, channels, bits)


async def verify_capabilities(session, url: str, model: str) -> None:
    # An old generic hub can forward native metadata, but cannot supply both
    # acknowledgements. Do this before any synthesis POST.
    async with session.post(
        url + "/capabilities", json={"model": model},
        headers={MING_PROTOCOL_HEADER: MING_PROTOCOL}, allow_redirects=False,
    ) as response:
        if response.status != 200 or one_header(response.headers, MING_PROTOCOL_HEADER) != MING_PROTOCOL:
            raise ValueError("Ming hub cancellation capability unavailable")
        if response.content_length is not None and response.content_length > MAX_CAPABILITY_BYTES:
            raise ValueError("Ming capability response too large")
        raw = bytearray()
        async for chunk in response.content.iter_chunked(1024):
            if len(raw) + len(chunk) > MAX_CAPABILITY_BYTES:
                raise ValueError("Ming capability response too large")
            raw.extend(chunk)
        try:
            meta = json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            raise ValueError("Invalid Ming capability metadata") from exc
        if not isinstance(meta, dict) or meta.get("hub_protocol") != MING_PROTOCOL or meta.get("native_protocol") != NATIVE_PROTOCOL:
            raise ValueError("Ming capability protocol mismatch")


async def iter_pcm_sse(content, fmt: PCMFormat, limit: int = MAX_STREAM_BYTES):
    line = bytearray()
    event_data: list[str] = []
    event_bytes = wire_bytes = pcm_bytes = 0
    state = "audio"
    saw_audio = False

    def event():
        nonlocal state, pcm_bytes, saw_audio
        if not event_data:
            return None
        data = "\n".join(event_data)
        if state == "terminal":
            raise ValueError("Ming sent data after completion")
        if data == "[DONE]":
            if state != "done":
                raise ValueError("Ming terminal marker arrived before metadata")
            state = "terminal"
            return None
        if state == "done":
            raise ValueError("Ming sent audio after completion metadata")
        try:
            item = json.loads(data)
        except (ValueError, UnicodeError) as exc:
            raise ValueError("Invalid Ming SSE JSON") from exc
        if not isinstance(item, dict):
            raise ValueError("Invalid Ming SSE event")
        kind = item.get("type")
        if kind == "speech.audio.done":
            if not saw_audio:
                raise ValueError("Ming completed without audio")
            for key, expected in (("sample_rate", fmt.rate), ("channels", fmt.channels), ("bits_per_sample", fmt.bits)):
                if type(item.get(key)) is not int or item[key] != expected:
                    raise ValueError("Ming terminal format mismatch")
            if type(item.get("chunks")) is not int or not 1 <= item["chunks"] <= 2000:
                raise ValueError("Invalid Ming phrase count")
            state = "done"
            return None
        if kind != "speech.audio.delta" or not isinstance(item.get("audio"), str):
            raise ValueError("Ming stream reported an error or unsupported event")
        try:
            pcm = base64.b64decode(item["audio"], validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ValueError("Invalid Ming audio encoding") from exc
        if not pcm or len(pcm) > MAX_DELTA_BYTES or len(pcm) % (fmt.channels * 2):
            raise ValueError("Invalid Ming PCM delta")
        pcm_bytes += len(pcm)
        if pcm_bytes > limit:
            raise ValueError("Ming audio exceeds size limit")
        saw_audio = True
        return pcm

    async for chunk in content.iter_chunked(8192):
        wire_bytes += len(chunk)
        if wire_bytes > limit:
            raise ValueError("Ming SSE exceeds size limit")
        # Split only at LF. A fragmented CRLF remains in the bounded line buffer.
        for part in chunk.splitlines(keepends=True):
            line.extend(part)
            if len(line) > MAX_EVENT_BYTES:
                raise ValueError("Ming SSE line exceeds size limit")
            if not line.endswith(b"\n"):
                continue
            raw = bytes(line[:-1])
            line.clear()
            if raw.endswith(b"\r"):
                raw = raw[:-1]
            event_bytes += len(raw) + 1
            if event_bytes > MAX_EVENT_BYTES:
                raise ValueError("Ming SSE event exceeds size limit")
            try:
                text = raw.decode("utf-8", errors="strict")
            except UnicodeError as exc:
                raise ValueError("Invalid Ming SSE UTF-8") from exc
            if not text:
                pcm = event()
                event_data.clear()
                event_bytes = 0
                if pcm is not None:
                    yield pcm
            elif text.startswith(":"):
                if state == "terminal":
                    raise ValueError("Ming sent data after completion")
            elif text.startswith("data:"):
                event_data.append(text[5:].removeprefix(" "))
            else:
                raise ValueError("Unsupported Ming SSE field")
    if line or event_data or state != "terminal":
        raise ValueError("Ming stream ended before complete terminal sequence")


class PCMConverter:
    """Stateful mono conversion; only a successful stream may flush its tail."""

    def __init__(self, fmt: PCMFormat, target_rate: int = 24000):
        self.fmt = fmt
        self.target_rate = target_rate
        self.resampler = None if fmt.rate == target_rate else soxr.ResampleStream(
            fmt.rate, target_rate, 1, dtype="float32",
        )
        self.output_bytes = 0

    def convert(self, pcm: bytes, *, last: bool = False) -> bytes:
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
        if self.fmt.channels == 2:
            samples = samples.reshape(-1, 2).mean(axis=1)
        if self.resampler is not None:
            samples = self.resampler.resample_chunk(samples, last=last)
        output = np.clip(np.rint(samples), -32768, 32767).astype("<i2").tobytes()
        self.output_bytes += len(output)
        if self.output_bytes > MAX_STREAM_BYTES:
            raise ValueError("Converted Ming audio exceeds size limit")
        return output
