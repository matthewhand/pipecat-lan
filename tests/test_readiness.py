import argparse
import asyncio
import json
import os
import pytest
import httpx
import readiness
from fastapi import FastAPI


def make_app():
    return FastAPI()


def req(app, path="/readiness"):
    async def _run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            return await c.get(path)
    return asyncio.run(_run())


@pytest.mark.parametrize("raw", [
    None, "", "notjson", "[]", "[1]", '["x"]', '["http://example.com:80/m"]',
    '["http://127.0.0.1:80/models?x=1"]', '["http://127.0.0.1:80/v1?"]', '["ftp://127.0.0.1:80/"]',
])
def test_invalid_config(raw, monkeypatch):
    if raw is None:
        monkeypatch.delenv("PIPECAT_READINESS_LLM_URLS", raising=False)
    else:
        monkeypatch.setenv("PIPECAT_READINESS_LLM_URLS", raw)
    app = make_app()
    readiness.install_readiness(app)
    r = req(app)
    assert r.status_code == 503
    d = r.json()
    assert d["status"] in ("unknown", "unavailable")


@pytest.mark.parametrize("meta", [
    "http://127.0.0.1:80/", "http://127.0.0.1:80/v1", "http://127.0.0.1:80",
])
def test_valid_single(meta, monkeypatch):
    monkeypatch.setenv("PIPECAT_READINESS_LLM_URLS", json.dumps([meta]))
    app = make_app()
    async def handler(request):
        return httpx.Response(200, json={"data": [{"id": "fake"}]})
    def factory():
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False)
    readiness.install_readiness(app, client_factory=factory)
    r = req(app)
    assert r.status_code == 503
    assert r.json()["status"] == "unknown"


def test_200_success_unknown(monkeypatch):
    monkeypatch.setenv("PIPECAT_READINESS_LLM_URLS", json.dumps(["http://127.0.0.1:80"]))
    app = make_app()
    async def handler(request):
        return httpx.Response(200, json={"data": [{"id": "fake"}]})
    def factory():
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False)
    readiness.install_readiness(app, client_factory=factory)
    r = req(app)
    assert r.status_code == 503
    assert r.json()["status"] == "unknown"


def test_non200_redirect_no_follow(monkeypatch):
    monkeypatch.setenv("PIPECAT_READINESS_LLM_URLS", json.dumps(["http://127.0.0.1:80"]))
    app = make_app()
    async def handler(request):
        return httpx.Response(302, headers={"location": "http://127.0.0.1:80/models"})
    def factory():
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False)
    readiness.install_readiness(app, client_factory=factory)
    r = req(app)
    assert r.json()["status"] == "unavailable"


def test_refused_error(monkeypatch):
    monkeypatch.setenv("PIPECAT_READINESS_LLM_URLS", json.dumps(["http://127.0.0.1:80"]))
    app = make_app()
    async def handler(request):
        raise httpx.ConnectError("refused")
    def factory():
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False)
    readiness.install_readiness(app, client_factory=factory)
    r = req(app)
    assert r.json()["status"] == "unavailable"


def test_timeout(monkeypatch):
    monkeypatch.setenv("PIPECAT_READINESS_LLM_URLS", json.dumps(["http://127.0.0.1:80"]))
    app = make_app()
    async def handler(request):
        await asyncio.sleep(10)
        return httpx.Response(200, json={"data": [{"id": "fake"}]})
    def factory():
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False)
    readiness.install_readiness(app, client_factory=factory)
    monkeypatch.setattr(readiness, "TOTAL_TIMEOUT", 0.01)
    r = req(app)
    assert r.json()["status"] == "unavailable"


def test_oversized(monkeypatch):
    monkeypatch.setenv("PIPECAT_READINESS_LLM_URLS", json.dumps(["http://127.0.0.1:80"]))
    app = make_app()
    big = "x" * (readiness.RESPONSE_LIMIT + 10)
    async def handler(request):
        return httpx.Response(200, json={"data": [{"id": big}]})
    def factory():
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False)
    readiness.install_readiness(app, client_factory=factory)
    r = req(app)
    assert r.json()["status"] == "unavailable"


