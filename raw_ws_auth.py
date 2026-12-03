"""Header-only owner authentication for the opt-in raw-PCM WebSocket profile.

Source only: the profile is off by default, reads no credential from Git or
static assets, and does not activate a service, TLS route or token bootstrap.
When enabled it fails closed before WebSocket acceptance, pipeline creation,
media deserialization or provider calls.
"""
from dataclasses import dataclass, field
from functools import wraps
import argparse
import hmac
import os
import re

from config import flag
from owner_access import read_gate_secret

AUTH_FLAG = "PIPECAT_RAW_WS_AUTH"
SECRET_FILE_ENV = "PIPECAT_RAW_WS_GATE_FILE"
_AUTH_HEADER = b"authorization"
_BEARER = b"bearer "
MAX_AUTH_HEADER_BYTES = 512
_HEX_TOKEN = re.compile(rb"[0-9a-f]{64}\Z")
_DENIED_BODY = b'{"detail":"Forbidden"}'
_DENIED_HEADERS = [
    (b"content-type", b"application/json"),
    (b"cache-control", b"no-store"),
    (b"content-length", str(len(_DENIED_BODY)).encode()),
]
_ALLOWED_HTTP = {"/status", "/readiness"}
_BLOCKED_ARGS = ("proxy", "direct", "whatsapp", "uploads_folder", "downloads_folder",
                 "runner_body", "esp32", "moq_connect", "moq_bind", "moq_tls_cert",
                 "moq_tls_key", "moq_tls_insecure", "moq_tls_generate")


@dataclass(frozen=True)
class RawWSAuthSettings:
    secret: bytes = field(repr=False)

    @classmethod
    def from_env(cls):
        """Return settings only for the explicit profile; never fall back to open access."""
        if not flag(AUTH_FLAG, False):
            return None
        if flag("PIPECAT_MING_LIVE", False):
            raise ValueError("Raw-PCM auth cannot be combined with the Ming live profile")
        return cls(read_gate_secret(os.environ.get(SECRET_FILE_ENV, "")))


def authorized(headers, secret: bytes) -> bool:
    """Validate one bounded Authorization: Bearer header in constant time."""
    values = [value for name, value in headers if name.lower() == _AUTH_HEADER]
    if len(values) != 1 or len(values[0]) > MAX_AUTH_HEADER_BYTES:
        return False
    value = values[0]
    if value[:len(_BEARER)].lower() != _BEARER:
        return False
    token = value[len(_BEARER):]
    return bool(_HEX_TOKEN.fullmatch(token)) and hmac.compare_digest(token, secret)


class RawWSAuth:
    """Pure ASGI gate outside runner CORS and every mounted route."""

    def __init__(self, app, *, settings: RawWSAuthSettings):
        self.app = app
        self.settings = settings

    async def __call__(self, scope, receive, send):
        kind = scope["type"]
        if kind not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        if kind == "websocket":
            # No path or query token: URLs leak into logs and client history.
            approved = path == "/ws-client" and not scope.get("query_string")
        else:
            approved = (scope.get("method", "GET") in ("GET", "HEAD")
                        and path.rstrip("/") in _ALLOWED_HTTP)
        if not approved or not authorized(scope.get("headers", ()), self.settings.secret):
            if kind == "websocket":
                await send({"type": "websocket.close", "code": 4403})
            else:
                await send({"type": "http.response.start", "status": 403, "headers": _DENIED_HEADERS})
                await send({"type": "http.response.body", "body": _DENIED_BODY})
            return
        # The runner's one-use session token is a different scheme; never let it
        # see the owner credential as a Bearer token or accept a path/query token.
        child_scope = dict(scope)
        child_scope["headers"] = [
            (name, value) for name, value in scope.get("headers", ())
            if name.lower() != _AUTH_HEADER
        ]
        return await self.app(child_scope, receive, send)


def validate_runner_args(args) -> None:
    """Fail closed before the runner can select other transports or file routes."""
    if getattr(args, "transport", None) != "websocket":
        raise ValueError("Raw-PCM auth requires -t websocket")
    if getattr(args, "ws_auth", "none") != "none":
        raise ValueError("Raw-PCM auth uses an owner Bearer header, not runner session tokens")
    if any(getattr(args, name, None) for name in _BLOCKED_ARGS) or getattr(args, "ice_servers", None):
        raise ValueError("Raw-PCM auth rejects external transports, ICE and file routes")


def install_raw_ws_auth(runner) -> None:
    """Wrap the pinned Pipecat 1.14 runner setup last, then add the ASGI gate."""
    settings = RawWSAuthSettings.from_env()
    if settings is None:
        return
    from importlib.metadata import version
    if version("pipecat-ai") != "1.14.0":
        raise ValueError("Raw-PCM auth requires reviewed Pipecat 1.14.0")
    if getattr(runner, "_raw_ws_auth_installed", False):
        raise ValueError("Raw-PCM auth gate was already installed")
    configure = getattr(runner, "_configure_server_app", None)
    main = getattr(runner, "main", None)
    if not callable(configure) or not callable(main):
        raise ValueError("Unsupported Pipecat runner integration hooks")

    @wraps(main)
    def owned_main(parser=None):
        if parser is not None:
            raise ValueError("Raw-PCM auth requires the reviewed runner argument parser")

        class RawParser(argparse.ArgumentParser):
            def parse_args(self, *args, **kwargs):
                parsed = super().parse_args(*args, **kwargs)
                validate_runner_args(parsed)
                return parsed

        return main(RawParser(description="Pipecat raw-PCM owner-gated runner"))

    @wraps(configure)
    def configure_owned_app(args):
        validate_runner_args(args)
        configure(args)
        from fastapi.exceptions import RequestValidationError
        from fastapi.responses import JSONResponse

        async def invalid_request(request, exc):
            return JSONResponse(status_code=422, content={"detail": "Invalid request"},
                                headers={"Cache-Control": "no-store"})

        runner.app.add_exception_handler(RequestValidationError, invalid_request)
        runner.app.add_middleware(RawWSAuth, settings=settings)
        serve = runner.uvicorn.run

        @wraps(serve)
        def serve_owned(*serve_args, **serve_kwargs):
            # Request URLs can carry private session identifiers or leaked tokens.
            serve_kwargs["access_log"] = False
            serve_kwargs["log_level"] = "warning"
            return serve(*serve_args, **serve_kwargs)

        runner.uvicorn.run = serve_owned

    runner._configure_server_app = configure_owned_app
    runner.main = owned_main
    runner._raw_ws_auth_installed = True
