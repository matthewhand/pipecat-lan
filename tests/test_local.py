import io
import os
import sys
import wave
from unittest.mock import patch

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from config import Settings, local_url, model_slug
from hub_tts import MAX_WAV_BYTES, wav_to_pcm

@pytest.mark.parametrize("u", [
    "https://api.openai.com/v1", "http://evil.example/v1",
    "http://8.8.8.8:443/v1", "http://127.0.0.1:8000/v1?token=x",
    "http://user:pass@127.0.0.1:8000/v1", "http://@127.0.0.1:8000/v1",
    "http://127.0.0.1:8000/v1?", "http://127.0.0.1:8000/v1#",
    "http://0.0.0.0:8000/v1", "http://192.0.0.1:8000/v1",
    "file:///etc/passwd", "http://169.254.1.1:80/v1",
])
def test_no_cloud_urls(u):
    with pytest.raises(ValueError):
        local_url(u, "test")

def test_local_only_urls():
    assert local_url("http://127.0.0.1:8000/v1", "test")
    assert local_url("http://10.0.0.30:8000/v1", "test")

@pytest.mark.parametrize("suffix", ["", "/", "/v1", "/v1/"])
def test_settings_normalize_api_root(suffix):
    with patch.dict(os.environ, {
        "LITELLM_API_KEY": "fixture", "TTS_INSTRUCTIONS": "Fixture voice",
        "TTS_HUB_BASE_URL": "http://127.0.0.1:18081" + suffix,
    }, clear=True):
        assert Settings.from_env().hub_url == "http://127.0.0.1:18081/v1"


def test_default_litellm_slug_is_flash_lite():
    with patch.dict(os.environ, {
        "LITELLM_API_KEY": "fictional-local-client",
        "TTS_INSTRUCTIONS": "A warm voice",
    }, clear=True):
        cfg = Settings.from_env()
    assert cfg.llm_model == "flash-lite"


@pytest.mark.parametrize("role", ["tiny", "small", "delegation", "bonsai", "vision", "new-role-v2", "my_role.4", "test/group"])
def test_generic_model_groups(role):
    with patch.dict(os.environ, {
        "LITELLM_MODEL": role,
        "LITELLM_API_KEY": "fictional-local-client",
        "TTS_INSTRUCTIONS": "A warm voice",
    }, clear=True):
        cfg = Settings.from_env()
    assert cfg.llm_model == role
    assert cfg.llm_url == "http://127.0.0.1:8000/v1"


@pytest.mark.parametrize("role", ["", "   ", "tiny\nmalicious", "bad slug", "https://api.provider/v1", "@provider", "x"*129])
def test_malformed_model_slug_rejected(role):
    with pytest.raises(ValueError, match="LITELLM_MODEL"):
        model_slug(role)


def test_wav_24k_pcm():
    b = io.BytesIO()
    with wave.open(b,"wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000)
        w.writeframes(np.array([0, 100, -200],dtype="<i2").tobytes())
    assert wav_to_pcm(b.getvalue()) == np.array([0,100,-200],dtype="<i2").tobytes()

def test_wav_reject_garbage_and_oversize():
    with pytest.raises(ValueError):
        wav_to_pcm(b"not a wav")
    with pytest.raises(ValueError):
        wav_to_pcm(b"RIFF" + b"Z" * MAX_WAV_BYTES)

def test_missing_local_gateway_client_value_rejected():
    with patch.dict(os.environ, {"LITELLM_MODEL": "tiny", "LITELLM_API_KEY": ""}, clear=True):
        with pytest.raises(ValueError, match="LITELLM_API_KEY"):
            Settings.from_env()


@pytest.mark.parametrize("name", ["STT_MODEL", "TTS_MODEL"])
def test_blank_speech_model_is_rejected(name):
    with patch.dict(os.environ, {"LITELLM_API_KEY": "fixture", "TTS_INSTRUCTIONS": "Fixture", name: " "}, clear=True):
        with pytest.raises(ValueError, match=name):
            Settings.from_env()


def test_tiny_routing_configuration():
    with patch.dict(os.environ, {
        "LITELLM_MODEL": "tiny",
        "LITELLM_API_KEY": "fictional-client-key",
        "TTS_INSTRUCTIONS": "A warm voice",
    }, clear=True):
        cfg = Settings.from_env()
    assert cfg.llm_model == "tiny"
    assert cfg.llm_url == "http://127.0.0.1:8000/v1"
    assert cfg.stt_url == "http://127.0.0.1:18083/v1"
    assert cfg.hub_url == "http://127.0.0.1:18081/v1"


def test_local_profile_defaults_use_benchmarked_models():
    with patch.dict(os.environ, {
        "LITELLM_API_KEY": "fictional-client-key",
        "TTS_INSTRUCTIONS": "A gentle narrator",
    }, clear=True):
        cfg = Settings.from_env()
    assert cfg.llm_model == "flash-lite"
    assert cfg.stt_model == "nemotron-asr"
    assert cfg.stt_url == "http://127.0.0.1:18083/v1"
    assert cfg.tts_model == "qwen3-vd"


def test_voice_design_instruction_required():
    with patch.dict(os.environ, {"LITELLM_MODEL": "tiny", "LITELLM_API_KEY": "fictional-key", "TTS_INSTRUCTIONS": ""}, clear=True):
        with pytest.raises(ValueError, match="TTS_INSTRUCTIONS"):
            Settings.from_env()
