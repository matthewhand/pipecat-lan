"""Fail-closed LAN-only settings for the Pipecat prototype."""
import ipaddress
import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

# Treat the model as a user-configurable LiteLLM routing group, not a provider.
# Cloud backends are allowed behind the locally addressed gateway. This does
# NOT guarantee that all future members/fallbacks are free or privacy-safe.
MODEL_SLUG_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}\Z")


def model_slug(value: str) -> str:
    model = value.strip()
    if not MODEL_SLUG_PATTERN.fullmatch(model) or "://" in model:
        raise ValueError("LITELLM_MODEL must be a valid nonempty LiteLLM model-group slug")
    return model

def local_url(value: str, name: str) -> str:
    parsed = urlsplit(value)
    if parsed.scheme != "http" or not parsed.hostname or "@" in parsed.netloc or "?" in value or "#" in value:
        raise ValueError(f"{name} must be a plain HTTP LAN URL without credentials, query or fragment")
    try:
        addr = ipaddress.ip_address(parsed.hostname)
    except ValueError as exc:
        raise ValueError(f"{name} requires a literal LAN IP, not DNS") from exc
    allowed = (
        ipaddress.ip_network("127.0.0.0/8"),
        ipaddress.ip_network("10.0.0.0/8"),
        ipaddress.ip_network("172.16.0.0/12"),
        ipaddress.ip_network("192.168.0.0/16"),
        ipaddress.ip_network("::1/128"),
        ipaddress.ip_network("fc00::/7"),
    )
    if not any(addr in net for net in allowed):
        raise ValueError(f"{name} must target RFC1918/RFC4193/loopback only")
    if parsed.path not in ("", "/", "/v1", "/v1/"):
        raise ValueError(f"{name} must target API root (optional /v1)")
    if not parsed.port:
        raise ValueError(f"{name} must specify a port")
    return value.rstrip("/")

def bounded_int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = os.getenv(name, str(default))
    if not raw.isascii() or not raw.isdecimal():
        raise ValueError(f"{name} must be a decimal integer")
    value = int(raw)
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def loopback_api_url(value: str, name: str) -> str:
    """Direct-local mode cannot use DNS or a remote dependency."""
    value = local_url(value, name)
    if not ipaddress.ip_address(urlsplit(value).hostname).is_loopback:
        raise ValueError(f"{name} must use a literal loopback address")
    return value


