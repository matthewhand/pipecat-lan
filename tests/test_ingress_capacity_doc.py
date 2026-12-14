"""Fixture-only checks for the raw-PCM ingress capacity decision table (issue #63).

These tests read documentation text and source constants only: no listener,
socket, load test or deployment is involved. They keep the operator table
honest about what source actually enforces today versus what a future ingress
must decide.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "RAW-WS-CAPACITY.md"


def _doc() -> str:
    assert DOC.is_file(), f"{DOC} must exist"
    return DOC.read_text(encoding="utf-8")


def test_doc_is_offline_decision_table_and_links_sources():
    text = _doc().lower()
    assert "source-only" in text or "offline" in text
    # The archived roadmap items the table must cover.
    for topic in ("handshake", "concurrent session", "idle cleanup"):
        assert topic in text, f"decision table must cover {topic}"
    # Source anchors so operators can check claims against code.
    src = _doc()
    assert "client_admission.py" in src
    assert "raw_pcm_serializer.py" in src
    assert "lan_transport.py" in src


def test_doc_states_no_deployment_and_follow_up_relationship():
    text = _doc().lower()
    for boundary in ("no listener", "load test", "ingress change"):
        assert boundary in text, f"must state this work involves no {boundary}"
    # Follow-up to #58 (the auth/rollback checklist), not a prerequisite.
    assert "#58" in _doc()


def test_doc_limits_match_source_constants(monkeypatch):
    monkeypatch.delenv("PIPECAT_ADMISSION_TTL_S", raising=False)
    import client_admission
    import raw_pcm_serializer as rps
    from vision_tool import MAX_IMAGE_BYTES

    src = _doc()
    # Message-size caps enforced by the serializer.
    assert str(rps.MAX_AUDIO_MESSAGE_BYTES) in src  # audio cap constant value
    assert str(rps.MAX_TEXT_MESSAGE_BYTES // (1024 * 1024)) + " MiB" in src
    # The text cap is measured in characters (len(str)), not wire bytes; the
    # qualifier must be on the text-cap row itself, not just anywhere in prose.
    text_row = next(line for line in src.splitlines() if "Text message size" in line)
    assert "characters" in text_row.lower()
    assert f"{MAX_IMAGE_BYTES // 1024} KiB" in src  # image payload cap
    # Admission lease defaults.
    ttl = client_admission._default_ttl()
    gate = client_admission.ClientAdmission(ttl_s=ttl)
    assert int(ttl) == 300 and int(gate.ping_interval_s) == 10
    assert "PIPECAT_ADMISSION_TTL_S" in src


def test_doc_distinguishes_enforced_from_future_ingress():
    text = _doc()
    lower = text.lower()
    # A comparison must separate what source enforces from future ingress duties.
    assert "enforced by the service today" in lower or "what the service enforces today" in lower, \
        "must name enforced limits explicitly"
    # Known future-ingress responsibilities named anywhere in the table.
    for duty in ("handshake bursts", "rate limit", "concurrent session", "open connections", "idle cleanup"):
        assert duty in lower, f"future ingress duties must mention {duty}"


def test_readme_links_capacity_table_from_raw_audio_section():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "(docs/RAW-WS-CAPACITY.md)" in readme or "[capacity limits]" in readme
