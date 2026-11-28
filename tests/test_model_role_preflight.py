"""Synthetic model-group routing tests: no credentials, network or inference."""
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
