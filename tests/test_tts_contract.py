"""No-network contract tests for Pipecat to audio.cpp VoiceDesign bridge."""
import asyncio
import io
import wave
from unittest.mock import AsyncMock

import numpy as np
import pytest
from pipecat.frames.frames import ErrorFrame, TTSAudioRawFrame, TTSStartedFrame
import hub_tts
from hub_tts import HubWavTTSService


def wav_fixture(rate=48000, channels=1):
    stream = io.BytesIO()
    data = np.array([0, 125, -125, 2400, -2400, 0], dtype="<i2")
    if channels == 2:
        data = np.repeat(data[:, None], 2, axis=1).reshape(-1)
    with wave.open(stream, "wb") as w:
        w.setframerate(rate)
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.writeframes(data.tobytes())
    return stream.getvalue()


class FakeContent:
    def __init__(self, data):
        self._data = data
    async def read(self, limit):
        return self._data[:limit]
    async def iter_chunked(self, size):
        step = min(size, 7)
        for start in range(0, len(self._data), step):
            yield self._data[start:start + step]


class FakeResponse:
    def __init__(self, data, status=200, content_length=None):
        self.content = FakeContent(data)
        self.content_length = len(data) if content_length is None else content_length
        self.status = status
        self.closed = False
    async def __aenter__(self):
        return self
    async def __aexit__(self, *_):
        self.closed = True
        return False


class FakeSession:
    def __init__(self, response, record, **kwargs):
        self.response = response
        self.record = record
        self.record["session_args"] = kwargs
    async def __aenter__(self):
        return self
    async def __aexit__(self, *_):
        return False
    def post(self, url, **kwargs):
        self.record["post_url"] = url
        self.record["post"] = kwargs
        return self.response


def fake_test(monkeypatch, data, *, status=200, content_length=None, voice="", instructions="A gentle narrator", text="Fictional hello"):
    record = {}
    response = FakeResponse(data, status=status, content_length=content_length)
    monkeypatch.setattr(
        hub_tts.aiohttp,
        "ClientSession",
        lambda **kwargs: FakeSession(response, record, **kwargs)
    )
    svc = HubWavTTSService(
        base_url="http://127.0.0.1:18081/v1",
        model="qwen3-vd",
        voice=voice,
        instructions=instructions,
    )
    svc.start_tts_usage_metrics = AsyncMock()
    async def collect():
        return [f async for f in svc.run_tts(text, "fictional-turn")]
    result = asyncio.run(collect())
    return result, record, svc


def test_voice_design_request_and_pcm(monkeypatch):
    result, call, svc = fake_test(monkeypatch, wav_fixture(rate=48000))
    assert call["post_url"] == "http://127.0.0.1:18081/v1/audio/speech"
    assert call["post"]["json"] == {
        "model": "qwen3-vd",
        "input": "Fictional hello",
        "response_format": "wav",
        "instructions": "A gentle narrator",
    }
    assert call["post"]["allow_redirects"] is False
    assert call["session_args"]["trust_env"] is False
    assert len(result) == 2
    assert isinstance(result[0], TTSStartedFrame)
    assert isinstance(result[1], TTSAudioRawFrame)
    assert result[1].sample_rate == 24000
    assert result[1].num_channels == 1
    assert len(result[1].audio) > 0
    assert svc._settings.given_fields() == {"model": "qwen3-vd", "voice": None, "language": None}
    svc.start_tts_usage_metrics.assert_awaited_once_with("Fictional hello")


def test_tts_response_reads_full_chunked_body(monkeypatch):
    fixture = wav_fixture(rate=24000)
    result, _, _ = fake_test(monkeypatch, fixture)
    assert len(result) == 2 and isinstance(result[1], TTSAudioRawFrame)
    assert len(result[1].audio) == 12


def test_stereo_wav_to_pcm(monkeypatch):
    result, _, _ = fake_test(monkeypatch, wav_fixture(rate=24000, channels=2))
    assert len(result)==2 and isinstance(result[1],TTSAudioRawFrame)
    assert result[1].sample_rate==24000 and result[1].num_channels==1


def test_optional_voice_field(monkeypatch):
    result, call, _= fake_test(monkeypatch, wav_fixture(rate=24000),voice="nondefault")
    assert len(result)==2
    assert call["post"]["json"]["voice"]=="nondefault"


def test_missing_voice_design_instruction_fails_closed(monkeypatch):
    with pytest.raises(ValueError, match="requires voice instructions"):
        fake_test(monkeypatch, wav_fixture(rate=24000), instructions="")


@pytest.mark.parametrize("status", [401, 422, 500, 503])
def test_upstream_http_error_is_not_swallowed(monkeypatch,status):
    result, _, svc = fake_test(monkeypatch,b"",status=status)
    assert len(result)==1 and isinstance(result[0],ErrorFrame)
    svc.start_tts_usage_metrics.assert_not_awaited()


