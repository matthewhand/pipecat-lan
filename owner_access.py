"""Owner ingress gate for the explicitly selected Ming live profile.

The edge authenticates the owner and overwrites a backend-only header. No
browser receives that secret. Legacy profiles do not install this gate.
"""
from dataclasses import dataclass, field
from functools import wraps
import hmac
import os
import re
import stat
import sys
from urllib.parse import urlsplit

from config import flag

GATE_HEADER = b"x-pipecat-owner-gate"
_HEX_SECRET = re.compile(rb"[0-9a-f]{64}\Z")
_SAFE_METRIC = re.compile(
    r"voice_metric processor=[A-Za-z0-9_.:/#-]{1,128} model=[A-Za-z0-9_.:/#-]{1,128} "
    r"metric=(?:TTFBMetricsData|ProcessingMetricsData|TTFAMetricsData|TTFATMetricsData) "
    r"seconds=[0-9]+\.[0-9]{3}\Z")
_SAFE_QUEUE = re.compile(
    r"voice_llm_queue processor=[A-Za-z0-9_.:/#-]{1,128} "
    r"outcome=(?:admitted|timeout) seconds=[0-9]+\.[0-9]{3}\Z")


def prepare_live_environment() -> None:
    """Prevent runner dotenv override before importing any runner module."""
    if flag("PIPECAT_MING_LIVE", False):
        os.environ["PYTHON_DOTENV_DISABLED"] = "1"
        os.environ["OTEL_SDK_DISABLED"] = "true"
        os.environ["OPENAI_LOG"] = ""


def _safe_live_log(record):
    """Keep bounded metrics; framework diagnostics must not carry user text."""
    message = record["message"]
    allowed = ((record["name"] == "voice_telemetry" and _SAFE_METRIC.fullmatch(message))
               or (record["name"] == "voice_policy" and _SAFE_QUEUE.fullmatch(message)))
    if not allowed:
        record["message"] = "voice_runtime level=" + record["level"].name.lower()
    record["exception"] = None
    return True


def configure_live_logging() -> None:
    from loguru import logger
    logger.remove()
    logger.add(sys.stderr, level="INFO", filter=_safe_live_log,
               format="{time:YYYY-MM-DDTHH:mm:ssZZ} | {message}")


def read_gate_secret(path: str) -> bytes:
    """Read one owned 0600 regular file, without following a symlink or FIFO."""
    if not path or not os.path.isabs(path):
        raise ValueError("Owner gate requires an absolute secret-file path")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_uid != os.geteuid() or info.st_size not in (64, 65)):
                raise ValueError("Owner gate secret must be an owned 0600 regular file")
            secret = source.read(66)
    except OSError:
        raise ValueError("Owner gate secret file is unavailable") from None
    if secret.endswith(b"\n"):
        secret = secret[:-1]
    if not _HEX_SECRET.fullmatch(secret):
        raise ValueError("Owner gate secret must contain exactly 64 lowercase hex characters")
    return secret


def validated_origin(value: str) -> bytes:
    try:
        encoded = value.encode("ascii")
        parsed = urlsplit(value)
        port = parsed.port
    except (UnicodeError, ValueError):
        raise ValueError("Owner gate requires one exact HTTPS origin") from None
    if (not value or len(encoded) > 512 or parsed.scheme != "https" or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.path or parsed.query or parsed.fragment
            or "?" in value or "#" in value or "\\" in value
            or any(c <= 32 or c == 127 for c in encoded)
            or (port is not None and not 1 <= port <= 65535)):
        raise ValueError("Owner gate requires one exact HTTPS origin")
    return encoded


@dataclass(frozen=True)
class OwnerGateSettings:
    secret: bytes = field(repr=False)
    origin: bytes

    @classmethod
    def from_env(cls):
        if not flag("PIPECAT_MING_LIVE", False):
            return None
        return cls(
            read_gate_secret(os.environ.get("PIPECAT_OWNER_GATE_FILE", "")),
            validated_origin(os.environ.get("PIPECAT_OWNER_ORIGIN", "")),
        )


