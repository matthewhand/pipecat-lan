"""The configured catalog advertises aliases without querying backends."""
import re
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from voice_pipelines import install_voice_pipelines

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def standard_voice_profile(monkeypatch):
    # The operator's optional launch profiles can hide discovery or require
    # different aliases. Each case opts in to the profile it exercises.
    for key in ("PIPECAT_MING_LIVE", "MING_PHRASE_STREAMING", "LITELLM_FAIL_FAST", "LLM_DIRECT_LOCAL"):
        monkeypatch.delenv(key, raising=False)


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


@pytest.fixture
def default_catalog_aliases(monkeypatch):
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
    active = [p for p in body["pipelines"] if p["id"] == body["active"]]
    assert len(active) == 1
    return tuple(active[0][field] for field in ("stt", "llm", "tts"))


def test_catalog_defaults_match_the_documented_offline_profile(default_catalog_aliases):
    assert default_catalog_aliases == ("nemotron-asr", "flash-lite", "qwen3-vd")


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


def test_documented_compose_profile_matches_the_default_catalog(default_catalog_aliases):
    # Read the declared profile without substituting defaults for missing keys.
    text = (ROOT / "compose.ubuntu-max.yaml").read_text(encoding="utf-8")
    profile = yaml.safe_load(re.sub(r"!(?:reset|override)\s+", "", text))
    env = profile["services"]["pipecat"]["environment"]
    match = re.fullmatch(r"\$\{PIPECAT_LLM_MODEL:-([^}]+)\}", env["LITELLM_MODEL"])
    assert match, "expected the documented LLM override and default"
    aliases = (env["STT_MODEL"], match.group(1), env["TTS_MODEL"])
    assert aliases == default_catalog_aliases
