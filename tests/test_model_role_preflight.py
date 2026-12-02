"""Synthetic model-group routing tests: no credentials, network or inference."""
import io
import json
import os
import runpy
import shutil
import urllib.request
from pathlib import Path
from unittest.mock import Mock

import pytest

from p0_preflight import inspect_route, route_warnings


def synthetic_config(primary, fallback):
    return {
        "model_list": [
            {"model_name": "tiny", "litellm_params": {"model": model}}
            for model in primary
        ] + [
            {"model_name": "tiny-fallback", "litellm_params": {"model": model}}
            for model in fallback
        ],
        "router_settings": {
            "fallbacks": [{"tiny": ["tiny-fallback"]}],
            "model_group_alias": {"conversational": "tiny"},
        },
    }


def test_tiny_alias_is_stable_when_provider_models_rotate():
    a = inspect_route(
        synthetic_config(["groq/first", "gemini/second"], ["openrouter/third"]),
        "tiny",
    )
    b = inspect_route(
        synthetic_config(["nvidia/new-model"], ["cloudflare/new-model"]),
        "tiny",
    )
    assert a["role"] == b["role"] == "tiny"
    assert a["groups"] == b["groups"] == ["tiny", "tiny-fallback"]
    assert a["member_counts"] == {"tiny": 2, "tiny-fallback": 1}
    assert b["member_counts"] == {"tiny": 1, "tiny-fallback": 1}
    assert a["fallback_exists"] and b["fallback_exists"]


def test_alias_resolves_without_hardcoding_provider():
    result = inspect_route(
        synthetic_config(["gemini/new-version"], ["openrouter/rotated"]),
        "conversational",
    )
    assert result["role"] == "conversational"
    assert result["resolved"] == "tiny"
    assert result["groups"] == ["tiny", "tiny-fallback"]


def test_dynamic_database_role_is_flagged_not_misrepresented_as_verified():
    result = inspect_route(
        {"model_list": [], "router_settings": {"fallbacks": []}},
        "new-generic-role",
    )
    assert result["config_found"] is False
    assert result["member_counts"] == {"new-generic-role": 0}


def test_inspect_route_reports_router_retries_and_explicit_tpm():
    config = synthetic_config(["gemini/model"], ["openrouter/model"])
    config["router_settings"]["num_retries"] = 2
    config["model_list"][0]["litellm_params"]["tpm"] = 3000
    result = inspect_route(config, "tiny")
    assert result["router_retries"] == 2
    assert result["min_explicit_tpm"] == 3000


def test_route_warnings_flag_retry_and_tpm_headroom():
    detail = {"router_retries": 2, "fallback_exists": True, "min_explicit_tpm": 3000}
    warnings = route_warnings(detail, context_limit=8192)
    assert any("ROUTER_RETRY_CAUTION" in line for line in warnings)
    assert any("TPM_HEADROOM_CAUTION" in line for line in warnings)

    unknown = route_warnings({**detail, "min_explicit_tpm": None}, context_limit=512)
    assert any("TPM_HEADROOM_UNKNOWN" in line for line in unknown)


def test_explicit_zero_tpm_is_unlimited_not_unknown():
    config = synthetic_config(["gemini/model"], ["openrouter/model"])
    config["model_list"][0]["litellm_params"]["tpm"] = 0
    detail = inspect_route(config, "tiny")
    assert detail["explicit_unlimited_tpm"] is True
    warnings = route_warnings(detail, context_limit=8192)
    assert any("TPM_HEADROOM_UNLIMITED" in line for line in warnings)
    assert not any("TPM_HEADROOM_UNKNOWN" in line for line in warnings)


def test_fallback_loop_is_bounded_without_infinite_iteration():
    config = synthetic_config(["gemini/model"], ["openrouter/model"])
    config["router_settings"]["fallbacks"].append({"tiny-fallback": ["tiny"]})
    result = inspect_route(config, "tiny")
    assert result["groups"] == ["tiny", "tiny-fallback"]


