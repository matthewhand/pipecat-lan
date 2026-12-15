"""Synthetic model-group routing tests: no credentials, network or inference."""
import io
import json
import os
import runpy
import shutil
import traceback
import urllib.request
from pathlib import Path
from unittest.mock import Mock

import pytest

from tools.p0_preflight import inspect_route, route_warnings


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
    for member in config["model_list"]:
        member["litellm_params"]["tpm"] = 0
    detail = inspect_route(config, "tiny")
    assert detail["explicit_unlimited_tpm"] is True
    warnings = route_warnings(detail, context_limit=8192)
    assert any("TPM_HEADROOM_UNLIMITED" in line for line in warnings)
    assert not any("TPM_HEADROOM_UNKNOWN" in line for line in warnings)


@pytest.mark.parametrize("retries", [None, 0, False, -1])
@pytest.mark.parametrize("fallback", [True, False])
def test_retry_count_and_fallback_are_reported_independently(retries, fallback):
    config = synthetic_config(["first"], ["second"])
    if not fallback:
        del config["router_settings"]["fallbacks"]
    if retries is not None:
        config["router_settings"]["num_retries"] = retries
    detail = inspect_route(config, "tiny")
    expected = "0" if type(retries) is int and retries == 0 else "unknown"
    warnings = route_warnings(detail, context_limit=512)
    assert any(f"configured_router_retries={expected}" in line and f"fallback_enabled={fallback}" in line
               for line in warnings)


@pytest.mark.parametrize("cap", [0, 128, 4096])
@pytest.mark.parametrize("missing", [None, False, -1, "unset"])
def test_missing_fallback_limit_is_reported_alongside_known_limit(cap, missing):
    config = synthetic_config(["first"], ["second"])
    config["model_list"][0]["litellm_params"]["tpm"] = cap
    if missing is not None:
        config["model_list"][1]["litellm_params"]["tpm"] = missing
    detail = inspect_route(config, "tiny")
    warnings = route_warnings(detail, context_limit=512)
    assert any("TPM_HEADROOM_UNKNOWN" in line for line in warnings)
    assert not any("TPM_HEADROOM_UNLIMITED" in line for line in warnings)
    assert any("TPM_HEADROOM_CAUTION" in line for line in warnings) == (cap == 128)


def test_fallback_loop_is_bounded_without_infinite_iteration():
    config = synthetic_config(["gemini/model"], ["openrouter/model"])
    config["router_settings"]["fallbacks"].append({"tiny-fallback": ["tiny"]})
    result = inspect_route(config, "tiny")
    assert result["groups"] == ["tiny", "tiny-fallback"]


def test_static_route_accounts_for_aliases_and_all_fallback_classes():
    config = synthetic_config(["local/first"], ["remote/second"])
    router = config["router_settings"]
    router["model_group_alias"].update({"second": "tiny-fallback", "backup": "last"})
    router["fallbacks"] = [
        {"conversational": ["second"]}, {"tiny": ["extra"]}, {"tiny": ["other"]},
        {"*": ["wild"]}, {"second": ["backup"]}, {"last": ["conversational"]},
    ]
    router["context_window_fallbacks"] = [{"tiny-fallback": ["long"]}]
    router["content_policy_fallbacks"] = [{"last": ["policy"]}]
    router["default_fallbacks"] = ["default-group"]
    config["model_list"].append({"model_name": "last", "litellm_params": {"tpm": 42}})
    detail = inspect_route(config, "conversational")
    assert detail["resolved"] == "tiny"
    assert len(detail["groups"]) == 9
    assert set(detail["groups"]) == {
        "tiny", "tiny-fallback", "extra", "other", "wild", "last", "long", "policy", "default-group",
    }
    assert detail["min_explicit_tpm"] == 42
    assert detail["member_counts"]["long"] == 0
    assert any("ROUTE_INCOMPLETE" in w for w in route_warnings(detail, context_limit=512))