def test_concurrent_one_upstream(monkeypatch):
    monkeypatch.setenv("PIPECAT_READINESS_LLM_URLS", json.dumps(["http://127.0.0.1:80"]))
    app = make_app()
    calls = {"n": 0}
    async def handler(request):
        calls["n"] += 1
        await asyncio.sleep(0.05)
        return httpx.Response(200, json={"data": [{"id": "fake"}]})
    def factory():
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False)
    readiness.install_readiness(app, client_factory=factory)
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            await asyncio.gather(*[c.get("/readiness") for _ in range(10)])
    asyncio.run(run())
    assert calls["n"] == 1


def test_ttl_expiry_two_calls(monkeypatch):
    monkeypatch.setenv("PIPECAT_READINESS_LLM_URLS", json.dumps(["http://127.0.0.1:80"]))
    app = make_app()
    calls = {"n": 0}
    async def handler(request):
        calls["n"] += 1
        return httpx.Response(200, json={"data": [{"id": "fake"}]})
    def factory():
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False)
    t = [0.0]
    readiness.install_readiness(app, client_factory=factory, clock=lambda: t[0])
    r1 = req(app)
    t[0] = 100.0
    r2 = req(app)
    assert calls["n"] == 2


def test_cancellation_releases_lock(monkeypatch):
    monkeypatch.setenv("PIPECAT_READINESS_LLM_URLS", json.dumps(["http://127.0.0.1:80"]))
    app = make_app()
    async def handler(request):
        await asyncio.sleep(10)
        return httpx.Response(200, json={"data": [{"id": "fake"}]})
    def factory():
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False)
    readiness.install_readiness(app, client_factory=factory)
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            task = asyncio.ensure_future(c.get("/readiness"))
            await asyncio.sleep(0.05)
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
            r = await c.get("/readiness")
            return r
    r = asyncio.run(run())
    assert r.status_code == 503


def test_env_snapshot_fixed(monkeypatch):
    monkeypatch.setenv("PIPECAT_READINESS_LLM_URLS", json.dumps(["http://127.0.0.1:80"]))
    app = make_app()
    snap = os.environ.get("PIPECAT_READINESS_LLM_URLS")
    monkeypatch.setenv("PIPECAT_READINESS_LLM_URLS", json.dumps(["http://127.0.0.1:99"]))
    async def handler(request):
        return httpx.Response(200, json={"data": [{"id": "fake"}]})
    def factory():
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False)
    readiness.install_readiness(app, client_factory=factory, env_snapshot=snap)
    r = req(app)
    assert r.status_code == 503


def test_separate_apps_no_shared_cache(monkeypatch):
    monkeypatch.setenv("PIPECAT_READINESS_LLM_URLS", json.dumps(["http://127.0.0.1:80"]))
    app1 = make_app()
    app2 = make_app()
    calls = {"n": 0}
    async def handler(request):
        calls["n"] += 1
        return httpx.Response(200, json={"data": [{"id": "fake"}]})
    def factory():
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False)
    readiness.install_readiness(app1, client_factory=factory)
    readiness.install_readiness(app2, client_factory=factory)
    req(app1); req(app2)
    assert calls["n"] == 2


def test_status_compatibility_when_backend_refuses():
    import pipecat.runner.run as runner

    def refused(request):
        raise httpx.ConnectError("synthetic refusal")

    app = FastAPI()
    runner._setup_unified_start_route(app, argparse.Namespace(transport="webrtc"), {})
    readiness.install_readiness(
        app,
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(refused)),
        env_snapshot='["http://127.0.0.1:19001/v1"]',
    )

    dependencies = req(app)
    status = req(app, path="/status")
    assert dependencies.status_code == 503
    assert dependencies.json()["status"] == "unavailable"
    assert dependencies.headers["cache-control"] == "no-store"
    assert status.status_code == 200
    assert status.json() == {"status": "ready", "transports": ["webrtc"]}


@pytest.mark.parametrize("url", [
    "localhost:80", "8.8.8.8:80", "10.0.0.1:80", "user:pass@127.0.0.1:80",
    "127.0.0.1:bad", "127.0.0.1:65536", "127.0.0.1", "127.0.0.1:0",
    "127.0.0.1:80/v1;x", "127.0.0.1:80/#x", "https127.0.0.1:80",
])
def test_url_rejections(url):
    assert readiness._valid_url(url) is False

def test_url_ipv6_valid():
    assert readiness._valid_url("http://[::1]:80/") is True


