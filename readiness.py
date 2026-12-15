"""Dependency readiness endpoint (source-only slice).

Metadata reachability only; never asserts speech readiness.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import time
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI
from fastapi.responses import JSONResponse

CACHE_TTL = 5.0
MAX_ENDPOINTS = 4
RESPONSE_LIMIT = 64 * 1024
TOTAL_TIMEOUT = 2.0


def _valid_url(u: Any) -> bool:
    if not isinstance(u, str):
        return False
    if any(c.isspace() or ord(c) < 0x20 for c in u):
        return False
    if "@" in u or "?" in u or "#" in u:
        return False
    try:
        p = urlparse(u)
    except Exception:
        return False
    if p.scheme != "http":
        return False
    if not p.netloc or p.username or p.password:
        return False
    if p.params:
        return False
    host = p.hostname
    if host is None:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if not ip.is_loopback:
        return False
    try:
        port = p.port
    except ValueError:
        return False
    if port is None:
        return False
    try:
        port = int(port)
    except (TypeError, ValueError):
        return False
    if port < 1 or port > 65535:
        return False
    if p.path not in ("", "/", "/v1"):
        return False
    # reject query/fragment already handled; reject controls
    if p.query or p.fragment:
        return False
    return True


def _load_urls_from_raw(raw: str | None) -> tuple[list[str] | None, str]:
    if not raw:
        return None, "missing_targets"
    try:
        arr = json.loads(raw)
    except Exception:
        return None, "invalid_targets"
    if not isinstance(arr, list) or len(arr) == 0 or len(arr) > MAX_ENDPOINTS:
        return None, "invalid_targets"
    if any(not isinstance(x, str) for x in arr):
        return None, "invalid_targets"
    if any(not _valid_url(x) for x in arr):
        return None, "invalid_targets"
    parsed = [urlparse(x) for x in arr]
    targets = {(ipaddress.ip_address(p.hostname), p.port, p.path.rstrip("/")) for p in parsed}
    if len(targets) != len(arr):
        return None, "invalid_targets"
    return [x.rstrip("/") for x in arr], "ok"


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("ambiguous metadata")
        obj[key] = value
    return obj


def _reject_json_constant(value: str) -> None:
    raise ValueError("invalid JSON constant")


def _direct_model(urls: list[str] | None) -> str | None:
    """Require an explicit pin and the same direct endpoint as the voice client."""
    pin = os.environ.get("PIPECAT_READINESS_DIRECT_MODEL")
    if not pin or not urls or len(urls) != 1:
        return None
    try:
        from config import Settings

        cfg = Settings.from_env()
    except (ImportError, ValueError):
        return None
    if (cfg.llm_direct_local and not cfg.litellm_fail_fast
            and cfg.llm_url == urls[0] and cfg.llm_model == pin):
        return pin
    return None


async def _check_one(client_factory, url: str, expected: str | None = None) -> bool:
    try:
        # Each target owns a fresh client. HTTP cookies are not scoped by
        # port, so reusing a client could forward state across loopback peers.
        async with asyncio.timeout(TOTAL_TIMEOUT), client_factory() as client:
            async with client.stream(
                "GET", url + "/models",
                headers={"Accept-Encoding": "identity"},
            ) as response:
                if response.status_code != 200:
                    return False
                encoding = response.headers.get("content-encoding", "")
                if encoding.lower() not in ("", "identity"):
                    return False
                length = response.headers.get("content-length")
                if length is not None and (
                    not length.isascii() or not length.isdecimal() or int(length) > RESPONSE_LIMIT
                ):
                    return False
                body = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=4096):
                    body.extend(chunk)
                    if len(body) > RESPONSE_LIMIT:
                        return False
                if length is not None and len(body) != int(length):
                    return False

        data = json.loads(
            body, object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except Exception:
        # Transport and parser errors may contain endpoint data. Only emit
        # the fixed status; request cancellation is allowed to propagate.
        return False

    models = data.get("data") if isinstance(data, dict) else None
    if not isinstance(models, list) or not models:
        return False
    for model in models:
        model_id = model.get("id") if isinstance(model, dict) else None
        if not isinstance(model_id, str) or not model_id.strip():
            return False
    # A healthy API listing another model cannot satisfy the selected voice profile.
    return expected is None or sum(model["id"] == expected for model in models) == 1


def _result(status: str, reason: str, dependencies: list[dict[str, str]]) -> dict[str, Any]:
    return {
        "scope": "llm_backend_metadata",
        "status": status,
        "reason": reason,
        "dependencies": dependencies,
    }


def install_readiness(app: FastAPI, *, client_factory=None, clock=None, env_snapshot=None) -> None:
    """Register metadata probes. A custom factory supplies a fresh async client context per target."""
    if client_factory is None:
        import httpx

        def client_factory():
            return httpx.AsyncClient(follow_redirects=False, trust_env=False)
    if clock is None:
        clock = time.monotonic
    if env_snapshot is None:
        env_snapshot = os.environ.get("PIPECAT_READINESS_LLM_URLS")

    urls, reason_config = _load_urls_from_raw(env_snapshot)
    expected = _direct_model(urls)
    refresh_lock = asyncio.Lock()
    cached: dict[str, Any] | None = None
    observed_at = 0.0

    async def _run_checks() -> dict[str, Any]:
        if urls is None:
            return _result("unknown", reason_config, [])

        results = await asyncio.gather(*(_check_one(client_factory, url, expected) for url in urls))
        dependencies = [
            {"label": f"llm_backend_{index}", "status": "available" if ok else "unavailable"}
            for index, ok in enumerate(results)
        ]
        if not all(results):
            return _result("unavailable", "backend_unavailable", dependencies)
        if expected:
            return _result("available", "direct_model_listed", dependencies)
        return _result("unknown", "effective_route_unverified", dependencies)

    @app.get("/readiness")
    async def readiness():
        nonlocal cached, observed_at

        # Only a refresh awaits under the lock. Concurrent readers with an
        # expired observation get no old availability claims or extra probe.
        if cached is not None and refresh_lock.locked():
            data = _result("stale", "refresh_in_progress", [])
        else:
            async with refresh_lock:
                age = clock() - observed_at
                if cached is None or not 0 <= age < CACHE_TTL:
                    cached = await _run_checks()
                    observed_at = clock()
                data = cached
        # Never reuse a positive result after the session configuration changes.
        if data["status"] == "available" and _direct_model(urls) != expected:
            data = _result("unknown", "effective_route_unverified", [])
        code = 200 if data["status"] == "available" else 503
        return JSONResponse(data, status_code=code, headers={"Cache-Control": "no-store"})
