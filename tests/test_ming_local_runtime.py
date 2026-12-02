"""Offline local dependency, health separation and profile contracts."""
import asyncio
from pathlib import Path
from types import SimpleNamespace

import importlib
import pytest
from openai import APIStatusError, DefaultAsyncHttpxClient

from config import Settings, loopback_api_url
import healthcheck
from local_clients import LocalOpenAISTTService, local_http_client
from owner_access import OwnerGateSettings
from voice_policy import GuardedVoiceLLMService

# OpenAI's pinned SDK selects httpx2 here; use its exact HTTP family for
# in-memory transport responses rather than mixing incompatible stream types.
httpx = importlib.import_module(next(
    cls.__module__.split(".")[0] for cls in DefaultAsyncHttpxClient.__mro__
    if cls.__module__.split(".")[0] in ("httpx", "httpx2")
))


def direct_env(monkeypatch):
    for name, value in {
        "LLM_DIRECT_LOCAL": "1", "LITELLM_BASE_URL": "http://127.0.0.1:1234/v1",
        "LITELLM_MODEL": "qwen3.8-27b-pi-adapted", "TTS_MODEL": "ming3-tts",
        "MING_PHRASE_STREAMING": "1", "STT_BASE_URL": "http://127.0.0.1:19001/v1",
        "TTS_HUB_BASE_URL": "http://127.0.0.1:19110/v1",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("LITELLM_API_KEY", raising=False)


def test_explicit_direct_local_mode_uses_nonsecret_sentinel(monkeypatch):
    direct_env(monkeypatch)
    cfg = Settings.from_env()
    assert cfg.llm_direct_local and cfg.llm_key == "local-no-auth"
    assert cfg.llm_url == "http://127.0.0.1:1234/v1"
    assert cfg.llm_model == "qwen3.8-27b-pi-adapted"


@pytest.mark.parametrize("url", ["https://127.0.0.1:1234/v1", "http://localhost:1234/v1",
    "http://10.0.0.30:1234/v1", "http://198.51.100.7:1234/v1",
    "http://127.0.0.1:1234/v1?key=fixture", "http://x:y@127.0.0.1:1234/v1",
    "http://127.0.0.1:1234/other"])
def test_direct_local_rejects_remote_or_ambiguous_api_roots(url):
    with pytest.raises(ValueError):
        loopback_api_url(url, "fixture")


@pytest.mark.parametrize("name", ["LITELLM_BASE_URL", "STT_BASE_URL", "TTS_HUB_BASE_URL"])
def test_every_direct_local_dependency_is_loopback(monkeypatch, name):
    direct_env(monkeypatch)
    monkeypatch.setenv(name, "http://10.0.0.30:1234/v1")
    with pytest.raises(ValueError):
        Settings.from_env()


def test_ming_live_cannot_disable_streaming_or_direct_local(monkeypatch):
    direct_env(monkeypatch)
    monkeypatch.setenv("PIPECAT_MING_LIVE", "1")
    monkeypatch.setenv("MING_PHRASE_STREAMING", "0")
    with pytest.raises(ValueError):
        Settings.from_env()
    monkeypatch.setenv("MING_PHRASE_STREAMING", "1")
    monkeypatch.setenv("LLM_DIRECT_LOCAL", "0")
    monkeypatch.setenv("LITELLM_API_KEY", "fictional-key")
    with pytest.raises(ValueError):
        Settings.from_env()


@pytest.mark.parametrize("body,has_vision", [
    ({"tools":[{"type":"function","function":{"name":"move_robot"}}]}, False),
    ({"tools":[{"type":"function","function":{"name":"home_automation"}}]}, False),
    ({"tools":[{"unexpected":"invalid-but-requested-tool"}]}, False),
    ({}, True),
])
def test_ming_live_rejects_tools_before_pipeline_creation(monkeypatch, body, has_vision):
    from bot import setup_voice_session
    from voice_policy import VoiceTurnRejected
    direct_env(monkeypatch)
    monkeypatch.setenv("PIPECAT_MING_LIVE", "1")
    with pytest.raises(VoiceTurnRejected):
        setup_voice_session(Settings.from_env(), body, has_vision=has_vision)


def test_ming_live_has_no_tools_or_cloud_gateway_instruction(monkeypatch):
    from bot import setup_voice_session
    direct_env(monkeypatch)
    monkeypatch.setenv("PIPECAT_MING_LIVE", "1")
    session = setup_voice_session(Settings.from_env(), {}, has_vision=False)
    assert session.tools is None and not session.allow_tools and not session.client_tool_names
    assert "local voice assistant" in session.system_instruction
    assert "cloud" not in session.system_instruction and "LiteLLM" not in session.system_instruction


def test_local_http_client_does_not_install_environment_proxy_routes(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:9999")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:9999")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.invalid:9999")
    client = local_http_client()
    assert client.follow_redirects is False
    assert not any(transport is not None for transport in client._mounts.values())
    asyncio.run(client.aclose())


@pytest.mark.parametrize("kind", ["llm", "stt"])
@pytest.mark.parametrize("status", [302, 401, 503])
def test_sdk_neither_follows_redirects_nor_retries(kind, status):
    async def check():
        if kind == "llm":
            service = GuardedVoiceLLMService(direct_local=True, api_key="local-no-auth",
                base_url="http://127.0.0.1:1234/v1",
                settings=GuardedVoiceLLMService.Settings(model="fixture-local"))
        else:
            service = LocalOpenAISTTService(api_key="local-stt-only",
                base_url="http://127.0.0.1:19001/v1",
                settings=LocalOpenAISTTService.Settings(model="fixture-stt"))
        sdk = service._client
        assert sdk.max_retries == 0
        assert sdk._client.follow_redirects is False
        calls = []
        def respond(request):
            calls.append(request.url)
            return httpx.Response(status, headers={"Location":"https://external.invalid/models"},
                                  json={"error":{"message":"fictional unavailable"}})
        await sdk._client._transport.aclose()
        sdk._client._transport = httpx.MockTransport(respond)
        try:
            with pytest.raises(APIStatusError):
                await sdk.models.list()
            assert len(calls) == 1 and calls[0].host == "127.0.0.1"
        finally:
            await sdk.close()
    asyncio.run(check())


def test_local_stt_error_is_sanitized():
    async def check():
        service = LocalOpenAISTTService(api_key="local-stt-only",
            base_url="http://127.0.0.1:19001/v1",
            settings=LocalOpenAISTTService.Settings(model="fixture-stt"))
        async def no_metrics():
            pass
        async def broken(audio):
            raise RuntimeError("fictional-private-transcript-and-upstream-details")
        service.start_processing_metrics = no_metrics
        service._transcribe = broken
        try:
            frames = [frame async for frame in service.run_stt(b"fixture")]
            assert len(frames) == 1 and frames[0].error == "Local transcription is unavailable"
        finally:
            await service._client.close()
    asyncio.run(check())


def test_health_secret_stays_on_application_request(monkeypatch):
    direct_env(monkeypatch)
    monkeypatch.setenv("PIPECAT_HOST", "100.64.0.7")
    monkeypatch.setenv("PIPECAT_PORT", "18126")
    cfg = Settings.from_env()
    requests = healthcheck.health_requests(cfg, OwnerGateSettings(b"ab" * 32, b"https://voice.invalid"))
    assert [request.full_url for request in requests] == [
        "http://100.64.0.7:18126/status", "http://127.0.0.1:19001/v1/models",
        "http://127.0.0.1:19110/v1/models"]
    assert requests[0].get_header("X-pipecat-owner-gate") == "ab" * 32
    assert not requests[1].headers and not requests[2].headers


@pytest.mark.parametrize("host", ["public.invalid", "198.51.100.7", "127.0.0.1@bad.invalid"])
def test_health_secret_cannot_target_dns_or_public_address(monkeypatch, host):
    direct_env(monkeypatch)
    monkeypatch.setenv("PIPECAT_HOST", host)
    with pytest.raises(ValueError):
        healthcheck.health_requests(Settings.from_env(), OwnerGateSettings(b"ab" * 32, b"https://voice.invalid"))


def test_health_opener_disables_proxy_and_redirects(monkeypatch):
    direct_env(monkeypatch)
    monkeypatch.delenv("PIPECAT_MING_LIVE", raising=False)
    calls, handlers = [], []
    class Reply:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): pass
    def build(*selected):
        handlers.extend(selected)
        def open_request(request, timeout):
            calls.append((request, timeout))
            return Reply()
        return SimpleNamespace(open=open_request)
    monkeypatch.setattr(healthcheck.urllib.request, "build_opener", build)
    assert healthcheck.main() == 0 and len(calls) == 3
    assert handlers[0].proxies == {}
    assert handlers[1].redirect_request(None, None, 302, "", {}, "https://bad.invalid") is None
    assert all(timeout == 1 for _, timeout in calls)


def test_runtime_copy_lists_include_security_modules():
    root = Path(__file__).resolve().parents[1]
    for name in ["Dockerfile", "Dockerfile.ming-offline"]:
        text = (root / name).read_text()
        for module in ["ming_phrase_stream.py", "owner_access.py", "local_clients.py"]:
            assert module in text
    offline = (root / "Dockerfile.ming-offline").read_text()
    assert "\nRUN " not in offline and "COPY . " not in offline
