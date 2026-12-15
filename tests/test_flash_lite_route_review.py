"""Fixture-only validation of the checked-in LiteLLM route review (#124).

Loads docs/receipts/flash-lite-route-review.json — the sanitized
configuration review cited from the README — and pins its unverified
state. The live routing/cost decision remains #55 (owner-only); this
test proves only that the checked-in receipt still says, offline and
without any gateway call, that nothing has been verified, signed off,
or called. It never reads the operator's local LiteLLM config.
"""
import copy
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RECEIPT = ROOT / "docs" / "receipts" / "flash-lite-route-review.json"

# The document is frozen evidence: every key and value below is the
# current checked-in state. Tightening is deliberate; loosening fails.
EXPECTED = {
    "issue": 55,
    "evidence": "configuration_review_only",
    "profile": "Ubuntu-Max",
    "alias": "flash-lite",
    "configured_group": "gemini-3.5-flash-lite",
    "configured_provider": "Gemini",
    "explicit_alias_group_or_wildcard_fallbacks": [],
    "effective_route": "unverified",
    "cost": "unverified",
    "owner_signoff": "pending",
    "model_calls": 0,
    "operator_reference": "mvp-review-e5rb7ivy/flash-lite-review.json",
}
EXPECTED_SHA256 = "96d56154eb13a86d762a09e28bf1828fafec88c859ad839f728033a41fb5a1e2"
ALLOWLIST = frozenset(EXPECTED) | {"sha256"}
FORBIDDEN_KEY_PARTS = ("credential", "transcript", "prompt", "audio", "password",
                       "secret", "token", "api_key", "url", "uri", "endpoint", "host")
_URL_RE = re.compile(r"[a-z][a-z0-9+.-]*://|www\.", re.IGNORECASE)


def validate_route_review(doc):
    """Reject any deviation from the frozen unverified receipt shape."""
    if not isinstance(doc, dict):
        raise ValueError("route review must be a JSON object")
    # Forbidden-name scan first: a smuggled api_key/transcript/audio field
    # must be named as such, not masked by the generic allowlist failure.
    for key in doc:
        lowered = key.lower()
        if any(part in lowered for part in FORBIDDEN_KEY_PARTS):
            raise ValueError(f"forbidden field name: {key}")
    keys = set(doc)
    if keys != ALLOWLIST:
        raise ValueError(f"keys outside allowlist: missing={sorted(ALLOWLIST - keys)} "
                         f"extra={sorted(keys - ALLOWLIST)}")
    for key, expected in EXPECTED.items():
        value = doc[key]
        if isinstance(expected, int) and not isinstance(expected, bool):
            # bool is an int subclass; model_calls must be a real int.
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{key} must be an int, got {type(value).__name__}")
        if value != expected:
            raise ValueError(f"{key} changed: {value!r} != {expected!r}")
    for key, value in doc.items():
        if isinstance(value, str) and _URL_RE.search(value):
            raise ValueError(f"{key} contains a URL: {value!r}")
    digest = doc["sha256"]
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("sha256 must be 64 lowercase hex characters")
    if digest != EXPECTED_SHA256:
        raise ValueError("sha256 digest changed from the checked-in receipt")


def load_receipt():
    return json.loads(RECEIPT.read_text(encoding="utf-8"))


def test_checked_in_route_review_is_the_frozen_unverified_receipt():
    doc = load_receipt()
    validate_route_review(doc)
    # The headline invariants, asserted directly for readable failures:
    assert doc["alias"] == "flash-lite"
    assert doc["effective_route"] == "unverified"
    assert doc["cost"] == "unverified"
    assert doc["owner_signoff"] == "pending"
    assert doc["model_calls"] == 0
    assert doc["explicit_alias_group_or_wildcard_fallbacks"] == []
    assert re.fullmatch(r"[0-9a-f]{64}", doc["sha256"])
    assert doc["sha256"] == EXPECTED_SHA256


def mutate(doc, **changes):
    changed = copy.deepcopy(doc)
    changed.update(changes)
    return changed


# Mutation specs only — documents are built inside the test from the
# loaded receipt, so collection never touches disk (#131 review).
MUTATIONS = [
    pytest.param({"explicit_alias_group_or_wildcard_fallbacks": ["*"]}, id="wildcard-fallback"),
    pytest.param({"explicit_alias_group_or_wildcard_fallbacks": ["gemini-3.5-flash-lite-backup"]},
                 id="explicit-fallback"),
    pytest.param({"model_calls": 1}, id="model-calls-claimed"),
    pytest.param({"model_calls": "0"}, id="model-calls-string"),
    pytest.param({"cost": 0.0}, id="cost-float"),
    pytest.param({"cost": 0}, id="cost-int"),
    pytest.param({"cost": "free"}, id="cost-string"),
    pytest.param({"effective_route": "verified"}, id="route-verified"),
    pytest.param({"owner_signoff": "approved"}, id="signoff-approved"),
    pytest.param({"alias": "flash"}, id="alias-changed"),
    pytest.param({"api_key": "fixture-secret"}, id="smuggled-api-key"),
    pytest.param({"transcript": "fixture words"}, id="smuggled-transcript"),
    pytest.param({"operator_reference": "https://gateway.invalid/review.json"}, id="url-value"),
    pytest.param({"sha256": "0" * 64}, id="digest-tampered"),
    pytest.param({"sha256": "not-hex"}, id="digest-not-hex"),
]


@pytest.mark.parametrize("changes", MUTATIONS)
def test_route_review_validator_rejects_counterexamples(changes):
    with pytest.raises(ValueError):
        validate_route_review(mutate(load_receipt(), **changes))


def test_route_review_validator_requires_exact_key_set():
    doc = load_receipt()
    del doc["cost"]
    with pytest.raises(ValueError, match="allowlist"):
        validate_route_review(doc)
    doc = load_receipt()
    doc["audio_base64"] = "AAAA"
    with pytest.raises(ValueError, match="forbidden"):
        validate_route_review(doc)