def test_invalid_audio_is_reported(monkeypatch):
    result, _, svc = fake_test(monkeypatch,b"FICTIONAL_BAD_AUDIO")
    assert len(result)==1 and isinstance(result[0],ErrorFrame)
    svc.start_tts_usage_metrics.assert_not_awaited()


def test_oversized_audio_rejected_before_read(monkeypatch):
    result, _, svc = fake_test(
        monkeypatch, b"",
        content_length=hub_tts.MAX_WAV_BYTES + 1,
    )
    assert len(result)==1 and isinstance(result[0],ErrorFrame)
    svc.start_tts_usage_metrics.assert_not_awaited()


def test_overlong_text_not_sent(monkeypatch):
    result, record, _ = fake_test(monkeypatch,b"",text="x"*2001)
    assert len(result)==1 and isinstance(result[0],ErrorFrame)
    assert "post_url" not in record


def test_empty_wav_is_an_explicit_error(monkeypatch):
    data = io.BytesIO()
    with wave.open(data, "wb") as w:
        w.setframerate(24000)
        w.setnchannels(1)
        w.setsampwidth(2)
        w.writeframes(b"")
    frames, _, _ = fake_test(monkeypatch, data.getvalue())
    assert len(frames) == 1 and isinstance(frames[0], ErrorFrame)


def test_buffered_audio_does_not_open_context_before_wav_is_ready(monkeypatch):
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        class DelayedContent(FakeContent):
            async def iter_chunked(self, size):
                entered.set()
                await release.wait()
                async for chunk in super().iter_chunked(size):
                    yield chunk
        fixture = wav_fixture(rate=24000)
        response = FakeResponse(fixture)
        response.content = DelayedContent(fixture)
        monkeypatch.setattr(hub_tts.aiohttp, "ClientSession",
                            lambda **kwargs: FakeSession(response, {}, **kwargs))
        svc = HubWavTTSService(base_url="http://127.0.0.1:18081/v1",
                              model="qwen3-vd", voice="", instructions="A gentle narrator")
        context_id = "delayed-fictional-turn"
        await svc._start_audio_context(context_id)
        async def collect():
            return [frame async for frame in svc.run_tts("Fictional hello", context_id)]
        task = asyncio.create_task(collect())
        await asyncio.wait_for(entered.wait(), 2)
        opened_before_audio = svc.audio_context_available(context_id)
        release.set()
        frames = await asyncio.wait_for(task, 2)
        assert not opened_before_audio
        assert svc.audio_context_available(context_id)
        assert isinstance(frames[0], TTSStartedFrame)
        assert frames[0].context_id == context_id
        assert any(isinstance(frame, TTSAudioRawFrame) for frame in frames)
    asyncio.run(scenario())


@pytest.mark.parametrize("data", [b"RIFF", wav_fixture(rate=24000)[:-2]])
def test_truncated_wav_is_an_explicit_error(monkeypatch, data):
    result, _, svc = fake_test(monkeypatch, data)
    assert len(result) == 1 and isinstance(result[0], ErrorFrame)
    assert not svc.audio_context_available("fictional-turn")


@pytest.mark.parametrize("late_body", [False, True], ids=["cooperative", "late-wav"])
def test_cancel_during_buffered_synthesis_does_not_create_late_audio(monkeypatch, late_body):
    async def scenario():
        entered = asyncio.Event()
        class WaitingContent:
            async def iter_chunked(self, size):
                entered.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    if not late_body:
                        raise
                    # A provider can finish a buffered read as the caller hangs up.
                    yield wav_fixture()
        response = FakeResponse(b"")
        response.content = WaitingContent()
        monkeypatch.setattr(hub_tts.aiohttp, "ClientSession",
                            lambda **kwargs: FakeSession(response, {}, **kwargs))
        svc = HubWavTTSService(base_url="http://127.0.0.1:18081/v1",
                              model="qwen3-vd", voice="", instructions="A gentle narrator")
        async def collect():
            return [frame async for frame in svc.run_tts("Fictional hello", "cancelled-turn")]
        task = asyncio.create_task(collect())
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not svc.audio_context_available("cancelled-turn")
        assert response.closed
    asyncio.run(scenario())


def test_zonos_split_keeps_words_utf8_and_punctuation():
    text = (
        "Meet Dr. Rivera by the north gate at 9.30 a.m. on Thursday, then take the blue box to the café. "
        'The label says “déjà vu,” and the phone code is 007.'
    )
    pieces = hub_tts.split_zonos_text(text)
    assert len(pieces) > 1
    assert " ".join(pieces) == text
    assert all(len(piece.encode()) <= hub_tts.ZONOS_SEGMENT_BYTES for piece in pieces)


