"""Offline owner gate tests. Every secret and origin below is fictional."""
import asyncio
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from owner_access import (GATE_HEADER, OwnerGate, OwnerGateSettings,
                          install_owner_gate, prepare_live_environment,
                          read_gate_secret, validated_origin, _safe_live_log)

SECRET = b"ab" * 32
ORIGIN = b"https://voice.invalid"
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def gate_file(tmp_path):
    path = tmp_path / "owner-gate"
    path.write_bytes(SECRET + b"\n")
    path.chmod(0o600)
    return path


def live_env(monkeypatch, gate_file):
    values = {"PIPECAT_MING_LIVE": "1", "PIPECAT_OWNER_GATE_FILE": str(gate_file),
              "PIPECAT_OWNER_ORIGIN": ORIGIN.decode(), "MING_PHRASE_STREAMING": "1",
              "LLM_DIRECT_LOCAL": "1", "LITELLM_BASE_URL": "http://127.0.0.1:1234/v1",
              "LITELLM_MODEL": "qwen3.8-27b-pi-adapted", "LITELLM_API_KEY": "local-no-auth",
              "STT_BASE_URL": "http://127.0.0.1:18083/v1",
              "TTS_HUB_BASE_URL": "http://127.0.0.1:19110/v1", "TTS_MODEL": "ming3-tts"}
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    return values


def exchange(*, path="/status", method="GET", kind="http", headers=()):
    calls, messages = [], []

    async def inner(scope, receive, send):
        calls.append(scope)
        if kind == "websocket":
            await send({"type": "websocket.accept"})
        elif kind == "http":
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

    async def receive():
        raise AssertionError("The gate must not consume a request body")

    async def send(message):
        messages.append(message)

    app = OwnerGate(inner, settings=OwnerGateSettings(SECRET, ORIGIN))
    asyncio.run(app({"type": kind, "path": path, "method": method,
                     "headers": list(headers)}, receive, send))
    return calls, messages


def test_owned_secret_and_redacted_repr(gate_file):
    assert read_gate_secret(str(gate_file)) == SECRET
    assert SECRET.decode() not in repr(OwnerGateSettings(SECRET, ORIGIN))


@pytest.mark.parametrize("content", [b"", b"a" * 63, b"a" * 66, b"A" * 64,
                                    b"z" * 64, b"a" * 64 + b"\r", b"a" * 64 + b"\n\n"])
def test_invalid_secret_rejected(gate_file, content):
    gate_file.write_bytes(content)
    with pytest.raises(ValueError):
        read_gate_secret(str(gate_file))


@pytest.mark.parametrize("mode", [0o400, 0o644, 0o666, 0o700])
def test_unsafe_secret_modes_rejected(gate_file, mode):
    gate_file.chmod(mode)
    with pytest.raises(ValueError):
        read_gate_secret(str(gate_file))


def test_wrong_owner_symlink_fifo_and_missing_rejected(gate_file, monkeypatch, tmp_path):
    link = tmp_path / "link"
    link.symlink_to(gate_file)
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo, 0o600)
    for path in [link, fifo, tmp_path / "missing", tmp_path, Path("relative")]:
        with pytest.raises(ValueError):
            read_gate_secret(str(path))
    uid = os.geteuid()
    monkeypatch.setattr(os, "geteuid", lambda: uid + 1)
    with pytest.raises(ValueError):
        read_gate_secret(str(gate_file))


@pytest.mark.parametrize("origin", ["", "http://voice.invalid", "null", "https://a.invalid/",
    "https://u:p@voice.invalid", "https://voice.invalid?", "https://voice.invalid#",
    "https://voice.invalid:0", "https://voice.invalid:65536", "https://voice.invalid\\x",
    "https://voice.invalid\n", "https://voice.invalid,https://other.invalid"])
def test_bad_origin_configuration_rejected(origin):
    with pytest.raises(ValueError):
        validated_origin(origin)


@pytest.mark.parametrize("path", ["/local/", "/status", "/readiness", "/api/offer",
                                    "/start", "/sessions/fixture/api/offer", "/files", "/docs"])