def test_other_settings_can_add_conditional_and_default_fallbacks():
    config = synthetic_config([], [])
    config["litellm_settings"] = {
        "default_fallbacks": ["extra"],
        "content_policy_fallbacks": [{"extra": ["policy"]}],
    }
    result = inspect_route(config, "tiny")
    assert result["groups"] == ["tiny", "tiny-fallback", "extra", "policy"]


@pytest.mark.parametrize("field,value", [
    ("fallbacks", [{"tiny": "private-input"}]),
    ("context_window_fallbacks", {"tiny": ["private-input"]}),
    ("content_policy_fallbacks", [{"tiny": [{"model": "private-input"}]}]),
    ("default_fallbacks", "private-input"),
])
def test_unsupported_fallback_shapes_stop_without_echoing_values(field, value):
    config = synthetic_config([], [])
    config["router_settings"][field] = value
    with pytest.raises((RuntimeError, ValueError)) as exc:
        inspect_route(config, "tiny")
    assert "private-input" not in str(exc.value)


def test_downstream_alias_loop_and_oversize_graph_are_rejected():
    config = synthetic_config([], [])
    config["router_settings"]["model_group_alias"] = {"tiny-fallback": "other", "other": "tiny-fallback"}
    with pytest.raises(RuntimeError):
        inspect_route(config, "tiny")
    config["router_settings"] = {"fallbacks": [{"tiny": [f"group-{n}" for n in range(32)]}]}
    with pytest.raises(RuntimeError):
        inspect_route(config, "tiny")


@pytest.fixture
def run_cli(tmp_path, monkeypatch):
    # Mirror the checkout layout and use a fixture .env and HTTP opener.
    tools_dir = tmp_path / "tools"
    tools_dir.mkdir()
    script = tools_dir / "p0_preflight.py"
    shutil.copyfile(Path(__file__).resolve().parents[1] / "tools" / script.name, script)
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

@pytest.mark.parametrize("document", [
    None,
    {"model_list": "private-fixture"},
    {"model_list": ["private-fixture"]},
    {"model_list": [{"model_name": "tiny", "litellm_params": "private-fixture"}]},
    {"router_settings": {"model_group_alias": {"tiny": {"model": "private-fixture"}}}},
])
def test_invalid_route_shapes_return_a_sanitized_error(document):
    with pytest.raises(RuntimeError, match="invalid LiteLLM") as raised:
        inspect_route(document, "tiny")
    assert "private-fixture" not in str(raised.value)


def test_cli_missing_configuration_omits_the_operator_path(run_cli, tmp_path):
    config = tmp_path / "open-litellm-private/litellm-config.local.yaml"
    config.unlink()
    with pytest.raises(RuntimeError, match="cannot read LiteLLM configuration") as raised:
        run_cli({})
    assert str(config) not in "".join(traceback.format_exception(raised.value))


def test_cli_redacts_invalid_routing_yaml(run_cli, tmp_path, capsys):
    config = tmp_path / "open-litellm-private/litellm-config.local.yaml"
    config.write_text("model_list: [private-fixture, }")
    with pytest.raises(RuntimeError, match="invalid LiteLLM configuration") as raised:
        run_cli({})
    rendered = "".join(traceback.format_exception(raised.value))
    captured = capsys.readouterr()
    assert "private-fixture" not in rendered + captured.out + captured.err


def test_cli_lists_known_fallback_when_primary_is_dynamic(run_cli, tmp_path, capsys, default_metadata):
    config = tmp_path / "open-litellm-private/litellm-config.local.yaml"
    config.write_text(
        "model_list: [{model_name: backup}]\n"
        "router_settings: {fallbacks: [{fixture-route: [backup]}]}\n"
    )
    run_cli(default_metadata)
    output = capsys.readouterr().out
    assert "fixture-route:0,backup:1" in output
    assert "ROUTE_INCOMPLETE" in output and "BILLING_HOLD" in output



def test_operator_modules_do_not_change_import_priority():
    import subprocess
    import sys

    code = (
        "import sys; before = sys.path.copy(); "
        "import tools.doctor; import tools.p0_preflight; "
        "assert sys.path == before"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=30)
