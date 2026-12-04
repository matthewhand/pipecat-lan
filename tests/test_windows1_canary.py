"""Fixture-only Windows1 canary tests: no sockets, processes, inference or services."""
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import windows1_canary as canary  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
LOCK = (ROOT / "requirements.lock.txt").read_text()


def config_text(**overrides):
    roles = {
        "stt": {"url": "http://127.0.0.1:18083/v1", "model": "nemotron-asr"},
        "llm": {"url": "http://127.0.0.1:8000/v1", "model": "flash-lite"},
        "tts": {"url": "http://127.0.0.1:18081/v1", "model": "qwen3-vd"},
    }
    document = {"roles": roles, "tts": {"instructions": "Fixture voice"}}
    document.update(overrides)
    return json.dumps(document)


def run_cli(tmp_path, text, *args):
    path = tmp_path / "plan.json"
    path.write_text(text, encoding="utf-8")
    with patch.object(canary, "REPO_ROOT", tmp_path):
        (tmp_path / canary.LOCK_NAME).write_text(LOCK, encoding="utf-8")
        return canary.main(["--config", str(path), *args])


@pytest.fixture
def forbid_io():
    with patch("socket.socket", side_effect=AssertionError("socket opened")), \
         patch("socket.create_connection", side_effect=AssertionError("connection opened")), \
         patch("dotenv.load_dotenv", side_effect=AssertionError("dotenv loaded")):
        yield


def test_plan_mode_is_default_and_never_acquires_io(tmp_path, capsys, forbid_io):
    assert run_cli(tmp_path, config_text()) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["mode"] == "plan"
    assert plan["bind"] == "127.0.0.1:18186"
    assert plan["configured_roles"] == ["stt", "llm", "tts"]
    assert "qwen3-vd" not in json.dumps(plan)
    assert "8000" not in json.dumps(plan)


def test_invalid_config_still_opens_nothing(tmp_path, capsys, forbid_io):
    assert run_cli(tmp_path, "{not json") == 2
    assert "REFUSED" in capsys.readouterr().err


@pytest.mark.parametrize("document", [
    {"roles": {}, "port": 18186},
    {"roles": {"stt": {"url": "http://127.0.0.1:18083/v1", "model": "a"},
               "llm": {"url": "http://127.0.0.1:8000/v1", "model": "b"},
               "tts": {"url": "http://127.0.0.1:18081/v1", "model": "c"}}, "transport": "websocket"},
    {"roles": {"stt": {"url": "http://127.0.0.1:18083/v1", "model": "a"},
               "llm": {"url": "http://127.0.0.1:8000/v1", "model": "b"},
               "tts": {"url": "http://127.0.0.1:18081/v1", "model": "c"}}, "bind": "0.0.0.0"},
    {"roles": {"stt": {"url": "http://127.0.0.1:18083/v1", "model": "a"},
               "llm": {"url": "http://127.0.0.1:8000/v1", "model": "b"},
               "tts": {"url": "http://127.0.0.1:18081/v1", "model": "c"}}, "port": 8186},
    {"roles": {"stt": {"url": "http://192.168.1.5:18083/v1", "model": "a"},
               "llm": {"url": "http://127.0.0.1:8000/v1", "model": "b"},
               "tts": {"url": "http://127.0.0.1:18081/v1", "model": "c"}}},
    {"roles": {"stt": {"url": "http://127.0.0.1:18083/v1", "model": "a"},
               "llm": {"url": "http://127.0.0.1:8000/v1", "model": "b"},
               "tts": {"url": "http://127.0.0.1:18081/v1", "model": "c"}}, "tts": {"instructions": "x", "role": "bad"}},
    {"roles": {"stt": {"url": "http://127.0.0.1:18083/v1", "model": "a"},
               "llm": {"url": "http://127.0.0.1:8000/v1", "model": "b"},
               "tts": {"url": "http://127.0.0.1:18081/v1", "model": "c"}}, "litellm_api_key": "do-not-include"},
])
def test_unsafe_or_misconfigured_plans_are_rejected(tmp_path, capsys, forbid_io, document):
    assert run_cli(tmp_path, json.dumps(document)) == 2
    assert "REFUSED" in capsys.readouterr().err


def test_same_url_and_model_for_two_roles_allowed(tmp_path, capsys, forbid_io):
    document = json.loads(config_text())
    document["roles"]["stt"] = dict(document["roles"]["llm"])
    assert run_cli(tmp_path, json.dumps(document)) == 0
    capsys.readouterr()


def test_lock_markers_select_active_pins():
    linux = canary.active_pins(LOCK, windows=False)
    windows = canary.active_pins(LOCK, windows=True)
    assert linux["pipecat-ai"] == "1.14.0"
    assert linux["pipecat-ai-small-webrtc-prebuilt"] == "2.5.0"
    assert linux["uvloop"] == "0.23.0" and "colorama" not in linux and "win32-setctime" not in linux
    assert "uvloop" not in windows
    assert windows["colorama"] == "0.4.6" and windows["win32-setctime"] == "1.2.0"
    assert len(windows) == len(linux) - 1 + 2