class OwnerGate:
    """Pure ASGI gate, deliberately outside runner CORS and all mounted apps."""

    def __init__(self, app, *, settings: OwnerGateSettings):
        self.app = app
        self.settings = settings

    async def __call__(self, scope, receive, send):
        kind = scope["type"]
        if kind not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = scope.get("headers", ())
        tokens = [value for name, value in headers if name.lower() == GATE_HEADER]
        origins = [value for name, value in headers if name.lower() == b"origin"]
        path = scope.get("path", "").rstrip("/")
        method = scope.get("method", "GET")
        # This profile supports only the local WebRTC page. The pinned runner
        # can install Daily, telephony, upload and WS routes regardless of -t.
        read_paths = {"/status", "/readiness", "/local", "/local/index.html",
                      "/local/voice.js", "/local/voice.css"}
        approved_route = (kind == "http" and (
            (method in ("GET", "HEAD") and path in read_paths)
            or (path == "/api/offer" and method in ("POST", "PATCH", "OPTIONS"))))
        need_origin = (kind == "websocket" or method not in ("GET", "HEAD")
                       or path in ("/api/offer", "/start") or path.startswith("/sessions/"))
        permitted = (approved_route and len(tokens) == 1 and len(tokens[0]) == 64
                     and hmac.compare_digest(tokens[0], self.settings.secret)
                     and len(origins) <= 1
                     and (not origins or origins[0] == self.settings.origin)
                     and (not need_origin or len(origins) == 1))
        if not permitted:
            if kind == "websocket":
                await send({"type": "websocket.close", "code": 4403})
            else:
                body = b'{"detail":"Forbidden"}'
                await send({"type": "http.response.start", "status": 403,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"cache-control", b"no-store"),
                                        (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
            return
        child_scope = dict(scope)
        child_scope["headers"] = [
            (name, value) for name, value in headers
            if name.lower() not in (GATE_HEADER, b"authorization")
        ]
        return await self.app(child_scope, receive, send)


def install_owner_gate(runner) -> None:
    """Configure the gate last in pinned Pipecat 1.14's runner setup hook.

The runner otherwise installs CORS and a raw-body validation logger after
bot.py's mounts. The actual runner ordering is covered by an offline test.
"""
    settings = OwnerGateSettings.from_env()
    if settings is None:
        return
    from importlib.metadata import version
    if version("pipecat-ai") != "1.14.0":
        raise ValueError("Ming live runner integration requires reviewed Pipecat 1.14.0")
    from config import Settings
    cfg = Settings.from_env()
    if not cfg.ming_phrase_streaming or not cfg.llm_direct_local:
        raise ValueError("Ming live requires phrase streaming and direct local dependencies")
    if getattr(runner, "_ming_owner_gate_installed", False):
        raise ValueError("Owner gate was already installed")
    configure = getattr(runner, "_configure_server_app", None)
    main = getattr(runner, "main", None)
    if not callable(configure) or not callable(main):
        raise ValueError("Unsupported Pipecat runner integration hooks")

    def validate_args(args, *, before_main=False):
        ice = runner._parse_ice_servers(args.ice_servers) if before_main else args.ice_servers
        blocked_fields = ["proxy", "direct", "whatsapp", "uploads_folder", "downloads_folder",
                          "runner_body", "esp32"]
        if before_main:
            blocked_fields += ["moq_connect", "moq_bind", "moq_tls_cert", "moq_tls_key",
                               "moq_tls_insecure", "moq_tls_generate"]
        if (args.transport != "webrtc" or ice != []
                or any(getattr(args, field, None) for field in blocked_fields)):
            raise ValueError("Ming live requires local WebRTC without external ICE or file routes")

    @wraps(main)
    def owned_main(parser=None):
        if parser is not None:
            raise ValueError("Ming live requires the reviewed runner argument parser")
        import argparse

        class OwnedParser(argparse.ArgumentParser):
            def parse_args(self, *args, **kwargs):
                parsed = super().parse_args(*args, **kwargs)
                # main has early Daily/Vonage returns and file-storage setup
                # before _configure_server_app. Validate before any of them.
                validate_args(parsed, before_main=True)
                return parsed

        return main(OwnedParser(description="Pipecat local Ming runner"))

    @wraps(configure)
    def configure_owned_app(args):
        validate_args(args)
        args.allowed_origins = [settings.origin.decode("ascii")]
        configure(args)
        from fastapi.exceptions import RequestValidationError
        from fastapi.responses import JSONResponse

        async def invalid_request(request, exc):
            return JSONResponse(status_code=422, content={"detail": "Invalid request"},
                                headers={"Cache-Control": "no-store"})

        runner.app.add_exception_handler(RequestValidationError, invalid_request)
        runner.app.add_middleware(OwnerGate, settings=settings)
        configure_live_logging()
        serve = runner.uvicorn.run

        @wraps(serve)
        def serve_owned(*serve_args, **serve_kwargs):
            # Request URLs can contain private session identifiers. Keep
            # Uvicorn access logging off for this explicit live profile.
            serve_kwargs["access_log"] = False
            serve_kwargs["log_level"] = "warning"
            return serve(*serve_args, **serve_kwargs)

        runner.uvicorn.run = serve_owned

    runner._configure_server_app = configure_owned_app
    runner.main = owned_main
    runner._ming_owner_gate_installed = True
