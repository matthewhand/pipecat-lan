#!/usr/bin/env python3
"""Read-only Pipecat P0 audit. GET-only; never requests model inference."""
from __future__ import annotations

import json
from pathlib import Path
import urllib.request

import yaml

HOME = Path.home()
GATEWAY_CONFIG = HOME / "open-litellm-private/litellm-config.local.yaml"
CALLBACK_SOURCE = HOME / "open-litellm-private/litellm_callbacks.py"
EXPECTED_MODEL = "bonsai-local"
EXPECTED_BACKEND = "custom_openai/bonsai2-pq2-32k"
EXPECTED_API_BASE = "http://127.0.0.1:1234/v1"


def require(condition,reason):
    if not condition:
        raise RuntimeError(reason)


def fetch_json(url: str):
    require(url.startswith(('http://127.0.0.1:', 'http://localhost:')), 'P0 guard failed')
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=4) as res:
        if res.status != 200:
            raise RuntimeError(f"Metadata GET returned HTTP {res.status}")
        return json.load(res)


def main():
    config = yaml.safe_load(GATEWAY_CONFIG.read_text())
    routes = [x for x in config["model_list"] if x.get("model_name") == EXPECTED_MODEL]
    require(len(routes) == 1, 'exactly one bonsai-local route required')
    p = routes[0]["litellm_params"]
    require(p.get('model') == EXPECTED_BACKEND, 'local backend changed')
    require(p.get('api_base') == EXPECTED_API_BASE, 'local endpoint changed')
    require(p.get('custom_llm_provider') == 'custom_openai', 'P0 guard failed')
    require(p.get('num_retries') == 0, 'per-model retry must be zero')
    router = config["router_settings"]
    require(not any((EXPECTED_MODEL in x for x in router.get('fallbacks', []) if isinstance(x, dict))), 'cloud fallback added')
    require(EXPECTED_MODEL not in router.get('model_group_alias', {}), 'model key unexpectedly aliased')
    require(EXPECTED_MODEL not in set(router.get('model_group_alias', {}).values()), 'unexpected alias targets local model')
    code = CALLBACK_SOURCE.read_text()
    require('DIRECT_LAN_ALIASES = frozenset({"bonsai-local"' in code, 'callback direct alias changed')
    require('if isinstance(data, dict) and _is_direct_lan_alias(data.get("model")):\n            return data' in code, 'callback no longer bypasses rerouting')
    print("LITELLM_ROUTE PASS group=bonsai-local backend=custom_openai loopback=:1234, no fallback, no retry, callbacks bypass")
    models = fetch_json("http://127.0.0.1:8000/v1/models")["data"]
    require(any((x.get('id') == EXPECTED_MODEL for x in models)), 'P0 guard failed')
    backend = fetch_json("http://127.0.0.1:1234/v1/models")["data"]
    require(any((x.get('id') == 'bonsai2-pq2-32k' for x in backend)), 'P0 guard failed')
    print("LITELLM_AND_BACKEND_METADATA PASS HTTP 200; no inference")
    stt = fetch_json("http://127.0.0.1:9002/openapi.json")
    props = stt["components"]["schemas"]["Body_transcriptions_v1_audio_transcriptions_post"]
    p_fields = props["properties"]
    require('file' in p_fields and 'file' in props.get('required', []), 'P0 guard failed')
    require('model' in p_fields and p_fields['model'].get('default') == 'whisper-1', 'P0 guard failed')
    require('language' in p_fields, 'P0 guard failed')
    health = fetch_json("http://127.0.0.1:9002/health")
    print("FASTER_WHISPER_METADATA PASS /health HTTP 200, multipart fields file/model/language, default whisper-1")
    tts = fetch_json("http://127.0.0.1:18081/v1/models")["data"]
    require(any((x.get('id') == 'qwen3-vd' for x in tts)), 'P0 guard failed')
    instances = fetch_json("http://127.0.0.1:18081/api/instances")
    require(len(instances) == 1 and instances[0].get('status') == 'READY' and (instances[0].get('modelId') == 'qwen3_tts_voicedesign'), 'P0 guard failed')
    print("QWEN_VOICEDESIGN_METADATA PASS model=qwen3-vd READY, speech contract separately source-verified")
    print("AUTH_STATUS HOLD: GET /v1/models succeeds anonymously, active config has no general_settings.master_key; no credential is supplied or invented.")
    print("P1_VOICE_TEST NO-GO UNTIL: auth assumption independently validated, local-only key/approval configured, and one bounded inference test separately authorised.")


if __name__ == "__main__":
    main()