def test_windows_active_pins_are_exact():
    assert canary.active_pins(LOCK, windows=True)["pipecat-ai"] == "1.14.0"
    assert canary.active_pins(LOCK, windows=True)["pipecat-ai-small-webrtc-prebuilt"] == "2.5.0"


@pytest.mark.parametrize("override", [
    {"platform_name": "linux"},
    {"machine": "ARM64"},
    {"version": (3, 10)},
    {"installed": {"pipecat-ai": "1.13.0"}},
])
def test_activation_preconditions_fail_closed(override):
    installed = {n: p for n, p in canary.active_pins(LOCK, windows=True).items()}
    installed.update(override.get("installed", {}))
    values = dict(platform_name="win32", machine="AMD64", version=(3, 12),
                  installed=installed, lock_pins=canary.active_pins(LOCK, windows=True))
    values.update({k: v for k, v in override.items() if k != "installed"})
    with pytest.raises(canary.CanaryError):
        canary.host_preconditions(**values)


def test_missing_active_pin_fails_closed():
    installed = {n: p for n, p in canary.active_pins(LOCK, windows=True).items() if n != "colorama"}
    with pytest.raises(canary.CanaryError):
        canary.host_preconditions(platform_name="win32", machine="AMD64", version=(3, 12),
                                  installed=installed, lock_pins=canary.active_pins(LOCK, windows=True))


def patched_host():
    pins = canary.active_pins(LOCK, windows=True)
    installed = dict(pins)
    return (patch.object(canary.metadata, "version", side_effect=lambda n: installed.get(n)),
            patch.object(canary.sys, "platform", "win32"),
            patch.object(canary.platform, "machine", return_value="AMD64"))


def test_compatible_runtime_check_has_no_process(tmp_path, capsys, forbid_io):
    with patched_host()[0], patched_host()[1], patched_host()[2], \
         patch.object(canary.subprocess, "run", side_effect=AssertionError("child launched")):
        assert run_cli(tmp_path, config_text(), "--check-runtime") == 0
    assert "runtime metadata matches" in capsys.readouterr().out


def test_no_role_values_or_untrusted_keys_echoed_on_refusal(tmp_path, capsys, forbid_io):
    with patch.object(canary.sys, "platform", "linux"), \
         patch.object(canary.metadata, "version", side_effect=lambda n: canary.active_pins(LOCK, windows=True).get(n)), \
         patch.object(canary.platform, "machine", return_value="AMD64"):
        assert run_cli(tmp_path, config_text(), "--check-runtime") == 2
    err = capsys.readouterr().err
    assert "nemotron-asr" not in err and "flash-lite" not in err


def test_tts_instructions_and_voice_flow_to_env(tmp_path):
    cfg = canary.parse_config(config_text(tts={"instructions": "Custom voice", "voice": "alloy"}))
    env = canary.activation_env(cfg)
    assert env["TTS_INSTRUCTIONS"] == "Custom voice" and env["TTS_VOICE"] == "alloy"
    assert env["LLM_DIRECT_LOCAL"] == "1" and env["NO_PROXY"] == "*"


def test_run_foreground_uses_mocked_subprocess_and_atomic_env(tmp_path, forbid_io):
    proc = subprocess.CompletedProcess([], 0)
    with patched_host()[0], patched_host()[1], patched_host()[2], \
         patch.object(canary.subprocess, "run", return_value=proc) as run, \
         patch.dict(os.environ, {"HTTP_PROXY": "http://proxy.invalid", "LITELLM_API_KEY": "inherited-secret",
                                 "PYTHONPATH": "inherited-path", "PYTHONHOME": "inherited-home"}, clear=True):
        assert run_cli(tmp_path, config_text(), "--run-foreground") == 0
        assert os.environ["HTTP_PROXY"] == "http://proxy.invalid"
        assert os.environ["LITELLM_API_KEY"] == "inherited-secret"
    cmd = run.call_args.args[0]
    assert cmd[0] == sys.executable
    assert cmd[-6:] == ["-t", "webrtc", "--host", "127.0.0.1", "--port", "18186"]
    child = run.call_args.kwargs["env"]
    assert child["TTS_INSTRUCTIONS"] == "Fixture voice"
    assert child["LITELLM_API_KEY"] == "local-no-auth"
    assert not {"HTTP_PROXY", "PYTHONPATH", "PYTHONHOME"} & child.keys()
    assert run.call_args.kwargs["cwd"] == tmp_path


def test_no_module_level_provider_or_real_subprocess_calls():
    source = (ROOT / "scripts" / "windows1_canary.py").read_text()
    for banned in ("urllib.request", "requests.", "pipecat.", "Popen(", "os.system"):
        assert banned not in source