@pytest.mark.parametrize("meta", [
    {}, [], {"data": []}, {"data": [{}]}, {"data": [{"id": 1}]},
    {"data": [{"id": ""}]}, {"data": "bad"},
])
def test_metadata_rejections(meta, monkeypatch):
    monkeypatch.setenv("PIPECAT_READINESS_LLM_URLS", json.dumps(["http://127.0.0.1:19001/v1"]))
    app = make_app()
    async def handler(request):
        assert str(request.url) == "http://127.0.0.1:19001/v1/models"
        assert "authorization" not in request.headers
        assert "cookie" not in request.headers
        assert "proxy-authorization" not in request.headers
        return httpx.Response(200, content=json.dumps(meta).encode())
    def factory():
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False)
    readiness.install_readiness(app, client_factory=factory)
    r = req(app)
    assert r.status_code == 503
    assert r.json()["reason"] == "backend_unavailable"

def test_metadata_rejections_raw(monkeypatch):
    monkeypatch.setenv("PIPECAT_READINESS_LLM_URLS", json.dumps(["http://127.0.0.1:19001/v1"]))
    app = make_app()
    async def handler(request):
        return httpx.Response(200, content=b"bad")
    def factory():
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False)
    readiness.install_readiness(app, client_factory=factory)
    r = req(app)
    assert r.status_code == 503
    assert r.json()["reason"] == "backend_unavailable"


def test_target_limit_and_duplicate():
    urls = [f"http://127.0.0.1:{19000+i}/v1" for i in range(5)] + ["http://127.0.0.1:19000/v1/"]
    raw = json.dumps(urls)
    assert readiness._load_urls_from_raw(raw) == (None, "invalid_targets")


def test_default_factory_settings(monkeypatch):
    saved = httpx.AsyncClient
    observed = []
    calls = []
    async def handler(request):
        calls.append(request)
        assert request.method == "GET"
        assert str(request.url) == "http://127.0.0.1:19001/v1/models"
        assert "authorization" not in request.headers
        assert "cookie" not in request.headers
        return httpx.Response(302, headers={"location": "http://example.invalid/"})
    def wrapped(*args, **kwargs):
        if "transport" not in kwargs:
            observed.append(dict(kwargs))
            kwargs["transport"] = httpx.MockTransport(handler)
        return saved(*args, **kwargs)
    monkeypatch.setattr(httpx, "AsyncClient", wrapped)
    app = FastAPI()
    readiness.install_readiness(app, env_snapshot='["http://127.0.0.1:19001/v1"]')
    response = req(app)
    assert response.status_code == 503
    assert response.json()["status"] == "unavailable"
    assert len(calls) == 1
    assert observed == [{"follow_redirects": False, "trust_env": False}]