def test_every_http_route_is_gated(path):
    calls, messages = exchange(path=path)
    assert not calls
    assert messages[0]["status"] == 403
    assert b"Forbidden" in messages[1]["body"]


@pytest.mark.parametrize("headers", [[], [(GATE_HEADER, b"cd" * 32)],
    [(GATE_HEADER, SECRET), (GATE_HEADER, SECRET)],
    [(GATE_HEADER, SECRET), (b"X-Pipecat-Owner-Gate", SECRET)]])
def test_missing_wrong_or_duplicate_gate_header_never_reaches_app(headers):
    calls, messages = exchange(headers=headers)
    assert not calls and messages[0]["status"] == 403


def test_valid_health_gate_strips_secrets_before_app():
    calls, messages = exchange(headers=[(b"X-Pipecat-Owner-Gate", SECRET),
                                        (b"authorization", b"Basic fictional"),
                                        (b"accept", b"application/json")])
    assert messages[0]["status"] == 200
    assert calls[0]["headers"] == [(b"accept", b"application/json")]


@pytest.mark.parametrize("origin_headers", [[], [(b"origin", b"null")],
    [(b"origin", b"https://other.invalid")], [(b"origin", ORIGIN), (b"origin", ORIGIN)]])
@pytest.mark.parametrize("kind,method,path", [("http", "POST", "/api/offer"),
    ("http", "GET", "/api/offer"), ("http", "OPTIONS", "/api/offer"),
    ("websocket", "GET", "/ws-client")])
def test_bad_origins_fail_before_dispatch(origin_headers, kind, method, path):
    calls, messages = exchange(kind=kind, method=method, path=path,
                               headers=[(GATE_HEADER, SECRET), *origin_headers])
    assert not calls
    if kind == "websocket":
        assert messages[0] == {"type": "websocket.close", "code": 4403}
    else:
        assert messages[0]["status"] == 403


@pytest.mark.parametrize("kind,method,path", [("http", "POST", "/api/offer"),
    ("http", "PATCH", "/api/offer"), ("http", "OPTIONS", "/api/offer"),
    ("http", "GET", "/local/"), ("http", "GET", "/local/voice.js"),
    ("http", "HEAD", "/local/voice.css")])
def test_exact_origin_and_gate_reach_app(kind, method, path):
    calls, messages = exchange(kind=kind, method=method, path=path,
                               headers=[(GATE_HEADER, SECRET), (b"origin", ORIGIN)])
    assert len(calls) == 1
    assert messages[0]["type"] == ("websocket.accept" if kind == "websocket" else "http.response.start")


@pytest.mark.parametrize("path,method", [("/daily", "GET"), ("/daily", "HEAD"),
    ("/daily-dialin-webhook", "POST"), ("/start", "POST"), ("/files", "POST"),
    ("/sessions/fixture/files", "POST"), ("/docs", "GET"), ("/openapi.json", "GET"),
    ("/api/offer", "GET"), ("/local/voice.js", "POST")])
@pytest.mark.parametrize("with_origin", [False, True])
def test_other_routes_denied_even_with_valid_gate(path, method, with_origin):
    headers = [(GATE_HEADER, SECRET)] + ([(b"origin", ORIGIN)] if with_origin else [])
    calls, messages = exchange(path=path, method=method, headers=headers)
    assert not calls and messages[0]["status"] == 403


@pytest.mark.parametrize("path", ["/ws", "/ws-client", "/ws/fixture", "/ws-client/fixture"])
def test_live_websockets_are_not_a_supported_transport(path):
    calls, messages = exchange(kind="websocket", path=path,
                               headers=[(GATE_HEADER, SECRET), (b"origin", ORIGIN)])
    assert not calls and messages[0] == {"type":"websocket.close", "code":4403}


