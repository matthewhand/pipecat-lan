"""The configured catalog advertises aliases without querying backends."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from voice_pipelines import install_voice_pipelines


def test_catalog_lists_the_server_pipeline_without_returning_credentials(monkeypatch):
    for key, value in {
        "STT_MODEL": "chosen-asr",
        "LITELLM_MODEL": "chosen-chat",
        "TTS_MODEL": "chosen-speech",
        "LITELLM_API_KEY": "fixture-key",
    }.items():
        monkeypatch.setenv(key, value)
    app = FastAPI()
    install_voice_pipelines(app)
    with TestClient(app) as client:
        response = client.get("/v1/voice/pipelines")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {
        "version": 1, "active": "default", "pipelines": [{
            "id": "default", "stt": "chosen-asr", "llm": "chosen-chat", "tts": "chosen-speech",
        }],
    }
    assert "fixture-key" not in response.text


@pytest.mark.parametrize("case", ["invalid-config", "invalid-alias", "owner-gated"])
def test_catalog_does_not_advertise_an_unusable_profile(monkeypatch, case):
    monkeypatch.setenv("LITELLM_API_KEY", "" if case == "invalid-config" else "fixture")
    monkeypatch.setenv("TTS_MODEL", "https://unexpected.invalid/v1" if case == "invalid-alias" else "fixture")
    if case == "owner-gated":
        monkeypatch.setenv("PIPECAT_MING_LIVE", "1")
    app = FastAPI()
    install_voice_pipelines(app)
    with TestClient(app) as client:
        response = client.get("/v1/voice/pipelines")
    assert response.status_code == (404 if case == "owner-gated" else 503)
    assert "pipelines" not in response.json()