@pytest.mark.parametrize("fail_second", [False, True])
def test_zonos_streams_ordered_wavs_and_reports_later_errors(monkeypatch, fail_second):
    text = (
        "I checked the front door, turned off the kitchen light, and left the porch lamp on for the delivery driver. "
        "Please bring the envelope inside before it rains."
    )
    pieces = hub_tts.split_zonos_text(text)
    requests = []
    fixture = wav_fixture(rate=24000)

    class SegmentSession(FakeSession):
        def post(self, url, **kwargs):
            requests.append(kwargs["json"])
            status = 503 if fail_second and len(requests) == 2 else 200
            return FakeResponse(fixture, status=status)

    monkeypatch.setattr(hub_tts.aiohttp, "ClientSession",
                        lambda **kwargs: SegmentSession(None, {}, **kwargs))
    svc = HubWavTTSService(base_url="http://127.0.0.1:18086/v1",
                          model="zonos3_mini", voice="american_demo")
    svc.start_tts_usage_metrics = AsyncMock()

    async def collect():
        return [f async for f in svc.run_tts(text, "long-turn")]

    frames = asyncio.run(collect())
    assert len(pieces) == 2
    assert [request["input"] for request in requests] == pieces
    assert all(request["voice"] == "american_demo" for request in requests)
    assert len(frames) == 3
    assert isinstance(frames[0], TTSStartedFrame)
    assert isinstance(frames[1], TTSAudioRawFrame)
    assert frames[1].audio == hub_tts.wav_to_pcm(fixture)
    if fail_second:
        assert isinstance(frames[2], ErrorFrame)
    else:
        assert isinstance(frames[2], TTSAudioRawFrame)
        assert frames[2].audio == hub_tts.wav_to_pcm(fixture)
    svc.start_tts_usage_metrics.assert_awaited_once_with(text)


def test_zonos_retries_near_native_cap_with_shorter_segments(monkeypatch):
    text = "Check the side gate before leaving, then put the keys in the blue bowl."
    requests = []
    fixture = wav_fixture(rate=24000)
    near_cap = io.BytesIO()
    with wave.open(near_cap, "wb") as wav:
        wav.setparams((1, 2, 24000, 0, "NONE", ""))
        wav.writeframes(b"\x01\x00" * 24000 * hub_tts.ZONOS_CAP_GUARD_SECONDS)

    class SegmentSession(FakeSession):
        def post(self, url, **kwargs):
            requests.append(kwargs["json"]["input"])
            data = near_cap.getvalue() if len(requests) == 1 else fixture
            return FakeResponse(data)

    monkeypatch.setattr(hub_tts.aiohttp, "ClientSession",
                        lambda **kwargs: SegmentSession(None, {}, **kwargs))
    svc = HubWavTTSService(base_url="http://127.0.0.1:18086/v1",
                          model="zonos3_mini", voice="american_demo")
    svc.start_tts_usage_metrics = AsyncMock()

    async def collect():
        return [f async for f in svc.run_tts(text, "cap-turn")]

    frames = asyncio.run(collect())
    assert requests[0] == text
    assert len(requests) > 2
    assert " ".join(requests[1:]) == text
    assert isinstance(frames[0], TTSStartedFrame)
    assert len(frames) == len(requests)
    assert all(isinstance(frame, TTSAudioRawFrame) for frame in frames[1:])
    assert all(frame.audio == hub_tts.wav_to_pcm(fixture) for frame in frames[1:])


def test_zonos_starts_before_next_wav_and_cancels_its_request(monkeypatch):
    async def scenario():
        second_started = asyncio.Event()
        first_audio = asyncio.Event()
        requests = []
        audio = wav_fixture(rate=24000)
        responses = []

        class WaitingContent:
            async def iter_chunked(self, size):
                assert first_audio.is_set()
                second_started.set()
                await asyncio.Event().wait()
                yield b"unreachable"

        class SegmentSession(FakeSession):
            def post(self, url, **kwargs):
                requests.append(kwargs["json"]["input"])
                response = FakeResponse(audio)
                if len(requests) == 2:
                    response.content = WaitingContent()
                responses.append(response)
                return response

        monkeypatch.setattr(
            hub_tts.aiohttp, "ClientSession",
            lambda **kwargs: SegmentSession(None, {}, **kwargs),
        )
        svc = HubWavTTSService(
            base_url="http://127.0.0.1:18086/v1",
            model="zonos3_mini", voice="american_demo",
        )
        text = (
            "I found the garden notebook beside the blue chair, and the contact number is written on the first page. "
            "Please take the notebook with you, close the garden door quietly, and wait beside the open window. "
            "Before you leave, switch off the lamp and check that the cat is inside the house."
        )
        assert len(hub_tts.split_zonos_text(text)) == 3
        heard = []

        async def collect():
            async for frame in svc.run_tts(text, "interrupted-turn"):
                heard.append(frame)
                if isinstance(frame, TTSAudioRawFrame):
                    first_audio.set()

        task = asyncio.create_task(collect())
        await asyncio.wait_for(second_started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(requests) == 2
        assert all(response.closed for response in responses)
        assert [type(frame) for frame in heard] == [TTSStartedFrame, TTSAudioRawFrame]
        assert svc._stop_frame_timeout_s > hub_tts.SYNTHESIS_TIMEOUT_SECONDS

    asyncio.run(scenario())