def test_lifespan_passes_and_generic_public_stun_entry_is_disabled():
    calls, _ = exchange(kind="lifespan")
    assert len(calls) == 1
    calls, messages = exchange(method="POST", path="/start",
                               headers=[(GATE_HEADER, SECRET), (b"origin", ORIGIN)])
    assert not calls and messages[0]["status"] == 403


def test_live_bootstrap_blocks_dotenv_override_and_tracing(gate_file, monkeypatch, tmp_path):
    live_env(monkeypatch, gate_file)
    monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)
    monkeypatch.setenv("OTEL_SDK_DISABLED", "false")
    prepare_live_environment()
    from dotenv import load_dotenv
    fake_env = tmp_path / "fixture.env"
    fake_env.write_text("LITELLM_BASE_URL=http://10.0.0.9:8000/v1\nPIPECAT_MING_LIVE=0\n")
    assert load_dotenv(fake_env, override=True) is False
    assert os.environ["LITELLM_BASE_URL"] == "http://127.0.0.1:1234/v1"
    assert os.environ["PIPECAT_MING_LIVE"] == "1"
    assert os.environ["OTEL_SDK_DISABLED"] == "true"


def test_legacy_profile_installs_nothing(monkeypatch):
    monkeypatch.delenv("PIPECAT_MING_LIVE", raising=False)
    runner = SimpleNamespace()
    install_owner_gate(runner)
    assert vars(runner) == {}


def test_live_logging_keeps_only_bounded_metrics_and_no_exception():
    record = {"name":"voice_telemetry", "level":SimpleNamespace(name="INFO"),
              "message":"voice_metric processor=TTS#0 model=ming3-tts metric=TTFBMetricsData seconds=0.125",
              "exception": ValueError("fictional-private-text")}
    assert _safe_live_log(record)
    assert record["message"].endswith("seconds=0.125") and record["exception"] is None
    record["message"] += " fictional-private-text"
    _safe_live_log(record)
    assert record["message"] == "voice_runtime level=info"


