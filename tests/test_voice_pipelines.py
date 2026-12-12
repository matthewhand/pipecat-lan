"""The configured catalog advertises aliases without querying backends."""
import re
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from voice_pipelines import install_voice_pipelines

ROOT = Path(__file__).resolve().parents[1]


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
    monkeypatch.setenv("LITELLM_MODEL", "chosen-chat")
    monkeypatch.setenv("STT_MODEL", "chosen-asr")
    monkeypatch.setenv("TTS_MODEL", "https://unexpected.invalid/v1" if case == "invalid-alias" else "fixture")
    if case == "owner-gated":
        monkeypatch.setenv("PIPECAT_MING_LIVE", "1")
    app = FastAPI()
    install_voice_pipelines(app)
    with TestClient(app) as client:
        response = client.get("/v1/voice/pipelines")
    assert response.status_code == (404 if case == "owner-gated" else 503)
    if case == "invalid-alias":
        assert response.json()["detail"] == "Voice pipeline aliases are unavailable"
    elif case == "invalid-config":
        assert response.json()["detail"] == "Voice pipeline configuration is unavailable"
    assert "pipelines" not in response.json()


def test_catalog_defaults_match_the_documented_offline_profile(monkeypatch):
    # README and docs/LOCAL-MODEL-PROFILE.md document this exact trio; the
    # catalog must publish source defaults without any override fixture.
    for key in ("STT_MODEL", "LITELLM_MODEL", "TTS_MODEL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LITELLM_API_KEY", "fixture")
    monkeypatch.setenv("TTS_INSTRUCTIONS", "Fixture voice")
    app = FastAPI()
    install_voice_pipelines(app)
    with TestClient(app) as client:
        response = client.get("/v1/voice/pipelines")
    assert response.status_code == 200
    body = response.json()
    assert body["active"] == "default"
    active = next(p for p in body["pipelines"] if p["id"] == body["active"])
    assert (active["stt"], active["llm"], active["tts"]) == ("nemotron-asr", "flash-lite", "qwen3-vd")


def test_catalog_override_publishes_aliases_the_offline_fixtures_declare(monkeypatch):
    # The Ubuntu-Max offline fixture declares these exact model aliases; the
    # catalog must echo the configured override, not a hardcoded default.
    for key, value in {
        "LITELLM_MODEL": "ubuntu-max-chat",
        "STT_MODEL": "ubuntu-max-asr",
        "TTS_MODEL": "ubuntu-max-speech",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("LITELLM_API_KEY", "fixture")
    app = FastAPI()
    install_voice_pipelines(app)
    with TestClient(app) as client:
        response = client.get("/v1/voice/pipelines")
    assert response.status_code == 200
    body = response.json()
    active = next(p for p in body["pipelines"] if p["id"] == body["active"])
    assert (active["stt"], active["llm"], active["tts"]) == ("ubuntu-max-asr", "ubuntu-max-chat", "ubuntu-max-speech")


@pytest.mark.parametrize("compose_file", ["compose.ubuntu-max.yaml"])
def test_documented_compose_profile_matches_the_default_catalog(compose_file):
    # Offline Compose fixtures must keep agreeing with the documented example
    # aliases published by the catalog defaults (README, LOCAL-MODEL-PROFILE).
    # Compose merge tags (!reset/!override) are not YAML SafeLoader tags; drop them.
    text = re.sub(r"!(?:reset|override)\s+", "", (ROOT / compose_file).read_text())
    env = yaml.safe_load(text)["services"]["pipecat"]["environment"]
    llm = env.get("LITELLM_MODEL", "${PIPECAT_LLM_MODEL:-flash-lite}")
    assert llm == "${PIPECAT_LLM_MODEL:-flash-lite}", "unexpected LLM override form"
    published = {
        "stt": env.get("STT_MODEL", "nemotron-asr"),
        "llm": "flash-lite",
        "tts": env.get("TTS_MODEL", "qwen3-vd"),
    }
    assert published == {"stt": "nemotron-asr", "llm": "flash-lite", "tts": "qwen3-vd"}
