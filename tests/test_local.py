import io
import os
import sys
import wave
from unittest.mock import patch

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from config import Settings, local_url
from hub_tts import MAX_WAV_BYTES, wav_to_pcm

@pytest.mark.parametrize("u", [
    "https://api.openai.com/v1", "http://evil.example/v1",
    "http://8.8.8.8:443/v1", "http://127.0.0.1:8000/v1?token=x",
    "http://user:pass@127.0.0.1:8000/v1",
    "http://0.0.0.0:8000/v1", "http://192.0.0.1:8000/v1",
    "file:///etc/passwd", "http://169.254.1.1:80/v1",
])
def test_no_cloud_urls(u):
    with pytest.raises(ValueError):
        local_url(u, "test")

def test_local_only_urls():
    assert local_url("http://127.0.0.1:8000/v1", "test")
    assert local_url("http://10.0.0.30:8000/v1", "test")

def test_missing_model_rejected():
    with patch.dict(os.environ, {"LITELLM_MODEL":"", "LITELLM_API_KEY":"test"}, clear=True):
        with pytest.raises(ValueError, match="LITELLM_MODEL"):
            Settings.from_env()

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

@pytest.mark.parametrize("cloud_group", ["bonsai", "delegation", "small", "large", "gpt-4.1", "openrouter-nemotron-3.5-lightning", "whisper-local"])
def test_cloud_or_other_llm_groups_fail_closed(cloud_group):
    with patch.dict(os.environ, {"LITELLM_MODEL": cloud_group, "LITELLM_API_KEY": "nonsecret-placeholder"}, clear=True):
        with pytest.raises(ValueError, match="allowlisted"):
            Settings.from_env()

def test_audited_local_model_requires_key():
    with patch.dict(os.environ, {"LITELLM_MODEL": "bonsai-local", "LITELLM_API_KEY": ""}, clear=True):
        with pytest.raises(ValueError, match="LITELLM_API_KEY"):
            Settings.from_env()

def test_audited_local_model_configuration():
    with patch.dict(os.environ, {"LITELLM_MODEL": "bonsai-local", "LITELLM_API_KEY": "fictional-client-key", "TTS_INSTRUCTIONS": "A warm voice"}, clear=True):
        cfg=Settings.from_env()
    assert cfg.llm_model == "bonsai-local"
    assert cfg.llm_url == "http://127.0.0.1:8000/v1"
    assert cfg.stt_url == "http://127.0.0.1:9002/v1"
    assert cfg.hub_url == "http://127.0.0.1:18081/v1"


def test_voice_design_instruction_required():
    with patch.dict(os.environ, {"LITELLM_MODEL": "bonsai-local", "LITELLM_API_KEY": "fictional-key", "TTS_INSTRUCTIONS": ""}, clear=True):
        with pytest.raises(ValueError, match="TTS_INSTRUCTIONS"):
            Settings.from_env()
