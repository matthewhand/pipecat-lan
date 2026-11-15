"""Dependency readiness endpoint (source-only slice).

Metadata reachability only; never asserts speech readiness.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import time
from typing import Any, Callable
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
    normalized = [x.rstrip("/") for x in arr]
    if len(set(normalized)) != len(normalized):
        return None, "invalid_targets"
    if any(not _valid_url(x) for x in arr):
        return None, "invalid_targets"
    return list(arr), "ok"


async def _check_one(client, url: str) -> bool:
    try:
        async with asyncio.timeout(TOTAL_TIMEOUT):
            async with client.stream("GET", url.rstrip("/") + "/models", headers={"Accept-Encoding": "identity"}) as r:
                if r.status_code != 200:
                    return False
                ce = r.headers.get("content-encoding")
                if ce is not None and ce.lower() not in ("", "identity"):
                    return False
                cl = r.headers.get("content-length")
                if cl is not None:
                    try:
                        if int(cl) > RESPONSE_LIMIT:
                            return False
                    except ValueError:
                        return False
                body = bytearray()
                async for chunk in r.aiter_bytes(chunk_size=4096):
                    body.extend(chunk)
                    if len(body) > RESPONSE_LIMIT:
                        return False
                raw = bytes(body)
    except Exception:
        return False
    try:
        data = json.loads(raw)
    except Exception:
        return False
    models = data.get("data") if isinstance(data, dict) else None
    if not isinstance(models, list) or not models:
        return False
    for m in models:
        if not isinstance(m, dict):
            return False
        mid = m.get("id")
        if not isinstance(mid, str) or not mid:
            return False
    return True


def install_readiness(app: FastAPI, *, client_factory=None, clock=None, env_snapshot=None) -> None:
    if client_factory is None:
        import httpx
        def client_factory():
            return httpx.AsyncClient(follow_redirects=False, trust_env=False)
    if clock is None:
        clock = time.monotonic
    if env_snapshot is None:
        env_snapshot = os.environ.get("PIPECAT_READINESS_LLM_URLS")

    urls, reason_config = _load_urls_from_raw(env_snapshot)
    lock = asyncio.Lock()
    cache: dict[str, Any] = {"ts": 0.0, "data": None}

    async def _run_checks() -> dict[str, Any]:
        if urls is None:
            return {"scope": "llm_backend_metadata", "status": "unknown",
                    "reason": "missing_targets" if reason_config == "missing_targets" else "invalid_targets",
                    "dependencies": []}
        async with client_factory() as client:
            results = await asyncio.gather(*[_check_one(client, u) for u in urls])
        all_ok = all(results)
        if all_ok:
            status = "unknown"
            reason = "effective_route_unverified"
        else:
            status = "unavailable"
            reason = "backend_unavailable"
        deps = [{"label": f"llm_backend_{i}", "status": "available" if ok else "unavailable"}
                for i, ok in enumerate(results)]
        return {"scope": "llm_backend_metadata", "status": status,
                "reason": reason, "dependencies": deps}

    async def _readiness() -> JSONResponse:
        async with lock:
            now = clock()
            if cache["data"] is not None and (now - cache["ts"]) < CACHE_TTL:
                data = cache["data"]
            else:
                data = await _run_checks()
                cache["ts"] = clock()
                cache["data"] = data
        return JSONResponse(data, status_code=503)

    @app.get("/readiness")
    async def readiness():
        return await _readiness()