@pytest.fixture
def run_cli(tmp_path, monkeypatch):
    # Execute the real entry point with a sibling .env and an in-memory HTTP opener.
    script = tmp_path / "p0_preflight.py"
    shutil.copyfile(Path(__file__).resolve().parents[1] / script.name, script)
    monkeypatch.setattr(os, "environ", {"HOME": str(tmp_path), "LITELLM_MODEL": "fixture-route"})
    gateway_config = tmp_path / "open-litellm-private" / "litellm-config.local.yaml"
    gateway_config.parent.mkdir()
    gateway_config.write_text("model_list: [{model_name: fixture-route}]")

    def run(replies, extra_settings=""):
        gateway = "http://127.0.0.1:19000"
        (tmp_path / ".env").write_text(
            f"LITELLM_BASE_URL={gateway}\nLITELLM_MODEL=from-file\n" + extra_settings
        )
        responses = {gateway + "/v1/models": {"data": [{"id": "fixture-route"}]}, **replies}
        visited = []

        def open_fixture(request, timeout):
            assert request.get_method() == "GET" and timeout == 4
            assert request.full_url in responses, f"Unexpected metadata request: {request.full_url}"
            visited.append(request.full_url)
            response = io.BytesIO(json.dumps(responses[request.full_url]).encode())
            response.status = 200
            return response

        monkeypatch.setattr(urllib.request, "build_opener", lambda *args: Mock(open=open_fixture))
        runpy.run_path(str(script), run_name="__main__")
        assert visited == list(responses)

    return run


@pytest.fixture
def default_metadata():
    return {
        "http://127.0.0.1:18083/v1/models": {"data": [{"id": "nemotron-asr"}]},
        "http://127.0.0.1:18081/v1/models": {"data": [{"id": "qwen3-vd"}]},
        "http://127.0.0.1:18081/api/instances": [
            {"status": "READY", "modelId": "qwen3_tts_voicedesign"}
        ],
    }


def test_cli_default_profile(run_cli, default_metadata, capsys):
    run_cli(default_metadata)
    output = capsys.readouterr().out
    assert "STT_METADATA PASS advertised=nemotron-asr" in output
    assert "qwen3-vd READY" in output
    assert "AUTH_HOLD" in output


def test_cli_configured_whisper_and_alternate_tts(run_cli, capsys):
    stt = "http://127.0.0.1:19002"
    tts = "http://127.0.0.1:19003"
    contract = {
        "required": ["file"],
        "properties": {"file": {}, "language": {}, "model": {"default": "whisper-1"}},
    }
    run_cli(
        {
            stt + "/openapi.json": {"components": {"schemas": {
                "Body_transcriptions_v1_audio_transcriptions_post": contract
            }}},
            stt + "/health": {},
            tts + "/v1/models": {"data": [{"id": "fixture-tts"}]},
        },
        f"STT_BASE_URL={stt}/v1/\nSTT_MODEL=whisper-1\nTTS_HUB_BASE_URL={tts}\nTTS_MODEL=fixture-tts\n",
    )
    output = capsys.readouterr().out
    assert "FASTER_WHISPER_METADATA PASS" in output
    assert "TTS_METADATA PASS advertised=fixture-tts" in output
    assert "READY" not in output


@pytest.mark.parametrize(("url", "response", "error"), [
    ("http://127.0.0.1:18083/v1/models", {"data": [{"id": "other"}]}, "STT model 'nemotron-asr'"),
    ("http://127.0.0.1:18081/v1/models", {"data": [{"id": "other"}]}, "TTS model 'qwen3-vd'"),
    ("http://127.0.0.1:18081/api/instances", [{"status": "LOADING"}], "Qwen3 TTS not READY"),
])
def test_cli_rejects_missing_model_or_unready_qwen(run_cli, default_metadata, url, response, error):
    default_metadata[url] = response
    with pytest.raises(RuntimeError, match=error):
        run_cli(default_metadata)


@pytest.mark.parametrize("document", [{}, {"components": {"schemas": []}}])
def test_cli_reports_unusable_whisper_schema(run_cli, document):
    root = "http://127.0.0.1:19002"
    with pytest.raises(RuntimeError, match="STT OpenAPI metadata is missing the transcription schema"):
        run_cli({root + "/openapi.json": document}, f"STT_MODEL=whisper-1\nSTT_BASE_URL={root}\n")
