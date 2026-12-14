"""Privacy-safe deployment receipt built from local, non-secret evidence only.

The receipt compares expected and observed source/image identity, effective
local model aliases, and liveness versus backend readiness. It reuses the
readiness contract from PR #3 (metadata reachability only) and never claims
speech readiness. No network calls, model inference, credentials or speech
content are read or emitted.
"""
import re

IDENTITY_FIELDS = ("source_commit", "image_id", "loaded_source_matches")
ALIAS_ROLES = ("stt", "llm", "tts")
READINESS_SCOPES = ("llm_backend_metadata",)
READINESS_STATUSES = ("unknown", "unavailable", "stale", "available")
_SAFE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}$")
_UNSAFE_WORDS = ("key", "secret", "token", "password", "credential")


def _present(value) -> bool:
    return value is not None and str(value).strip() != ""


def _safe(value) -> str:
    if not isinstance(value, str) or not _SAFE_TOKEN.fullmatch(value.strip()):
        return "[redacted]"
    if any(word in value.lower() for word in _UNSAFE_WORDS):
        return "[redacted]"
    return value.strip()


def _classify(missing: list[str], mismatch: list[str], fields: tuple[str, ...]) -> str:
    if mismatch:
        return "drift"
    if not missing:
        return "match"
    if len(missing) == len(fields):
        return "unknown"
    return "partial"


def identity_state(expected: dict, observed: dict | None) -> dict:
    """Compare expected source commit, image id and loaded-source check."""
    if not observed:
        return {"state": "unknown", "differences": list(IDENTITY_FIELDS)}
    missing = [field for field in IDENTITY_FIELDS if not _present(observed.get(field))]
    flag = "loaded_source_matches"
    if flag not in missing and (type(observed[flag]) is not bool or type(expected.get(flag)) is not bool):
        missing.append(flag)
    mismatch = [field for field in IDENTITY_FIELDS
                if field not in missing and observed[field] != expected.get(field)]
    return {"state": _classify(missing, mismatch, IDENTITY_FIELDS),
            "differences": missing + mismatch}


def alias_state(expected: dict, observed: dict | None) -> dict:
    """Report effective local STT/LLM/TTS aliases, redacting unsafe values."""
    effective = {role: _safe(observed.get(role)) if observed else "[not observed]"
                 for role in ALIAS_ROLES}
    if not observed:
        return {"state": "unknown", "effective": effective, "differences": list(ALIAS_ROLES)}
    missing = [role for role in ALIAS_ROLES if not _present(observed.get(role))]
    mismatch = [role for role in ALIAS_ROLES
                if role not in missing and observed[role] != expected.get(role)]
    return {"state": _classify(missing, mismatch, ALIAS_ROLES),
            "effective": effective, "differences": missing + mismatch}


def readiness_state(liveness: bool | None, readiness: dict | None) -> dict:
    """Keep liveness separate from backend metadata readiness (PR #3 contract)."""
    if liveness is True:
        live = "healthy"
    elif liveness is False:
        live = "unhealthy"
    else:
        live = "unknown"
    if not isinstance(readiness, dict):
        return {"liveness": live, "readiness": "unknown", "scope": "llm_backend_metadata",
                "reason": "no observation", "claims_speech_ready": False}
    scope = readiness.get("scope")
    scope = scope if scope in READINESS_SCOPES else "llm_backend_metadata"
    status = readiness.get("status")
    status = status if status in READINESS_STATUSES else "unknown"
    # A defaulted scope or an unrelated "available" observation is not a direct probe.
    if status == "available" and (
        readiness.get("scope") != "llm_backend_metadata"
        or readiness.get("reason") != "direct_model_listed"
        or readiness.get("dependencies") != [{"label": "llm_backend_0", "status": "available"}]
    ):
        status = "unknown"
    return {"liveness": live, "readiness": status, "scope": scope,
            "reason": _safe(readiness.get("reason")), "claims_speech_ready": False}


def render_receipt(identity: dict, aliases: dict, readiness: dict, *,
                   evidence_date: str = "not recorded") -> str:
    """Render one markdown receipt. Only states and sanitized aliases are included."""
    lines = [
        "# Pipecat deployment receipt",
        "",
        f"Recorded evidence: {_safe(evidence_date)}. Consolidated from local records only;",
        "no live probes, model calls, credentials or speech content are used.",
        "Physical acceptance remains a separate exercise.",
        "",
        "## Source identity",
        f"- State: {identity['state']}",
        f"- Compared fields: {', '.join(IDENTITY_FIELDS)}",
        f"- Differences: {', '.join(identity['differences']) or 'none'}",
        "",
        "## Effective local model aliases",
        f"- State: {aliases['state']}",
        *[f"- {role}: {aliases['effective'][role]}" for role in ALIAS_ROLES],
        "",
        "## Liveness versus backend readiness",
        f"- Liveness: {readiness['liveness']}",
        f"- Readiness: {readiness['readiness']} ({readiness['scope']})",
        f"- Reason: {readiness['reason']}",
        f"- Speech-ready claim: {str(readiness['claims_speech_ready']).lower()}",
        "",
        "Evidence boundary: backend metadata reachability cannot verify the effective",
        "gateway route, fallback policy or speech readiness.",
        "",
    ]
    return "\n".join(lines)
