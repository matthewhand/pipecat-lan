"""Offline fake-HTTP/parser and real Pipecat context-queue boundary tests."""
import asyncio
import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import numpy as np
import pytest
from multidict import CIMultiDict
from pipecat.frames.frames import ErrorFrame, InterruptionFrame, TTSAudioRawFrame, TTSStartedFrame
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.tts_service import TTSService

import hub_tts
from hub_tts import HubWavTTSService
from ming_phrase_stream import (
    MING_PROTOCOL, MING_PROTOCOL_HEADER, MAX_DELTA_BYTES, MAX_EVENT_BYTES,
    PCMConverter, PCMFormat, iter_pcm_sse, stream_format,
)

PCM = b"\x01\x00\xff\xff" * 16


def headers():
    return CIMultiDict({
        MING_PROTOCOL_HEADER: MING_PROTOCOL, "Content-Type": "text/event-stream",
        "X-Hub-Stream": "sentence-chunked", "X-Audio-Sample-Rate": "24000",
        "X-Audio-Channels": "1", "X-Audio-Bits-Per-Sample": "16",
    })


def event(item, newline=b"\n"):
    return b"data: " + json.dumps(item, separators=(",", ":")).encode() + newline + newline


def delta(pcm=PCM):
    return event({"type": "speech.audio.delta", "audio": base64.b64encode(pcm).decode()})


def done(rate=24000, channels=1, bits=16):
    return event({"type": "speech.audio.done", "sample_rate": rate, "channels": channels,
                  "bits_per_sample": bits, "chunks": 1}) + b"data: [DONE]\n\n"


class Content:
    def __init__(self, data, step=7):
        self.data, self.step = data, step
        self.reads = 0

    async def iter_chunked(self, size):
        for offset in range(0, len(self.data), min(size, self.step)):
            self.reads += 1
            yield self.data[offset:offset + min(size, self.step)]


def decode(data, step=7, fmt=PCMFormat(24000, 1), limit=None):
    async def run():
        kwargs = {} if limit is None else {"limit": limit}
        return b"".join([p async for p in iter_pcm_sse(Content(data, step), fmt, **kwargs)])
    return asyncio.run(run())


@pytest.mark.parametrize("step", [1, 2, 3, 7, 31, 8192])
@pytest.mark.parametrize("crlf", [False, True])
def test_sse_arbitrary_splits_and_crlf(step, crlf):
    raw = b": bounded comment\n\n" + delta() + done()
    if crlf:
        raw = raw.replace(b"\n", b"\r\n")
    assert decode(raw, step) == PCM


