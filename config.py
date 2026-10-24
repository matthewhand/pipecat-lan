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
    if parsed.scheme != "http" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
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
    if parsed.path not in ("", "/", "/v1"):
        raise ValueError(f"{name} must target API root (optional /v1)")
    if not parsed.port:
        raise ValueError(f"{name} must specify a port")
    return value.rstrip("/")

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

    @classmethod
    def from_env(cls):
        llm = local_url(os.getenv("LITELLM_BASE_URL", "http://127.0.0.1:8000/v1"), "LITELLM_BASE_URL")
        stt = local_url(os.getenv("STT_BASE_URL", "http://127.0.0.1:9002/v1"), "STT_BASE_URL")
        hub = local_url(os.getenv("TTS_HUB_BASE_URL", "http://127.0.0.1:18081/v1"), "TTS_HUB_BASE_URL")
        model = model_slug(os.getenv("LITELLM_MODEL", "tiny"))
        key = os.getenv("LITELLM_API_KEY", "").strip()
        if not key:
            raise ValueError("LITELLM_API_KEY must be supplied locally (never committed); authentication mode requires verification")
        tts_model = os.getenv("TTS_MODEL", "qwen3-vd").strip()
        tts_instructions = os.getenv("TTS_INSTRUCTIONS", "").strip()
        if tts_model == "qwen3-vd" and not tts_instructions:
            raise ValueError("VoiceDesign TTS requires nonempty TTS_INSTRUCTIONS")
        return cls(
            llm, model, key, stt,
            os.getenv("STT_MODEL", "whisper-1").strip(),
            hub, tts_model,
            os.getenv("TTS_VOICE", "").strip(),
            tts_instructions
        )