@pytest.mark.parametrize("mode", ["oversize", "timeout", "encoded"])
def test_stream_limits_and_cleanup(mode, monkeypatch):
    monkeypatch.setattr(readiness, "TOTAL_TIMEOUT", 0.02)
    closed = []
    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            if mode == "timeout":
                await asyncio.Event().wait()
            for _ in range(18):
                yield b"x" * 4096
        async def aclose(self):
            closed.append(True)
    async def handler(request):
        assert request.method == "GET"
        assert request.headers["accept-encoding"] == "identity"
        return httpx.Response(200, stream=Stream(),
            headers={"content-encoding": "gzip"} if mode == "encoded" else {})
    app = FastAPI()
    readiness.install_readiness(app,
        env_snapshot='["http://127.0.0.1:19001/v1"]',
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    response = req(app)
    assert response.json()["status"] == "unavailable"
    assert closed == [True]


def test_cancel_then_success_and_cache():
    async def run():
        entered = asyncio.Event()
        canceled = asyncio.Event()
        calls = []
        async def handler(request):
            calls.append(request)
            if len(calls) == 1:
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    canceled.set()
            return httpx.Response(200, json={"data": [{"id": "fake"}]})
        app = FastAPI()
        readiness.install_readiness(app,
            env_snapshot='["http://127.0.0.1:19001/v1"]',
            client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as client:
            task = asyncio.create_task(client.get("/readiness"))
            await asyncio.wait_for(entered.wait(), 1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert canceled.is_set()
            result = await asyncio.wait_for(client.get("/readiness"), 1)
            assert result.json()["reason"] == "effective_route_unverified"
            assert result.json()["dependencies"][0]["status"] == "available"
            await client.get("/readiness")
            assert len(calls) == 2
    asyncio.run(run())


def test_snapshot_target_and_ttl_boundary(monkeypatch):
    seen = []
    now = [0.0]
    async def handler(request):
        seen.append(request.url.port)
        return httpx.Response(200, json={"data": [{"id": "fake"}]})
    app = FastAPI()
    monkeypatch.setenv("PIPECAT_READINESS_LLM_URLS", '["http://127.0.0.1:19001/v1"]')
    readiness.install_readiness(app, clock=lambda: now[0],
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    monkeypatch.setenv("PIPECAT_READINESS_LLM_URLS", '["http://127.0.0.1:19002/v1"]')
    req(app)
    now[0] = 4.99
    req(app)
    assert seen == [19001]
    now[0] = 5.0
    req(app)
    assert seen == [19001, 19001]


@pytest.mark.parametrize("urls", [
    ["http://127.0.0.1:19001", "http://127.0.0.1:19001/"],
    ["http://[::1]:19001/v1", "http://[0:0:0:0:0:0:0:1]:19001/v1"],
])
def test_duplicate_normalization(urls):
    assert readiness._load_urls_from_raw(json.dumps(urls)) == (None, "invalid_targets")


@pytest.mark.parametrize("body", [
    b'{"data": [], "data": [{"id": "fake"}]}',
    b'{"data": [{"id": "", "id": "fake"}]}',
    b'{"data": [{"id": "   "}]}',
    b'{"data": [{"id": "fake"}], "extra": NaN}',
])
def test_rejects_ambiguous_metadata(body):
    def handler(request):
        return httpx.Response(200, content=body)

    app = FastAPI()
    readiness.install_readiness(
        app,
        env_snapshot='["http://127.0.0.1:19001/v1"]',
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = req(app)
    assert response.status_code == 503
    assert response.json()["dependencies"] == [
        {"label": "llm_backend_0", "status": "unavailable"},
    ]


def test_target_clients_do_not_share_state():
    clients = []
    observed = []

    async def handler(request):
        observed.append((request.method, str(request.url), dict(request.headers)))
        return httpx.Response(
            200, json={"data": [{"id": "synthetic-id"}]},
            headers={"set-cookie": "probe-cookie=should-not-forward"},
        )

    def factory():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False)
        clients.append(client)
        return client

    app = FastAPI()
    readiness.install_readiness(
        app,
        client_factory=factory,
        env_snapshot='["http://127.0.0.1:19001/v1", "http://127.0.0.1:19002/v1"]',
    )
    response = req(app)

    assert len(clients) == 2 and all(client.is_closed for client in clients)
    assert {(method, url) for method, url, _ in observed} == {
        ("GET", "http://127.0.0.1:19001/v1/models"),
        ("GET", "http://127.0.0.1:19002/v1/models"),
    }
    for _, _, headers in observed:
        assert not {"authorization", "proxy-authorization", "cookie"} & headers.keys()
    assert response.json()["reason"] == "effective_route_unverified"
    assert "synthetic-id" not in response.text
    assert "probe-cookie" not in response.text


def test_probe_setup_failure_is_sanitized():
    def factory():
        raise RuntimeError("private-target-details")

    app = FastAPI()
    readiness.install_readiness(
        app,
        client_factory=factory,
        env_snapshot='["http://127.0.0.1:19001/v1"]',
    )
    response = req(app)
    assert response.status_code == 503
    assert response.json()["status"] == "unavailable"
    assert "private-target-details" not in response.text


def test_stale_refresh_mixed_policy_and_recovery():
    async def run():
        now = [0.0]
        refresh_started = asyncio.Event()
        finish_refresh = asyncio.Event()
        calls = []
        refreshing = False

        async def handler(request):
            calls.append(request.url.port)
            if refreshing and request.url.port == 19001:
                refresh_started.set()
                await finish_refresh.wait()
            if not refreshing and request.url.port == 19002:
                raise httpx.ConnectError("synthetic refusal")
            return httpx.Response(200, json={"data": [{"id": "synthetic-id"}]})

        app = FastAPI()
        readiness.install_readiness(
            app,
            clock=lambda: now[0],
            client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
            env_snapshot='["http://127.0.0.1:19001/v1", "http://127.0.0.1:19002/v1"]',
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            initial = await client.get("/readiness")
            assert initial.status_code == 503
            assert initial.json()["status"] == "unavailable"
            assert [item["status"] for item in initial.json()["dependencies"]] == [
                "available", "unavailable",
            ]

            refreshing = True
            now[0] = readiness.CACHE_TTL
            first = asyncio.create_task(client.get("/readiness"))
            try:
                await asyncio.wait_for(refresh_started.wait(), 1)
                concurrent = await asyncio.wait_for(
                    asyncio.gather(*(client.get("/readiness") for _ in range(8))), 1
                )
                assert all(response.status_code == 503 for response in concurrent)
                assert all(response.json() == {
                    "scope": "llm_backend_metadata",
                    "status": "stale",
                    "reason": "refresh_in_progress",
                    "dependencies": [],
                } for response in concurrent)
            finally:
                finish_refresh.set()
                recovered = await asyncio.wait_for(first, 1)
            assert recovered.status_code == 503
            assert recovered.json()["status"] == "unknown"
            assert recovered.json()["reason"] == "effective_route_unverified"
            assert all(item["status"] == "available" for item in recovered.json()["dependencies"])
            assert (await client.get("/readiness")).json() == recovered.json()
            assert sorted(calls) == [19001, 19001, 19002, 19002]
    asyncio.run(run())


def test_target_loader_returns_normalized_root():
    assert readiness._load_urls_from_raw(
        '["http://127.0.0.1:19001/", "http://[::1]:19002/v1"]'
    ) == (["http://127.0.0.1:19001", "http://[::1]:19002/v1"], "ok")


@pytest.mark.parametrize("mode,code,reason", [
    ("direct", 200, "direct_model_listed"),
    ("wrong-model", 503, "backend_unavailable"),
    ("duplicate", 503, "backend_unavailable"),
    ("gateway", 503, "effective_route_unverified"),
    ("other-root", 503, "effective_route_unverified"),
    ("other-pin", 503, "effective_route_unverified"),
    ("invalid-profile", 503, "effective_route_unverified"),
    ("multiple", 503, "effective_route_unverified"),
    ("unpinned", 503, "effective_route_unverified"),
])
def test_explicit_direct_model_metadata(monkeypatch, mode, code, reason):
    root = "http://127.0.0.1:19001/v1"
    other = "http://127.0.0.1:19002/v1"
    monkeypatch.setattr(os, "environ", {
        "LLM_DIRECT_LOCAL": "0" if mode == "gateway" else "1",
        "LITELLM_API_KEY": "test-only",
        "LITELLM_BASE_URL": other if mode == "other-root" else root,
        "LITELLM_MODEL": "local-model",
        "TTS_INSTRUCTIONS": "" if mode == "invalid-profile" else "Clear voice",
    })
    if mode != "unpinned":
        monkeypatch.setenv("PIPECAT_READINESS_DIRECT_MODEL",
                           "other" if mode == "other-pin" else "local-model")
    calls = []

    def handler(request):
        calls.append(request)
        model = "not-selected" if mode == "wrong-model" else "local-model"
        return httpx.Response(200, json={"data": [{"id": model}] * (2 if mode == "duplicate" else 1)})

    def factory():
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False)

    app = make_app()
    targets = [root, other] if mode == "multiple" else [root]
    readiness.install_readiness(app, client_factory=factory, env_snapshot=json.dumps(targets))
    response = req(app)
    assert response.status_code == code
    assert response.json()["reason"] == reason
    assert response.json()["scope"] == "llm_backend_metadata"
    assert "local-model" not in response.text and "test-only" not in response.text
    assert response.headers["cache-control"] == "no-store"
    assert len(calls) == len(targets)
    assert all(r.method == "GET" and "authorization" not in r.headers for r in calls)
    if code == 200:
        monkeypatch.setenv("LITELLM_MODEL", "different")
        assert req(app).status_code == 503
        assert len(calls) == 1



def test_missing_runtime_settings_disables_direct_model_check(monkeypatch):
    import sys

    monkeypatch.setenv("PIPECAT_READINESS_DIRECT_MODEL", "local-fixture")
    monkeypatch.setitem(sys.modules, "config", None)
    from readiness import _direct_model

    assert _direct_model(["http://127.0.0.1:7171/v1"]) is None
