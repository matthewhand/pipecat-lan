"""Fixture-only checks for the single consolidated deploy configuration."""
import ast
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock
from urllib.error import URLError

import pytest

from tools import doctor
import healthcheck

ROOT = Path(__file__).resolve().parents[1]


def test_ubuntu_max_override_uses_benchmarked_local_profile():
    override = (ROOT / "compose.ubuntu-max.yaml").read_text()
    assert "LITELLM_MODEL: ${PIPECAT_LLM_MODEL:-flash-lite}" in override
    assert "STT_BASE_URL: http://127.0.0.1:18083/v1" in override
    assert "STT_MODEL: nemotron-asr" in override
    assert "TTS_HUB_BASE_URL: http://127.0.0.1:18081/v1" in override
    assert "TTS_MODEL: qwen3-vd" in override


def test_deploy_host_and_port_are_env_configurable():
    override = (ROOT / "compose.ubuntu-max.yaml").read_text()
    assert "PIPECAT_HOST: ${PIPECAT_HOST:-10.0.0.30}" in override
    assert 'PIPECAT_PORT: "${PIPECAT_PORT:-8186}"' in override


def test_healthcheck_covers_pipecat_stt_and_tts(monkeypatch):
    override = (ROOT / "compose.ubuntu-max.yaml").read_text()
    assert "healthcheck.py" in override
    # Both profiles share the one healthcheck implementation (no inline dup).
    base = (ROOT / "compose.yaml").read_text()
    assert "healthcheck.py" in base and "urllib.request.urlopen" not in base
    for key in ("PIPECAT_HOST", "PIPECAT_PORT", "STT_BASE_URL", "TTS_HUB_BASE_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LITELLM_API_KEY", "fixture")
    monkeypatch.setenv("TTS_INSTRUCTIONS", "Fixture voice")
    requests = healthcheck.health_requests(healthcheck.Settings.from_env(), None)
    assert [request.full_url for request in requests] == [
        "http://10.0.0.30:8186/status", "http://127.0.0.1:18083/v1/models",
        "http://127.0.0.1:18081/v1/models"]
    assert all(request.get_method() == "GET" and not request.headers for request in requests)


def test_healthcheck_rejects_blank_key_without_probing(monkeypatch):
    monkeypatch.setenv("LITELLM_API_KEY", "")
    build = MagicMock()
    monkeypatch.setattr(healthcheck.urllib.request, "build_opener", build)
    assert healthcheck.main() == 1
    build.assert_not_called()


@pytest.mark.parametrize("failure", [None, 302, URLError("unreachable")])
def test_healthcheck_uses_direct_bounded_probes(monkeypatch, failure):
    monkeypatch.setenv("LITELLM_API_KEY", "fixture")
    monkeypatch.setenv("TTS_INSTRUCTIONS", "Fixture voice")
    for key in ("PIPECAT_HOST", "PIPECAT_PORT", "STT_BASE_URL", "TTS_HUB_BASE_URL"):
        monkeypatch.delenv(key, raising=False)
    opener = MagicMock()
    response = opener.open.return_value.__enter__.return_value
    response.status = 200 if failure is None else failure
    if isinstance(failure, Exception):
        opener.open.side_effect = failure
    build = MagicMock(return_value=opener)
    monkeypatch.setattr(healthcheck.urllib.request, "build_opener", build)
    assert healthcheck.main() == int(failure is not None)
    proxy, redirects = build.call_args.args
    assert proxy.proxies == {}
    assert redirects.redirect_request(None, None, 302, None, None, "http://fixture") is None
    expected_urls = ["http://10.0.0.30:8186/status", "http://127.0.0.1:18083/v1/models",
                     "http://127.0.0.1:18081/v1/models"]
    if failure is not None:
        expected_urls = expected_urls[:1]
    assert [call.args[0].full_url for call in opener.open.call_args_list] == expected_urls
    assert all(call.args[0].get_method() == "GET" for call in opener.open.call_args_list)
    assert all(call.kwargs == {"timeout": 1} for call in opener.open.call_args_list)


def test_tiny_canary_pins_whisper_model_to_match_endpoint():
    compose = (ROOT / "compose.tiny-canary.yaml").read_text()
    assert "STT_BASE_URL: http://127.0.0.1:9002/v1\n      STT_MODEL: whisper-1" in compose


@pytest.mark.parametrize(("model", "suffix", "status"), [
    ("nemotron-asr", "/v1/models", 200),
    ("whisper-1", "/health", 200),
    ("nemotron-asr", "/v1/models", 503),
])
def test_doctor_probes_stt_profile_and_reports_failure(monkeypatch, model, suffix, status):
    for _, key, _ in doctor.SERVICES:
        monkeypatch.delenv(key, raising=False)
    base = "http://127.0.0.1:18083" if model == "nemotron-asr" else "http://127.0.0.1:9002"
    monkeypatch.setenv("STT_BASE_URL", base + "/v1")
    monkeypatch.setenv("STT_MODEL", model)
    opener = MagicMock()
    opener.open.return_value.__enter__.return_value.status = status
    monkeypatch.setattr(doctor.urllib.request, "build_opener", MagicMock(return_value=opener))
    assert doctor.main() == int(status != 200)
    assert opener.open.call_args_list[1].args == (base + suffix,)


@pytest.mark.parametrize("recipe", ["Dockerfile", "Dockerfile.ming-offline"])
def test_dockerfile_copies_every_runtime_module(recipe):
    # A cached base can hide a missing module. Check both entry points and
    # their transitive local imports against this recipe's own COPY lines.
    pending = ["bot", "healthcheck"]
    modules = set()
    while pending:
        name = pending.pop()
        source = ROOT / f"{name}.py"
        if name in modules or not source.is_file():
            continue
        modules.add(name)
        for node in ast.walk(ast.parse(source.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module:
                pending.append(node.module.split(".")[0])
            elif isinstance(node, ast.Import):
                pending.extend(alias.name.split(".")[0] for alias in node.names)

    lines = (ROOT / recipe).read_text().splitlines()
    copied = {path for line in lines if line.startswith("COPY ") and line.endswith(" ./")
              for path in line.split()[1:-1]}
    assert {f"{name}.py" for name in modules} <= copied
    assert "COPY clients/local/ ./clients/local/" in lines


def test_single_service_keeps_smallwebrtc_on_lan_port():
    compose = (ROOT / "compose.yaml").read_text()
    override = (ROOT / "compose.ubuntu-max.yaml").read_text()
    assert "image: pipecat-lan:consolidated-20261128" in compose
    assert "- webrtc" in compose or "- -t" in compose
    assert "--host" in override and "${PIPECAT_HOST:-10.0.0.30}" in override
    assert "${PIPECAT_PORT:-8186}" in override


def test_first_run_example_matches_default_voice_route(monkeypatch):
    from dotenv import dotenv_values
    from config import Settings

    example = dotenv_values(ROOT / ".env.example")
    assert example["LITELLM_API_KEY"] == ""
    for key in example:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LITELLM_API_KEY", "fixture")
    monkeypatch.setenv("TTS_INSTRUCTIONS", example["TTS_INSTRUCTIONS"])
    defaults = Settings.from_env()
    for key, value in example.items():
        if key != "LITELLM_API_KEY":
            monkeypatch.setenv(key, value)
    assert Settings.from_env() == defaults


def test_doctor_help_exits_without_probing():
    result = subprocess.run(
        [sys.executable, "tools/doctor.py", "--help"],
        cwd=ROOT, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0
    assert "Usage: python tools/doctor.py" in result.stdout
