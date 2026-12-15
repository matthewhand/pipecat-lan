#!/usr/bin/env python3
"""GET-only Pipecat gate: configurable LiteLLM role, STT and TTS metadata.

The gateway can route to cloud inference. This script does not run inference or
infer zero-cost eligibility from provider names or LiteLLM accounting labels.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import urllib.request

if __name__ == "__main__" and not __package__:
    # Script mode only: importers (tests) must not get the checkout root
    # prepended to sys.path (Amazon Q review on #118, applied in #128).
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import yaml
from dotenv import load_dotenv

from config import local_url, model_slug

HOME = Path.home()
GATEWAY_CONFIG = HOME / "open-litellm-private/litellm-config.local.yaml"


def require(condition: bool, reason: str):
    if not condition:
        raise RuntimeError(reason)


class DenyRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), DenyRedirect())


def fetch_json(url: str):
    # GET-only, exactly local/private destination, no redirect to a provider.
    parsed_base, _, _ = url.partition("/v1/")
    if "/v1/" in url:
        root = parsed_base + "/v1"
    else:
        from urllib.parse import urlsplit
        parts = urlsplit(url)
        root = parts.scheme + "://" + parts.netloc
    local_url(root, "P0 metadata destination")
    req = urllib.request.Request(url, method="GET")
    with OPENER.open(req, timeout=4) as res:
        require(res.status == 200, f"Metadata GET returned HTTP {res.status}")
        return json.load(res)


def _route_name(value):
    require(isinstance(value, str), "invalid LiteLLM group name")
    return model_slug(value)


def _fallback_edges(config, router):
    """Union possible destinations. Static configuration cannot predict precedence."""
    edges = {}
    settings = config.get("litellm_settings")
    for section in (router, {} if settings is None else settings):
        require(isinstance(section, dict), "invalid LiteLLM routing settings")
        for field in ("fallbacks", "context_window_fallbacks", "content_policy_fallbacks", "default_fallbacks"):
            entries = section.get(field)
            if entries is None:
                continue
            require(isinstance(entries, list), "invalid LiteLLM fallback list")
            if field == "default_fallbacks":
                entries = [{"*": entries}]
            for entry in entries:
                require(isinstance(entry, dict) and entry, "invalid LiteLLM fallback entry")
                for source, targets in entry.items():
                    source = "*" if source == "*" else _route_name(source)
                    require(isinstance(targets, list), "invalid LiteLLM fallback targets")
                    edges.setdefault(source, []).extend(_route_name(target) for target in targets)
    return edges


def _route_groups(role, aliases, edges):
    """Trace both alias and group edges. Preserve missing static members as zero."""
    pending = [_route_name(role)]
    scheduled = set(pending)
    reachable = []
    fallback_exists = False
    while pending:
        name = pending.pop(0)
        chain = [name]
        while name in aliases:
            require(len(chain) <= 16, "LiteLLM alias depth exceeded")
            name = _route_name(aliases[name])
            require(name not in chain, "cyclic LiteLLM model alias")
            chain.append(name)
        if not reachable:
            chain.append("*")
        if name not in reachable:
            reachable.append(name)
        for source in chain:
            for target in edges.get(source, []):
                fallback_exists = True
                if target not in scheduled:
                    require(len(scheduled) < 32, "unbounded LiteLLM fallback graph")
                    scheduled.add(target)
                    pending.append(target)
    return reachable, fallback_exists


def inspect_route(config, role: str):
    """Return static group/fallback metadata, without pinning a provider."""
    require(isinstance(config, dict), "invalid LiteLLM configuration")
    entries = config.get("model_list", [])
    require(isinstance(entries, list), "invalid LiteLLM model list")
    groups = {}
    for entry in entries:
        require(isinstance(entry, dict), "invalid LiteLLM model entry")
        name = entry.get("model_name")
        if isinstance(name, str):
            groups.setdefault(name, []).append(entry)
    router = config.get("router_settings", {})
    require(isinstance(router, dict), "invalid LiteLLM router settings")
    aliases = router.get("model_group_alias")
    if aliases is None:
        aliases = {}
    require(isinstance(aliases, dict), "invalid LiteLLM alias table")
    reachable, fallback_exists = _route_groups(role, aliases, _fallback_edges(config, router))
    resolved = reachable[0]
    configured_tpms = []
    explicit_unlimited_tpm = False
    # A limit on one deployment tells us nothing about an unconfigured fallback.
    unknown_tpm = any(not groups.get(group) for group in reachable)
    for group in reachable:
        for entry in groups.get(group, []):
            params = entry.get("litellm_params", {})
            require(isinstance(params, dict), "invalid LiteLLM model parameters")
            tpm = params.get("tpm")
            if type(tpm) is int and tpm >= 0:
                if tpm == 0:
                    explicit_unlimited_tpm = True
                else:
                    configured_tpms.append(tpm)
            else:
                unknown_tpm = True
    retries = router.get("num_retries")
    detail = {
        "role": role,
        "resolved": resolved,
        "groups": reachable,
        "member_counts": {g: len(groups.get(g, [])) for g in reachable},
        "config_found": bool(groups.get(resolved, [])),
        "fallback_exists": fallback_exists,
        "router_retries": retries if type(retries) is int and retries >= 0 else None,
        "min_explicit_tpm": min(configured_tpms) if configured_tpms else None,
        "explicit_unlimited_tpm": explicit_unlimited_tpm,
        "unknown_tpm": unknown_tpm,
    }
    # Provider pricing cannot be established from static LiteLLM config, even
    # if the group is called "tiny" or provider names include ":free".
    return detail


def route_warnings(detail: dict, *, context_limit: int) -> list[str]:
    """Report gateway retry/fallback and explicit TPM headroom without inference."""
    warnings = []
    if any(count == 0 for count in detail.get("member_counts", {}).values()):
        warnings.append("ROUTE_INCOMPLETE: a possible group has no static members. Verify runtime routing.")
    retries = detail.get("router_retries")
    fallback = detail.get("fallback_exists", False)
    count = "unknown" if retries is None else str(retries)
    warnings.append(
        f"ROUTER_RETRY_CAUTION: configured_router_retries={count} fallback_enabled={fallback}. "
        "Pipecat max_retries=0 does not disable gateway retries or fallbacks."
    )
    tpm = detail.get("min_explicit_tpm")
    if tpm is not None and context_limit >= tpm:
        warnings.append(
            f"TPM_HEADROOM_CAUTION: configured_context_ceiling={context_limit} "
            f"lowest_explicit_route_tpm={tpm}; full-context requests can approach/exceed minute quota"
        )
    unlimited = detail.get("explicit_unlimited_tpm")
    if detail.get("unknown_tpm") or (tpm is None and not unlimited):
        warnings.append("TPM_HEADROOM_UNKNOWN: at least one possible route has no known TPM limit")
    elif tpm is None:
        warnings.append("TPM_HEADROOM_UNLIMITED: all listed members explicitly configure tpm=0")
    return warnings


def service_root(name: str, default: str) -> str:
    return local_url(os.getenv(name, default), name).removesuffix("/v1")


def check_advertised(root: str, model: str, stage: str) -> None:
    require(bool(model), f"{stage} model must be nonempty")
    models = fetch_json(root + "/v1/models").get("data", [])
    require(any(item.get("id") == model for item in models),
            f"{stage} model {model!r} is not advertised")


def check_whisper(root: str) -> None:
    stt = fetch_json(root + "/openapi.json")
    try:
        schema = stt["components"]["schemas"]["Body_transcriptions_v1_audio_transcriptions_post"]
        fields = schema["properties"]
    except (KeyError, TypeError):
        raise RuntimeError("STT OpenAPI metadata is missing the transcription schema or its properties") from None
    require(isinstance(fields, dict), "STT transcription properties must be an object")
    required = schema.get("required", [])
    require(isinstance(required, list) and "file" in required and "file" in fields,
            "STT file upload contract changed")
    model = fields.get("model")
    require(isinstance(model, dict) and model.get("default") == "whisper-1", "STT model default changed")
    require("language" in fields, "STT language contract changed")
    fetch_json(root + "/health")
    print("FASTER_WHISPER_METADATA PASS multipart file/model/language, default whisper-1")


def main():
    gateway = service_root("LITELLM_BASE_URL", "http://127.0.0.1:8000/v1") + "/v1"
    role = model_slug(os.getenv("LITELLM_MODEL", "flash-lite"))
    published = fetch_json(gateway + "/models")
    require(any(x.get("id") == role for x in published.get("data", [])),
            f"Selected LiteLLM role {role!r} is not advertised")
    try:
        config = yaml.safe_load(GATEWAY_CONFIG.read_text(encoding="utf-8"))
    except OSError:
        raise RuntimeError("cannot read LiteLLM configuration") from None
    except (yaml.YAMLError, UnicodeError):
        # Parser exceptions can contain excerpts from the operator configuration.
        raise RuntimeError("invalid LiteLLM configuration") from None
    detail = inspect_route(config, role)
    print(f"LITELLM_ROLE PASS slug={role} local_gateway={gateway} (GET /models only)")
    counts = ",".join(f"{group}:{size}" for group, size in detail["member_counts"].items())
    print(f"LITELLM_CONFIG_ROUTE OBSERVED groups={counts}")
    if not detail["config_found"]:
        print("LITELLM_CONFIG_ROUTE CAUTION: role advertised at runtime but absent from static group map; check database aliases")
    print("BILLING_HOLD: LiteLLM may send requests to cloud providers; zero-cost eligibility of all selected/fallback members is UNVERIFIED")
    for warning in route_warnings(detail, context_limit=int(os.getenv("LLM_CONTEXT_TOKENS", "8192"))):
        print(warning)

    stt_root = service_root("STT_BASE_URL", "http://127.0.0.1:18083/v1")
    stt_model = os.getenv("STT_MODEL", "nemotron-asr").strip()
    if stt_model == "whisper-1":
        check_whisper(stt_root)
    else:
        check_advertised(stt_root, stt_model, "STT")
        print(f"STT_METADATA PASS advertised={stt_model}")

    tts_root = service_root("TTS_HUB_BASE_URL", "http://127.0.0.1:18081/v1")
    tts_model = os.getenv("TTS_MODEL", "qwen3-vd").strip()
    check_advertised(tts_root, tts_model, "TTS")
    if tts_model == "qwen3-vd":
        instances = fetch_json(tts_root + "/api/instances")
        require(len(instances) == 1 and instances[0].get("status") == "READY" and
                instances[0].get("modelId") == "qwen3_tts_voicedesign", "Qwen3 TTS not READY")
        print("QWEN_VOICEDESIGN_METADATA PASS qwen3-vd READY")
    else:
        print(f"TTS_METADATA PASS advertised={tts_model}")
    print("AUTH_HOLD: LiteLLM POST chat authentication not verified via GET-only checks")
    print("P1_INFERENCE NO-GO until billing, auth and bounded real-test approval gates pass")


if __name__ == "__main__":
    # Checkout-root .env explicitly (tools/ has none): deterministic under
    # coverage and foreign cwds, unlike stack-walking dotenv discovery.
    _here = Path(__file__).resolve().parent
    _env = _here / ".env"
    if not _env.exists() and _here.name == "tools":
        _env = _here.parent / ".env"
    load_dotenv(_env, override=False)
    main()
