"""Fixture-only checks for the single consolidated deploy configuration."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_ubuntu_max_override_uses_benchmarked_local_profile():
    override = (ROOT / "compose.ubuntu-max.yaml").read_text()
    assert "LITELLM_MODEL: ${PIPECAT_LLM_MODEL:-flash-lite}" in override
    assert "STT_BASE_URL: http://127.0.0.1:18083/v1" in override
    assert "STT_MODEL: nemotron-asr" in override
    assert "TTS_HUB_BASE_URL: http://127.0.0.1:18081/v1" in override
    assert "TTS_MODEL: qwen3-vd" in override


def test_deploy_host_and_port_are_env_configurable():
    override = (ROOT / "compose.ubuntu-max.yaml").read_text()
    assert "PIPECAT_HOST: ${PIPECAT_HOST:-10.0.0.30}" in override
    assert 'PIPECAT_PORT: "${PIPECAT_PORT:-8186}"' in override


def test_healthcheck_covers_pipecat_stt_and_tts():
    override = (ROOT / "compose.ubuntu-max.yaml").read_text()
    assert "healthcheck.py" in override
    script = (ROOT / "healthcheck.py").read_text()
    assert "PIPECAT_PORT" in script
    assert "18083/v1/models" in script
    assert "18081/v1/models" in script


def test_dockerfile_copies_every_runtime_module():
    dockerfile = (ROOT / "Dockerfile").read_text()
    for module in ("bot.py", "client_tools.py", "client_admission.py", "config.py", "healthcheck.py", "hub_tts.py",
                   "lan_transport.py", "raw_pcm_serializer.py", "raw_ws_control.py",
                   "readiness.py", "vision_tool.py", "voice_policy.py", "voice_telemetry.py"):
        assert module in dockerfile, module


def test_single_service_keeps_smallwebrtc_on_lan_port():
    compose = (ROOT / "compose.yaml").read_text()
    override = (ROOT / "compose.ubuntu-max.yaml").read_text()
    assert "image: pipecat-lan:consolidated-20261128" in compose
    assert "- webrtc" in compose or "- -t" in compose
    assert "--host" in override and "${PIPECAT_HOST:-10.0.0.30}" in override
    assert "${PIPECAT_PORT:-8186}" in override