@dataclass(frozen=True)
class Settings:
    llm_url: str
    llm_model: str
    llm_key: str
    stt_url: str
    stt_model: str
    hub_url: str
    tts_model: str
    tts_voice: str
    tts_instructions: str
    llm_context_tokens: int
    llm_reply_tokens: int
    llm_429_cooldown_seconds: int
    llm_busy_wait_seconds: int
    llm_turn_timeout_seconds: int
    ming_phrase_streaming: bool = False
    llm_direct_local: bool = False
    litellm_fail_fast: bool = False

    @classmethod
    def from_env(cls):
        llm = local_url(os.getenv("LITELLM_BASE_URL", "http://127.0.0.1:8000/v1"), "LITELLM_BASE_URL")
        stt = local_url(os.getenv("STT_BASE_URL", "http://127.0.0.1:18083/v1"), "STT_BASE_URL")
        hub = local_url(os.getenv("TTS_HUB_BASE_URL", "http://127.0.0.1:18081/v1"), "TTS_HUB_BASE_URL")
        llm, stt, hub = (url.removesuffix("/v1") + "/v1" for url in (llm, stt, hub))
        model = model_slug(os.getenv("LITELLM_MODEL", "flash-lite"))
        litellm_fail_fast = flag("LITELLM_FAIL_FAST", False)
        if litellm_fail_fast:
            if model != "local-orchestration":
                raise ValueError("LITELLM_FAIL_FAST requires LITELLM_MODEL=local-orchestration")
            loopback_api_url(llm, "LITELLM_BASE_URL")
        direct_local = flag("LLM_DIRECT_LOCAL", False)
        if direct_local:
            for value, name in ((llm, "LITELLM_BASE_URL"), (stt, "STT_BASE_URL"),
                                (hub, "TTS_HUB_BASE_URL")):
                loopback_api_url(value, name)
        # A documented SDK sentinel, not a credential. Authentication of a
        # different local service must be configured and verified separately.
        key = os.getenv("LITELLM_API_KEY", "local-no-auth" if direct_local else "").strip()
        if not key:
            raise ValueError("LITELLM_API_KEY must be supplied locally (never committed); authentication mode requires verification")
        stt_model = os.getenv("STT_MODEL", "nemotron-asr").strip()
        tts_model = os.getenv("TTS_MODEL", "qwen3-vd").strip()
        if not stt_model or not tts_model:
            raise ValueError("STT_MODEL and TTS_MODEL must be nonempty")
        tts_instructions = os.getenv("TTS_INSTRUCTIONS", "").strip()
        if tts_model == "qwen3-vd" and not tts_instructions:
            raise ValueError("VoiceDesign TTS requires nonempty TTS_INSTRUCTIONS")
        ming_phrase_streaming = flag("MING_PHRASE_STREAMING", False)
        if ming_phrase_streaming and tts_model != "ming3-tts":
            raise ValueError("MING_PHRASE_STREAMING requires TTS_MODEL=ming3-tts")
        if flag("PIPECAT_MING_LIVE", False) and not (ming_phrase_streaming and direct_local):
            raise ValueError("Ming live requires phrase streaming and direct-local mode")
        context_tokens = bounded_int("LLM_CONTEXT_TOKENS", 8192, minimum=2048, maximum=8192)
        reply_tokens = bounded_int("LLM_MAX_REPLY_TOKENS", 512, minimum=32, maximum=512)
        cooldown = bounded_int("LLM_429_COOLDOWN_SECONDS", 60, minimum=30, maximum=300)
        busy_wait = bounded_int("LLM_BUSY_WAIT_SECONDS", 15, minimum=1, maximum=15)
        turn_timeout = bounded_int("LLM_TURN_TIMEOUT_SECONDS", 60, minimum=3, maximum=60)
        if reply_tokens + 1024 >= context_tokens:
            raise ValueError("Voice LLM context too small for output and safety reserves")
        return cls(
            llm, model, key, stt,
            stt_model,
            hub, tts_model,
            os.getenv("TTS_VOICE", "").strip(),
            tts_instructions,
            context_tokens, reply_tokens, cooldown, busy_wait, turn_timeout,
            ming_phrase_streaming, direct_local, litellm_fail_fast,
        )


# Sample rates a Pi's ALSA `arecord`/`aplay` handle natively for S16LE mono.
RAW_WS_SAMPLE_RATES = (8000, 16000, 22050, 24000, 44100, 48000)


def sample_rate(name: str, default: int) -> int:
    raw = os.getenv(name, str(default)).strip()
    if not raw.isascii() or not raw.isdecimal() or int(raw) not in RAW_WS_SAMPLE_RATES:
        raise ValueError(f"{name} must be one of {RAW_WS_SAMPLE_RATES}")
    return int(raw)


def flag(name: str, default: bool) -> bool:
    raw = os.getenv(name, "1" if default else "0").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{name} must be 0/1, true/false, yes/no or on/off")


@dataclass(frozen=True)
class WebSocketAudioSettings:
    """Wire format for the `-t websocket` raw-PCM transport (S16LE mono both ways)."""
    input_sample_rate: int
    output_sample_rate: int
    send_transcripts: bool

    @classmethod
    def from_env(cls):
        return cls(
            sample_rate("RAW_WS_INPUT_SAMPLE_RATE", 16000),
            sample_rate("RAW_WS_OUTPUT_SAMPLE_RATE", 16000),
            flag("RAW_WS_SEND_TRANSCRIPTS", True),
        )
