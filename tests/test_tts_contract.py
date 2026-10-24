"""No-network contract tests for Pipecat to audio.cpp VoiceDesign bridge."""
import asyncio
import io
import wave
from unittest.mock import AsyncMock

import numpy as np
import pytest
from pipecat.frames.frames import ErrorFrame, TTSAudioRawFrame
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
    async def __aenter__(self):
        return self
    async def __aexit__(self, *_):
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
    assert len(result) == 1
    assert isinstance(result[0], TTSAudioRawFrame)
    assert result[0].sample_rate == 24000
    assert result[0].num_channels == 1
    assert len(result[0].audio) > 0
    assert svc._settings.given_fields() == {"model": "qwen3-vd", "voice": None, "language": None}
    svc.start_tts_usage_metrics.assert_awaited_once_with("Fictional hello")


def test_tts_response_reads_full_chunked_body(monkeypatch):
    fixture = wav_fixture(rate=24000)
    result, _, _ = fake_test(monkeypatch, fixture)
    assert len(result) == 1 and isinstance(result[0], TTSAudioRawFrame)
    assert len(result[0].audio) == 12


def test_stereo_wav_to_pcm(monkeypatch):
    result, _, _ = fake_test(monkeypatch, wav_fixture(rate=24000, channels=2))
    assert len(result)==1 and isinstance(result[0],TTSAudioRawFrame)
    assert result[0].sample_rate==24000 and result[0].num_channels==1


def test_optional_voice_field(monkeypatch):
    result, call, _= fake_test(monkeypatch, wav_fixture(rate=24000),voice="nondefault")
    assert len(result)==1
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