@pytest.mark.parametrize("mutate", [
    lambda: delta() + done() + delta(),
    lambda: delta() + b"data: [DONE]\n\n",
    lambda: delta(),
    lambda: delta() + done()[:-1],
    lambda: delta() + done(rate=48000),
    lambda: delta() + done(channels=2),
    lambda: delta() + done(bits=24),
    lambda: done(),
    lambda: event({"type": "error", "error": {"message": "fake"}}) + done(),
    lambda: event({"type": "speech.audio.delta", "audio": "!!"}) + done(),
    lambda: event({"type": "speech.audio.delta", "audio": ""}) + done(),
    lambda: delta(b"\x00") + done(),
    lambda: delta(b"\x00\x00" * (MAX_DELTA_BYTES // 2 + 1)) + done(),
    lambda: b"data: \xff\n\n",
    lambda: b"data: {broken}\n\n",
    lambda: b"x-unknown: field\n\n",
    lambda: b":" + b"x" * MAX_EVENT_BYTES + b"\n\n",
    lambda: b"data: " + b"x" * MAX_EVENT_BYTES,
])
def test_sse_rejects_malformed_truncated_and_oversized(mutate):
    with pytest.raises(ValueError):
        decode(mutate())


def test_sse_wire_budget():
    with pytest.raises(ValueError, match="size limit"):
        decode(delta() + done(), limit=20)


@pytest.mark.parametrize("name,value", [
    (MING_PROTOCOL_HEADER, "old"), ("Content-Type", "audio/wav"),
    ("X-Hub-Stream", "native"), ("X-Audio-Sample-Rate", "7999"),
    ("X-Audio-Sample-Rate", "96001"), ("X-Audio-Sample-Rate", "2.4e4"),
    ("X-Audio-Channels", "3"), ("X-Audio-Bits-Per-Sample", "24"),
])
def test_format_headers_fail_closed(name, value):
    h = headers(); h[name] = value
    with pytest.raises(ValueError):
        stream_format(h)


def test_duplicate_format_headers_rejected():
    h = headers(); h.add("X-Audio-Channels", "1")
    with pytest.raises(ValueError):
        stream_format(h)


def test_stateful_resampling_matches_one_continuous_stream():
    samples = (np.sin(np.arange(4800) / 10) * 1000).astype("<i2")
    fmt = PCMFormat(48000, 1)
    converter = PCMConverter(fmt)
    parts = [converter.convert(samples[i:i+37].tobytes()) for i in range(0, len(samples), 37)]
    parts.append(converter.convert(b"", last=True))
    reference = PCMConverter(fmt).convert(samples.tobytes(), last=True)
    assert b"".join(parts) == reference


def test_stereo_conversion_and_empty_tail():
    pcm = np.array([[100, 300], [-100, -300]], dtype="<i2").tobytes()
    c = PCMConverter(PCMFormat(24000, 2))
    assert c.convert(pcm) == np.array([200, -200], dtype="<i2").tobytes()
    assert c.convert(b"", last=True) == b""


class Response:
    def __init__(self, data, response_headers=None, status=200, gate=None):
        self.content = Content(data)
        self.headers = response_headers or CIMultiDict()
        self.status, self.content_length = status, None
        self.gate = gate
        self.entered = asyncio.Event()
        self.closed = False

    async def __aenter__(self):
        self.entered.set()
        if self.gate:
            await self.gate.wait()
        if self.closed:
            raise aiohttp.ClientConnectionError("fake closed response")
        return self

    async def __aexit__(self, *_):
        self.closed = True

    def close(self):
        self.closed = True
        if self.gate:
            self.gate.set()


class Session:
    def __init__(self, responses, calls, **kwargs):
        self.responses, self.calls = responses, calls
        self.kwargs, self.closed = kwargs, False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        await self.close()

    async def close(self):
        self.closed = True
        for response in self.responses:
            response.close()

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.closed:
            raise RuntimeError("fake closed session")
        response = self.responses[len(self.calls) - 1]
        return response


def capability(*, legacy=False):
    h = CIMultiDict() if legacy else CIMultiDict({MING_PROTOCOL_HEADER: MING_PROTOCOL})
    return Response(json.dumps({"hub_protocol": MING_PROTOCOL, "native_protocol": "lease-v1",
                              "cancel_ack": "requested", "stream": "sentence-chunked", "archive": False}).encode(), h)


def service():
    s = HubWavTTSService(base_url="http://127.0.0.1:1/v1", model="ming3-tts",
                        voice="", ming_phrase_streaming=True)
    s.start_tts_usage_metrics = AsyncMock()
    return s


async def turn(s, key):
    s._turn_context_id = key
    await s.on_turn_context_created(key)


def test_old_hub_rejected_before_any_synthesis(monkeypatch):
    async def run():
        calls = []; session = Session([capability(legacy=True)], calls)
        monkeypatch.setattr(hub_tts.aiohttp, "ClientSession", lambda **kw: session)
        s = service(); await turn(s, "A")
        frames = [f async for f in s.run_tts("Fictional.", "A")]
        assert len(calls) == 1 and calls[0][0].endswith("/capabilities")
        assert len(frames) == 1 and isinstance(frames[0], ErrorFrame)
        assert not s.audio_context_available("A")
        assert not s._ming_runs and session.closed
    asyncio.run(run())


def test_verified_sse_request_is_private_and_incremental(monkeypatch):
    async def run():
        gate = asyncio.Event()
        class GatedContent:
            async def iter_chunked(self, size):
                yield delta()
                await gate.wait()
                yield done()
        response = Response(b"", headers()); response.content = GatedContent()
        calls = []; session = Session([capability(), response], calls)
        monkeypatch.setattr(hub_tts.aiohttp, "ClientSession", lambda **kw: session)
        s = service(); await turn(s, "A")
        generator = s.run_tts("Fictional.", "A")
        first = await asyncio.wait_for(anext(generator), 1)
        second = await asyncio.wait_for(anext(generator), 1)
        assert isinstance(first, TTSStartedFrame)
        assert isinstance(second, TTSAudioRawFrame) and second.audio == PCM
        assert not gate.is_set()  # Audio precedes the remaining phrase/EOF.
        request = calls[1][1]
        assert request["json"]["archive"] is False and request["json"]["stream_format"] == "sse"
        assert request["headers"]["X-Hub-No-Archive"] == "true"
        assert request["headers"][MING_PROTOCOL_HEADER] == MING_PROTOCOL
        assert request["allow_redirects"] is False
        gate.set()
        assert [f async for f in generator] == []
        assert session.closed and not s._ming_runs
    asyncio.run(run())


def test_speech_ack_rechecked_after_preflight(monkeypatch):
    async def run():
        h = headers(); h[MING_PROTOCOL_HEADER] = "old"
        calls = []; session = Session([capability(), Response(delta() + done(), h)], calls)
        monkeypatch.setattr(hub_tts.aiohttp, "ClientSession", lambda **kw: session)
        s = service(); await turn(s, "A")
        result = [f async for f in s.run_tts("Fictional.", "A")]
        assert len(calls) == 2
        assert len(result) == 1 and isinstance(result[0], ErrorFrame)
        assert not s.audio_context_available("A")
    asyncio.run(run())


def framework_fixture(monkeypatch, s):
    # Keep real TTS process_frame/interruption manager/append logic. No pipeline
    # or playback task is started; only scheduler bookkeeping edges are stubbed.
    monkeypatch.setattr(TTSService.__bases__[0], "process_frame", AsyncMock())
    monkeypatch.setattr(s, "_create_audio_context_task", lambda: None)
    monkeypatch.setattr(s, "_stop_audio_context_task", AsyncMock())
    monkeypatch.setattr(s, "_hold_frames_while_audio_contexts_open", AsyncMock())
    monkeypatch.setattr(s, "_release_frames_if_audio_contexts_ended", AsyncMock())


def test_actual_generator_queue_rejects_A_after_interruption_and_B_survives(monkeypatch):
    async def run():
        s = service(); framework_fixture(monkeypatch, s); await turn(s, "A")
        gate, entered = asyncio.Event(), asyncio.Event()
        saved_append = s.append_to_audio_context
        async def gated(context_id, frame):
            if context_id == "A":
                entered.set(); await gate.wait()
            await saved_append(context_id, frame)
        monkeypatch.setattr(s, "append_to_audio_context", gated)
        async def frames(key):
            yield TTSAudioRawFrame(PCM, 24000, 1, context_id=key)
        task = asyncio.create_task(s.tts_process_generator("A", frames("A")))
        await entered.wait()
        await s.process_frame(InterruptionFrame(), FrameDirection.DOWNSTREAM)
        await turn(s, "B")
        gate.set(); await task
        assert not s.audio_context_available("A")
        await s.tts_process_generator("B", frames("B"))
        assert s.audio_context_available("B")
        # Delayed old A cannot create another ticket/context.
        assert [f async for f in s.run_tts("Late A.", "A")] == []
        assert s._ming_valid("B")
    asyncio.run(run())


def test_pending_headers_cancel_closes_only_A_session(monkeypatch):
    async def run():
        gate = asyncio.Event()
        a_response = Response(delta()+done(), headers(), gate=gate)
        a_calls, b_calls = [], []
        a = Session([capability(), a_response], a_calls)
        b = Session([capability(), Response(delta()+done(), headers())], b_calls)
        sessions = iter([a, b])
        monkeypatch.setattr(hub_tts.aiohttp, "ClientSession", lambda **kw: next(sessions))
        s = service(); framework_fixture(monkeypatch, s); await turn(s, "A")
        async def collect(key):
            return [f async for f in s.run_tts("Fictional.", key)]
        task = asyncio.create_task(collect("A"))
        await a_response.entered.wait()
        await s.process_frame(InterruptionFrame(), FrameDirection.DOWNSTREAM)
        await turn(s, "B")
        result = await collect("B")
        assert await task == []
        assert a.closed and b.closed and not s._ming_runs
        assert any(isinstance(f, TTSAudioRawFrame) for f in result)
        assert not s.audio_context_available("A") and s.audio_context_available("B")
    asyncio.run(run())


def test_same_turn_sentences_reuse_epoch(monkeypatch):
    async def run():
        sessions = []
        def factory(**kw):
            session = Session([capability(), Response(delta()+done(), headers())], [], **kw)
            sessions.append(session); return session
        monkeypatch.setattr(hub_tts.aiohttp, "ClientSession", factory)
        s = service(); await turn(s, "A"); epoch = s._ming_epochs["A"]
        first = [f async for f in s.run_tts("One.", "A")]
        second = [f async for f in s.run_tts("Two.", "A")]
        assert s._ming_epochs["A"] is epoch
        assert any(isinstance(f, TTSAudioRawFrame) for f in first)
        assert any(isinstance(f, TTSAudioRawFrame) for f in second)
        assert not any(isinstance(f, TTSStartedFrame) for f in second)
    asyncio.run(run())


def test_noninterruptible_context_remains_valid(monkeypatch):
    async def run():
        s = service(); framework_fixture(monkeypatch, s); await turn(s, "A")
        s._tts_contexts["A"] = SimpleNamespace(interruptible=False, append_to_context=True)
        await s.process_frame(InterruptionFrame(), FrameDirection.DOWNSTREAM)
        assert s._ming_valid("A")
        await turn(s, "B")
        assert "A" in s._tts_contexts and s._ming_valid("A")
    asyncio.run(run())


def test_opt_in_requires_intended_model():
    with pytest.raises(ValueError):
        HubWavTTSService(base_url="http://127.0.0.1:1/v1", model="zonos3_mini",
                         voice="", ming_phrase_streaming=True)


def test_missing_epoch_never_opens_network(monkeypatch):
    async def run():
        monkeypatch.setattr(hub_tts.aiohttp, "ClientSession", lambda **kw: pytest.fail("stale context opened HTTP"))
        assert [f async for f in service().run_tts("Fictional.", "unknown")] == []
    asyncio.run(run())


@pytest.mark.parametrize("raw,extra_headers", [
    (b"{}", None),
    (b"not json", None),
    (b'{"hub_protocol":"old","native_protocol":"lease-v1"}', None),
    (b'{"hub_protocol":"phrase-lease-v1","native_protocol":"old"}', None),
    (b"x" * 4097, None),
    (b'{"hub_protocol":"phrase-lease-v1","native_protocol":"lease-v1"}',
     [(MING_PROTOCOL_HEADER, MING_PROTOCOL), (MING_PROTOCOL_HEADER, MING_PROTOCOL)]),
])
def test_bad_capability_never_synthesizes(monkeypatch, raw, extra_headers):
    async def run():
        h = CIMultiDict(extra_headers or {MING_PROTOCOL_HEADER: MING_PROTOCOL})
        calls = []; session = Session([Response(raw, h)], calls)
        monkeypatch.setattr(hub_tts.aiohttp, "ClientSession", lambda **kw: session)
        s = service(); await turn(s, "A")
        frames = [f async for f in s.run_tts("Fictional.", "A")]
        assert len(calls) == 1 and isinstance(frames[0], ErrorFrame)
        assert not s.audio_context_available("A") and not s._ming_runs
    asyncio.run(run())


def test_ming_flag_defaults_off_and_rejects_other_models(monkeypatch):
    from config import Settings
    monkeypatch.setenv("LITELLM_API_KEY", "offline-test-placeholder")
    monkeypatch.setenv("TTS_MODEL", "ming3-tts")
    monkeypatch.delenv("MING_PHRASE_STREAMING", raising=False)
    assert Settings.from_env().ming_phrase_streaming is False
    monkeypatch.setenv("MING_PHRASE_STREAMING", "true")
    assert Settings.from_env().ming_phrase_streaming is True
    monkeypatch.setenv("TTS_MODEL", "zonos3_mini")
    with pytest.raises(ValueError, match="requires"):
        Settings.from_env()


def test_metrics_await_cannot_emit_old_A_after_B_starts(monkeypatch):
    async def run():
        s = service(); framework_fixture(monkeypatch, s); await turn(s, "A")
        held, release = asyncio.Event(), asyncio.Event()
        sink = []
        async def metrics(frame):
            if frame.context_id == "A":
                held.set(); await release.wait()
        async def capture(_self, frame, direction=FrameDirection.DOWNSTREAM):
            sink.append(frame)
        monkeypatch.setattr(s, "stop_ttfb_metrics", AsyncMock())
        monkeypatch.setattr(s, "start_word_timestamps", AsyncMock())
        monkeypatch.setattr(s, "process_ttfa_metrics", metrics)
        # Preserve the provider's push guard; capture only its inherited sink.
        monkeypatch.setattr(TTSService, "push_frame", capture)
        a = TTSAudioRawFrame(PCM, 24000, 1, context_id="A")
        task = asyncio.create_task(s._push_audio_context_item(
            "A", a, SimpleNamespace(received_audio=False)))
        await held.wait()
        await s.process_frame(InterruptionFrame(), FrameDirection.DOWNSTREAM)
        await turn(s, "B")
        release.set(); await task
        assert not any(isinstance(f, TTSAudioRawFrame) and f.context_id == "A" for f in sink)
        b = TTSAudioRawFrame(PCM, 24000, 1, context_id="B")
        await s._push_audio_context_item("B", b, SimpleNamespace(received_audio=False))
        assert b in sink and s._ming_valid("B")
    asyncio.run(run())


def test_external_task_cancel_propagates_and_closes_owned_session(monkeypatch):
    async def run():
        gate = asyncio.Event()
        response = Response(delta()+done(), headers(), gate=gate)
        session = Session([capability(), response], [])
        monkeypatch.setattr(hub_tts.aiohttp, "ClientSession", lambda **kw: session)
        s = service(); await turn(s, "A")
        async def collect():
            return [f async for f in s.run_tts("Fictional.", "A")]
        task = asyncio.create_task(collect())
        await response.entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert session.closed and not s._ming_runs
        assert not s.audio_context_available("A")
    asyncio.run(run())
