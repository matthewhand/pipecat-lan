"""Offline Ming TTS profile, audio and cancellation contracts."""
import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import yaml
from pipecat.frames.frames import ErrorFrame, TTSAudioRawFrame, TTSStartedFrame

import hub_tts
from hub_tts import HubWavTTSService
from test_tts_contract import FakeResponse, FakeSession, wav_fixture

ROOT = Path(__file__).resolve().parents[1]
ALIAS = "ming3-tts"
URL = "http://127.0.0.1:18083/v1"


def candidate_service(monkeypatch, response, record):
    def session(**kwargs):
        return FakeSession(response, record, **kwargs)

    monkeypatch.setattr(hub_tts.aiohttp, "ClientSession", session)
    service = HubWavTTSService(base_url=URL, model=ALIAS, voice="", instructions="")
    service.start_tts_usage_metrics = AsyncMock()
    return service


async def collect_audio(service, text, context):
    return [frame async for frame in service.run_tts(text, context)]


def test_manual_profile_has_a_separate_loopback_listener():
    services = yaml.safe_load((ROOT / "compose.ming-tts.candidate.yaml").read_text())["services"]
    assert set(services) == {"pipecat-ming-tts-candidate"}
    service = services["pipecat-ming-tts-candidate"]
    assert service["profiles"] == ["manual-ming-tts-candidate"]
    assert service["command"] == ["-t", "webrtc", "--host", "127.0.0.1", "--port", "18126"]
    assert service["network_mode"] == "host"
    assert service["restart"] == "no" and service["pull_policy"] == "never"
    assert service["read_only"] and service["cap_drop"] == ["ALL"]
    assert "container_name" not in service
    environment = service["environment"]
    assert environment["TTS_HUB_BASE_URL"] == URL and environment["TTS_MODEL"] == ALIAS
    assert environment["LITELLM_API_KEY"] == "${PIPECAT_MING_CANARY_LLM_API_KEY:?separate-owner-approval-required}"


def test_ming_alias_matches_saved_registration():
    fixture = ROOT / "tests/fixtures/ming_tts_registered_20261130.json"
    saved = json.loads(fixture.read_text())
    assert saved["name"] == ALIAS and saved["modelId"] == "ming3_tts"
    assert saved["backend"] == "vulkan"
    assert saved["task"] == "tts" and saved["mode"] == "offline"
    assert saved["model_size_bytes"] == 1742280896


def test_ming_tts_payload_and_pcm24k(monkeypatch):
    record = {}
    response = FakeResponse(wav_fixture(rate=48000, channels=2))
    service = candidate_service(monkeypatch, response, record)
    frames = asyncio.run(collect_audio(service, "Synthetic hello", "ming-fixture"))

    assert record["post_url"] == URL + "/audio/speech"
    assert record["post"]["json"] == {"model": ALIAS, "input": "Synthetic hello", "response_format": "wav"}
    assert record["post"]["allow_redirects"] is False
    assert record["session_args"]["trust_env"] is False
    assert [type(frame) for frame in frames] == [TTSStartedFrame, TTSAudioRawFrame]
    assert frames[1].sample_rate == 24000 and frames[1].num_channels == 1
    assert frames[1].audio and len(frames[1].audio) % 2 == 0
    service.start_tts_usage_metrics.assert_awaited_once()


@pytest.mark.parametrize(("data", "status"), [(b"NOT_WAV", 200), (b"", 503)])
def test_ming_reports_invalid_or_failed_response(monkeypatch, data, status):
    service = candidate_service(monkeypatch, FakeResponse(data, status=status), {})
    frames = asyncio.run(collect_audio(service, "Synthetic hello", "failed-fixture"))
    assert len(frames) == 1 and isinstance(frames[0], ErrorFrame)
    service.start_tts_usage_metrics.assert_not_awaited()


def test_ming_cancel_mid_response_releases_stream(monkeypatch):
    async def run():
        started = asyncio.Event()

        class WaitingContent:
            async def iter_chunked(self, size):
                started.set()
                await asyncio.Event().wait()
                yield b"unreachable"

        response = FakeResponse(b"")
        response.content = WaitingContent()
        service = candidate_service(monkeypatch, response, {})
        task = asyncio.create_task(collect_audio(service, "Synthetic hello", "cancel-fixture"))
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
        except TimeoutError:
            pytest.fail("The fixture never reached the HTTP response stream")
        finally:
            task.cancel()
            outcome, = await asyncio.gather(task, return_exceptions=True)

        assert isinstance(outcome, asyncio.CancelledError)
        assert response.closed
        assert not service.audio_context_available("cancel-fixture")
        service.start_tts_usage_metrics.assert_not_awaited()

    asyncio.run(run())
