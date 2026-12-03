"""No-network contracts for the opt-in raw-PCM header-auth profile (issue #51)."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import raw_ws_auth
from raw_ws_auth import RawWSAuth, RawWSAuthSettings, authorized, install_raw_ws_auth, validate_runner_args
from raw_ws_control import control_reply

ROOT = Path(__file__).resolve().parents[1]
SECRET = b"ab" * 32
GOOD = [(b"authorization", b"Bearer " + SECRET)]
RATES = dict(input_sample_rate=16000, output_sample_rate=16000)


@pytest.fixture
def gate_file(tmp_path):
    path = tmp_path / "raw-ws-gate"
    path.write_text(SECRET.decode() + "\n")
    os.chmod(path, 0o600)
    return path


@pytest.fixture
def auth_env(monkeypatch, gate_file):
    monkeypatch.setenv("PIPECAT_RAW_WS_AUTH", "1")
    monkeypatch.setenv("PIPECAT_RAW_WS_GATE_FILE", str(gate_file))
    return gate_file


def settings():
    return RawWSAuthSettings(SECRET)


# --- credential material and header parsing --------------------------------

def test_profile_is_off_by_default_and_has_no_open_fallback(monkeypatch):
    monkeypatch.delenv("PIPECAT_RAW_WS_AUTH", raising=False)
    assert RawWSAuthSettings.from_env() is None
    monkeypatch.setenv("PIPECAT_RAW_WS_AUTH", "1")
    monkeypatch.delenv("PIPECAT_RAW_WS_GATE_FILE", raising=False)
    with pytest.raises(ValueError):
        RawWSAuthSettings.from_env()


def test_ming_profile_cannot_combine_with_raw_auth(monkeypatch, gate_file):
    monkeypatch.setenv("PIPECAT_RAW_WS_AUTH", "1")
    monkeypatch.setenv("PIPECAT_RAW_WS_GATE_FILE", str(gate_file))
    monkeypatch.setenv("PIPECAT_MING_LIVE", "1")
    with pytest.raises(ValueError, match="Ming"):
        RawWSAuthSettings.from_env()


@pytest.mark.parametrize("content", ["", "ab" * 31, "ab" * 33, "AB" * 32, "ab" * 31 + "ag"])
def test_bad_secret_material_fails_closed(monkeypatch, tmp_path, content):
    path = tmp_path / "bad-gate"
    path.write_text(content)
    os.chmod(path, 0o600)
    monkeypatch.setenv("PIPECAT_RAW_WS_AUTH", "1")
    monkeypatch.setenv("PIPECAT_RAW_WS_GATE_FILE", str(path))
    with pytest.raises(ValueError):
        RawWSAuthSettings.from_env()


def test_unsafe_secret_file_is_rejected(monkeypatch, gate_file):
    os.chmod(gate_file, 0o644)
    monkeypatch.setenv("PIPECAT_RAW_WS_AUTH", "1")
    monkeypatch.setenv("PIPECAT_RAW_WS_GATE_FILE", str(gate_file))
    with pytest.raises(ValueError):
        RawWSAuthSettings.from_env()


def test_header_parser_accepts_one_bounded_bearer_value():
    assert authorized(GOOD, SECRET)
    assert authorized([(b"authorization", b"bearer " + SECRET)], SECRET)


def test_header_parser_rejects_duplicate_malformed_and_oversized_values():
    cases = [
        [],
        [(b"authorization", b"Basic " + SECRET)],
        GOOD + GOOD,
        [(b"authorization", b"Bearer " + b"cd" * 32)],
        [(b"authorization", b"Bearer " + b"AB" * 32)],
        [(b"authorization", b"Bearer")],
        [(b"authorization", b"Bearer " + SECRET + b"x" * 600)],
        [(b"cookie", b"token=" + SECRET)],
    ]
    for headers in cases:
        assert not authorized(headers, SECRET)


def test_owner_bearer_is_not_the_runner_one_use_token():
    from pipecat.runner.run import _verify_and_consume_ws_token

    used = set()
    assert not _verify_and_consume_ws_token(used, SECRET.decode())
    assert not used


# --- pure ASGI gate --------------------------------------------------------

def invoke(gate, scope):
    events = []

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        events.append(message)

    asyncio.run(gate(scope, receive, send))
    return events


def websocket_scope(path, *, headers=GOOD, query=b""):
    return {"type": "websocket", "path": path, "headers": list(headers), "query_string": query}


def test_unauthorized_websocket_is_closed_before_inner_app_runs():
    seen = []

    async def inner(scope, receive, send):
        seen.append(scope)
        await send({"type": "websocket.accept"})

    gate = RawWSAuth(inner, settings=settings())
    events = invoke(gate, websocket_scope("/ws-client", headers=[]))
    assert events == [{"type": "websocket.close", "code": 4403}]
    assert seen == []


def test_authorized_websocket_keeps_protocol_one_handshake_and_strips_header():
    seen = []

    async def inner(scope, receive, send):
        seen.append(scope)
        await send({"type": "websocket.accept"})
        reply = control_reply({"type": "hello", "client": "pi-needle"}, **RATES)
        await send({"type": "websocket.send", "text": json.dumps(reply)})

    gate = RawWSAuth(inner, settings=settings())
    events = invoke(gate, websocket_scope("/ws-client"))
    assert events[0] == {"type": "websocket.accept"}
    assert json.loads(events[1]["text"]) == {
        "type": "ready", "protocol": 1,
        "input": {"encoding": "s16le", "sample_rate": 16000, "channels": 1},
        "output": {"encoding": "s16le", "sample_rate": 16000, "channels": 1},
    }
    assert all(name.lower() != b"authorization" for name, _ in seen[0]["headers"])


@pytest.mark.parametrize("path,query", [
    ("/ws-client/token", b""),
    ("/ws-client", b"token=" + SECRET),
    ("/ws", b""),
    ("/ws-client/", b""),
])
def test_url_and_path_credentials_are_never_authenticated(path, query):
    seen = []

    async def inner(scope, receive, send):
        seen.append(scope)

    gate = RawWSAuth(inner, settings=settings())
    assert invoke(gate, websocket_scope(path, query=query)) == [{"type": "websocket.close", "code": 4403}]
    assert seen == []


def test_http_allowlist_denies_bootstrap_and_webrtc_routes():
    app = FastAPI()
    app.add_middleware(RawWSAuth, settings=settings())

    @app.get("/status")
    async def status():
        return {"ok": True}

    @app.post("/start")
    async def start():
        return {"token": "must-not-be-reachable"}

    with TestClient(app) as client:
        credential = {"Authorization": "Bearer " + SECRET.decode()}
        assert client.get("/status", headers=credential).status_code == 200
        assert client.get("/status").status_code == 403
        for method, path in [("POST", "/start"), ("POST", "/api/offer"),
                             ("GET", "/client/"), ("GET", "/v1/voice/pipelines")]:
            response = client.request(method, path, headers=credential)
            assert response.status_code == 403
            assert response.json() == {"detail": "Forbidden"}
            assert SECRET.decode() not in response.text


# --- runner integration, still offline -------------------------------------

def test_startup_validation_fails_closed_for_other_modes():
    for args in [
        SimpleNamespace(transport="webrtc", ws_auth="none"),
        SimpleNamespace(transport="websocket", ws_auth="token"),
        SimpleNamespace(transport="websocket", ws_auth="none", whatsapp=True),
        SimpleNamespace(transport="websocket", ws_auth="none", moq_bind=True),
        SimpleNamespace(transport="websocket", ws_auth="none", ice_servers=["stun:example.invalid"]),
    ]:
        with pytest.raises(ValueError):
            validate_runner_args(args)
    validate_runner_args(SimpleNamespace(transport="websocket", ws_auth="none"))


def test_install_wraps_runner_once_and_disables_access_log(auth_env):
    calls = []

    def configure(args):
        calls.append(args)

    runner = SimpleNamespace(
        app=FastAPI(), main=lambda parser=None: None,
        _configure_server_app=configure, uvicorn=SimpleNamespace(run=lambda **kw: calls.append(kw)),
    )
    install_raw_ws_auth(runner)
    assert runner._raw_ws_auth_installed
    runner._configure_server_app(SimpleNamespace(transport="websocket", ws_auth="none"))
    runner.app.build_middleware_stack()
    assert any(item.cls is RawWSAuth for item in runner.app.user_middleware)
    runner.uvicorn.run(port=18187, access_log=True)
    assert calls[-1]["access_log"] is False and calls[-1]["log_level"] == "warning"
    with pytest.raises(ValueError, match="already installed"):
        install_raw_ws_auth(runner)


def test_actual_runner_gate_rejects_unauthorized_before_bot(auth_env):
    probe = r'''
import os, sys
from fastapi.testclient import TestClient
from pipecat.runner import run
from raw_ws_auth import install_raw_ws_auth
install_raw_ws_auth(run)
token = open(os.environ['PIPECAT_RAW_WS_GATE_FILE']).read().strip()
assert len(token) == 64

def check(app, **kwargs):
    assert kwargs['access_log'] is False and kwargs['log_level'] == 'warning'
    with TestClient(app) as client:
        good = {'Authorization': 'Bearer ' + token}
        assert client.get('/status', headers=good).status_code == 200
        assert client.post('/start', headers=good, json={}).status_code == 403
        assert client.get('/client/', headers=good).status_code == 403
        assert client.post('/api/offer', headers=good, json={}).status_code == 403
        for path in ['/ws-client/' + token, '/ws-client?token=' + token]:
            try:
                with client.websocket_connect(path, headers=good):
                    connected = True
            except Exception as exc:
                assert getattr(exc, 'code', None) == 4403, repr(exc)
            else:
                raise AssertionError('unauthorized websocket was accepted: ' + path)
            try:
                with client.websocket_connect('/ws-client'):
                    connected = True
            except Exception as exc:
                assert getattr(exc, 'code', None) == 4403, repr(exc)
            else:
                raise AssertionError('websocket without credential was accepted')

run.uvicorn.run = check
sys.argv = ['bot.py', '-t', 'websocket', '--host', '127.0.0.1', '--port', '18187']
run.main()
print('raw-ws-runner-gate-ok')
'''
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHON_DOTENV_DISABLED": "1"}
    result = subprocess.run([sys.executable, "-c", probe], cwd=ROOT, env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert "raw-ws-runner-gate-ok" in result.stdout
    assert SECRET.decode() not in result.stdout + result.stderr
