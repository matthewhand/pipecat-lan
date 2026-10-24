"""Pipecat -> Faster-Whisper field contract; mocked only, zero network."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from pipecat.services.openai.stt import OpenAISTTService


def test_openai_stt_uses_only_supported_faster_whisper_fields():
    service=OpenAISTTService(
        api_key="fictional-local-only",
        base_url="http://127.0.0.1:9002/v1",
        settings=OpenAISTTService.Settings(model="whisper-1"),
    )
    mocked=AsyncMock(return_value=SimpleNamespace(text="fictional text"))
    service._client.audio.transcriptions.create=mocked
    result=asyncio.run(service._transcribe(b"fictional-audio-bytes"))
    assert result.text=="fictional text"
    mocked.assert_awaited_once()
    kwargs=mocked.await_args.kwargs
    assert set(kwargs) == {"file", "model", "language"}
    assert kwargs["file"] == ("audio.wav", b"fictional-audio-bytes", "audio/wav")
    assert kwargs["model"]=="whisper-1"
    assert kwargs["language"]=="en"