def test_real_timing_producer_survives_live_privacy_filter(monkeypatch):
    from loguru import logger
    from pipecat.frames.frames import MetricsFrame
    from pipecat.metrics.metrics import (
        TTFBMetricsData, ProcessingMetricsData, TTFAMetricsData, TTFATMetricsData,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
    from voice_telemetry import VoiceTimingLogger
    async def no_lifecycle(*args, **kwargs):
        pass
    monkeypatch.setattr(FrameProcessor, "process_frame", no_lifecycle)
    timing = VoiceTimingLogger()
    timing.push_frame = no_lifecycle
    labels = {"processor":"LocalLLM#0", "model":"fixture-local"}
    items = [TTFBMetricsData(**labels, value=0.125),
             ProcessingMetricsData(**labels, value=0.125),
             TTFAMetricsData(**labels, ttfa=0.125, ttfb=0.1, leading_silence=0.025),
             TTFATMetricsData(**labels, ttfat=0.125, ttfb=0.1, thinking_time=0.025)]
    captured = []
    sink = logger.add(lambda message: captured.append(message.record["message"]),
                      filter=_safe_live_log, format="{message}")
    try:
        asyncio.run(timing.process_frame(MetricsFrame(data=items), FrameDirection.DOWNSTREAM))
    finally:
        logger.remove(sink)
    assert captured == ["voice_metric processor=LocalLLM#0 model=fixture-local "
                        f"metric={type(item).__name__} seconds=0.125" for item in items]


def _capture_voice_metrics(monkeypatch, items):
    """Run synthetic metrics through VoiceTimingLogger; return raw log lines."""
    import re

    from loguru import logger
    from pipecat.frames.frames import MetricsFrame
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
    from voice_telemetry import VoiceTimingLogger

    async def no_lifecycle(*args, **kwargs):
        pass

    monkeypatch.setattr(FrameProcessor, "process_frame", no_lifecycle)
    timing = VoiceTimingLogger()
    timing.push_frame = no_lifecycle
    captured = []
    # Restrict to voice_telemetry emissions so unrelated loguru noise during
    # process_frame cannot pollute (or spuriously fail) the shape assertions.
    sink = logger.add(lambda message: captured.append(message.record["message"]),
                      filter=lambda record: record["name"] == "voice_telemetry",
                      format="{message}")
    try:
        asyncio.run(timing.process_frame(MetricsFrame(data=items), FrameDirection.DOWNSTREAM))
    finally:
        logger.remove(sink)
    # Every emitted line is exactly the bounded voice_metric shape: fixed
    # processor/model identifiers, metric class name, seconds. No free-text
    # slot exists for transcript content to leak into.
    pattern = re.compile(r"^voice_metric processor=\S+ model=\S+ "
                         r"metric=(TTFB|TTFA|TTFAT|Processing)MetricsData seconds=\d+\.\d{3}$")
    assert all(pattern.match(line) for line in captured)
    assert "fictional-private-transcript" not in "\n".join(captured)
    return captured


def test_hub_tts_playback_metrics_produce_no_voice_metric_line(monkeypatch):
    # Buffered hub TTS: TTFB/TTFA measure queued playback, not turn latency,
    # so VoiceTimingLogger must stay silent for both (#123).
    from pipecat.metrics.metrics import TTFAMetricsData, TTFBMetricsData

    labels = {"processor": "HubWavTTSService#0", "model": "qwen3-vd"}
    items = [TTFBMetricsData(**labels, value=0.358),
             TTFAMetricsData(**labels, ttfa=0.900, ttfb=0.358, leading_silence=0.500)]
    assert _capture_voice_metrics(monkeypatch, items) == []


def test_hub_tts_processing_metric_still_logs_seconds_only(monkeypatch):
    # The synthesis/processing elapsed time is a real duration and must log,
    # even though the same processor's playback metrics above are excluded.
    from pipecat.metrics.metrics import ProcessingMetricsData

    items = [ProcessingMetricsData(processor="HubWavTTSService#0",
                                   model="qwen3-vd", value=0.358)]
    assert _capture_voice_metrics(monkeypatch, items) == [
        "voice_metric processor=HubWavTTSService#0 model=qwen3-vd "
        "metric=ProcessingMetricsData seconds=0.358"]


def test_stt_and_llm_ttfb_still_log_seconds_only(monkeypatch):
    from pipecat.metrics.metrics import TTFBMetricsData

    items = [TTFBMetricsData(processor="OpenAISTTService#0",
                             model="nemotron-asr", value=0.049),
             TTFBMetricsData(processor="LocalLLM#0",
                             model="fixture-local", value=0.608)]
    assert _capture_voice_metrics(monkeypatch, items) == [
        "voice_metric processor=OpenAISTTService#0 model=nemotron-asr "
        "metric=TTFBMetricsData seconds=0.049",
        "voice_metric processor=LocalLLM#0 model=fixture-local "
        "metric=TTFBMetricsData seconds=0.608"]


def test_missing_gate_fails_before_runner_setup(monkeypatch):
    monkeypatch.setenv("PIPECAT_MING_LIVE", "1")
    monkeypatch.delenv("PIPECAT_OWNER_GATE_FILE", raising=False)
    with pytest.raises(ValueError):
        install_owner_gate(SimpleNamespace())


@pytest.mark.parametrize("bad", [{"ice_servers": [{"urls": "stun:public.invalid"}]},
    {"transport": "daily"}, {"proxy": "public.invalid"}, {"uploads_folder": "/tmp/fixture"}])
def test_live_runner_rejects_unapproved_modes(gate_file, monkeypatch, bad):
    live_env(monkeypatch, gate_file)
    called = []
    runner = SimpleNamespace(_configure_server_app=lambda args: called.append(args),
                             main=lambda parser: None)
    install_owner_gate(runner)
    args = {"transport": "webrtc", "ice_servers": [], **bad}
    with pytest.raises(ValueError):
        runner._configure_server_app(SimpleNamespace(**args))
    assert not called


@pytest.mark.parametrize("argv", [
    ["-t","daily","--direct"], ["-t","vonage"],
    ["-t","webrtc","--uploads-folder","/tmp/fixture"],
    ["-t","webrtc","--downloads-folder","/tmp/fixture"],
    ["-t","webrtc","--runner-body","/tmp/fixture"],
    ["-t","webrtc","--moq-connect","https://relay.invalid/"],
    ["-t","webrtc","--ice-servers","stun:public.invalid"],
])
def test_actual_runner_rejects_modes_before_any_side_effect(gate_file, monkeypatch, argv):
    live_env(monkeypatch, gate_file)
    from pipecat.runner import run
    # Keep these changes isolated from the separate positive runner subprocess.
    monkeypatch.setattr(run, "_ming_owner_gate_installed", False, raising=False)
    for name in ["main", "_configure_server_app"]:
        monkeypatch.setattr(run, name, getattr(run, name))
    called = []
    def forbidden(*args, **kwargs):
        called.append(True)
        raise AssertionError("Runner reached an unapproved side effect")
    for name in ["_resolve_file_storage", "_run_daily_direct", "_run_vonage",
                 "_configure_server_app", "_validate_moq_args"]:
        monkeypatch.setattr(run, name, forbidden, raising=False)
    monkeypatch.setattr(sys, "argv", ["bot.py", *argv])
    install_owner_gate(run)
    with pytest.raises(ValueError):
        run.main()
    assert not called


def test_actual_runner_gate_cors_order_and_sanitized_validation(gate_file, monkeypatch):
    values = live_env(monkeypatch, gate_file)
    probe = r'''
import os, sys
from fastapi.testclient import TestClient
from loguru import logger
from owner_access import prepare_live_environment, install_owner_gate
prepare_live_environment()
from pipecat.runner import run
install_owner_gate(run)
token = open(os.environ['PIPECAT_OWNER_GATE_FILE']).read().strip()
origin = os.environ['PIPECAT_OWNER_ORIGIN']
def check(app, **kwargs):
    assert kwargs['access_log'] is False and kwargs['log_level'] == 'warning'
    with TestClient(app) as client:
        preflight = {'Origin': origin, 'Access-Control-Request-Method': 'POST'}
        assert client.options('/api/offer', headers=preflight).status_code == 403
        good = {'X-Pipecat-Owner-Gate': token, 'Origin': origin}
        assert client.options('/api/offer', headers={**good, **preflight}).status_code == 200
        assert client.get('/status', headers={'X-Pipecat-Owner-Gate':token}).status_code == 200
        bad = client.post('/api/offer', headers=good,
                          json={'type':'offer', 'sdp':{'private':'do-not-log-fixture'}})
        assert bad.status_code == 422 and bad.json() == {'detail':'Invalid request'}
        assert client.post('/start', headers=good,
                           json={'enableDefaultIceServers':True}).status_code == 403
        for method, path in [('GET','/daily'), ('HEAD','/daily'),
                             ('POST','/daily-dialin-webhook')]:
            for headers in [good, {'X-Pipecat-Owner-Gate':token}]:
                assert client.request(method,path,headers=headers).status_code == 403
        assert client.post('/api/offer', headers={**good,'Origin':'https://bad.invalid'},
                           json={}).status_code == 403
        logger.debug('do-not-log-fixture')
        logger.warning('do-not-log-fixture')
        try:
            raise ValueError('do-not-log-fixture')
        except ValueError:
            logger.exception('do-not-log-fixture')
run.uvicorn.run = check
sys.argv = ['bot.py','-t','webrtc','--host','127.0.0.1','--port','18126','--ice-servers']
run.main()
print('actual-runner-gate-ok')
'''
    env = {**os.environ, **values, "PYTHONDONTWRITEBYTECODE": "1", "PYTHON_DOTENV_DISABLED": "1"}
    result = subprocess.run([sys.executable, "-c", probe], cwd=ROOT, env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert "actual-runner-gate-ok" in result.stdout
    assert "do-not-log-fixture" not in result.stderr
    assert SECRET.decode() not in result.stdout + result.stderr
