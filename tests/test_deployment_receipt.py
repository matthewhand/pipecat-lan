"""Fixture-only tests for the privacy-safe deployment receipt (issue #6).

No network, model calls, transcripts, keys or service changes: every state is
built from supplied evidence, including explicit drift and partial/unknown
cases. The readiness contract from PR #3 is reused, not reimplemented.
"""
import pytest

from tools.deployment_receipt import alias_state, identity_state, readiness_state, render_receipt

EXPECTED_IDENTITY = {
    "source_commit": "abc1234",
    "image_id": "sha256:aaaa",
    "loaded_source_matches": True,
}
EXPECTED_ALIASES = {"stt": "whisper-1", "llm": "tiny", "tts": "qwen3-vd"}


def test_identity_reports_match_drift_partial_and_unknown():
    assert identity_state(EXPECTED_IDENTITY, dict(EXPECTED_IDENTITY))["state"] == "match"

    drift = identity_state(EXPECTED_IDENTITY, {**EXPECTED_IDENTITY, "image_id": "sha256:bbbb"})
    assert drift["state"] == "drift"
    assert drift["differences"] == ["image_id"]

    partial = identity_state(EXPECTED_IDENTITY, {"source_commit": "abc1234"})
    assert partial["state"] == "partial"
    assert "image_id" in partial["differences"]

    assert identity_state(EXPECTED_IDENTITY, None)["state"] == "unknown"


@pytest.mark.parametrize(("flag", "state"), [(1, "partial"), ("true", "partial"),
                                             (False, "drift"), (True, "match")])
def test_loaded_source_check_requires_boolean_evidence(flag, state):
    result = identity_state(EXPECTED_IDENTITY, {**EXPECTED_IDENTITY, "loaded_source_matches": flag})
    assert result["state"] == state
    assert result["differences"] == ([] if state == "match" else ["loaded_source_matches"])


def test_alias_state_reports_effective_local_routes():
    assert alias_state(EXPECTED_ALIASES, dict(EXPECTED_ALIASES))["state"] == "match"

    drift = alias_state(EXPECTED_ALIASES, {**EXPECTED_ALIASES, "llm": "other-group"})
    assert drift["state"] == "drift"
    assert drift["differences"] == ["llm"]
    assert drift["effective"]["llm"] == "other-group"

    assert alias_state(EXPECTED_ALIASES, {"stt": "whisper-1"})["state"] == "partial"
    assert alias_state(EXPECTED_ALIASES, None)["state"] == "unknown"


def test_redaction_does_not_hide_drift_and_full_image_ids_are_compared():
    expected = {**EXPECTED_IDENTITY, "image_id": "sha256:" + "a" * 64}
    observed = {**expected, "image_id": "sha256:" + "b" * 64}
    assert identity_state(expected, observed)["differences"] == ["image_id"]
    aliases = alias_state({**EXPECTED_ALIASES, "tts": "secret-a"},
                          {**EXPECTED_ALIASES, "tts": "secret-b"})
    assert aliases["differences"] == ["tts"]
    assert aliases["effective"]["tts"] == "[redacted]"


def test_alias_values_are_redacted_instead_of_leaking_credentials():
    observed = {**EXPECTED_ALIASES, "tts": "voice key=do-not-print secret"}
    state = alias_state(EXPECTED_ALIASES, observed)
    assert state["effective"]["tts"] == "[redacted]"
    assert "do-not-print" not in render_receipt(
        identity_state(EXPECTED_IDENTITY, None), state, readiness_state(None, None),
    )


@pytest.mark.parametrize("status", ["unknown", "unavailable", "stale"])
def test_liveness_and_readiness_never_claim_speech_ready(status):
    readiness = {"scope": "llm_backend_metadata", "status": status, "reason": "observed"}
    state = readiness_state(True, readiness)
    assert state["liveness"] == "healthy"
    assert state["readiness"] == status
    assert state["scope"] == "llm_backend_metadata"
    assert state["claims_speech_ready"] is False

    missing = readiness_state(None, None)
    assert missing["liveness"] == "unknown"
    assert missing["readiness"] == "unknown"
    assert missing["claims_speech_ready"] is False


def test_direct_model_receipt_requires_complete_metadata_evidence():
    observed = {
        "scope": "llm_backend_metadata", "status": "available", "reason": "direct_model_listed",
        "dependencies": [{"label": "llm_backend_0", "status": "available"}],
    }
    receipt = readiness_state(True, observed)
    assert receipt["readiness"] == "available"
    assert receipt["claims_speech_ready"] is False
    for change in ({"scope": None}, {"scope": "speech"}, {"reason": "other"},
                   {"dependencies": []}, {"dependencies": [{"status": "unavailable"}]}):
        assert readiness_state(True, observed | change)["readiness"] == "unknown"


def test_rendered_receipt_consolidates_states_without_secrets():
    identity = identity_state(EXPECTED_IDENTITY, {"source_commit": "abc1234"})
    aliases = alias_state(EXPECTED_ALIASES, EXPECTED_ALIASES)
    readiness = readiness_state(True, {"scope": "llm_backend_metadata", "status": "unknown",
                                       "reason": "effective_route_unverified"})
    text = render_receipt(identity, aliases, readiness, evidence_date="2026-10-26")

    assert "# Pipecat deployment receipt" in text
    assert "2026-10-26" in text
    assert "source identity" in text.lower()
    assert "llm_backend_metadata" in text
    for forbidden in ("api_key", "secret", "transcript", "do-not-print"):
        assert forbidden not in text.lower()
