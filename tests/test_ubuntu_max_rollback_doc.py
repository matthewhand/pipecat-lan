"""Fixture-only checks for the Ubuntu-Max WebRTC rollback checklist (issue #65).

These tests read repository files only. They start no service, run no Compose
command, probe no endpoint and make no model call.
"""
import re
from pathlib import Path

DOC = Path(__file__).resolve().parents[1] / "docs" / "UBUNTU-MAX-ROLLBACK.md"


def test_doc_exists_with_owner_approval_gate_section():
    text = DOC.read_text(encoding="utf-8")
    assert "## Owner approval gate" in text
    assert (
        "[owner acceptance (#23)](https://github.com/matthewhand/pipecat-lan-private/issues/23)"
        in text
    )


def test_doc_scopes_rollback_to_pipecat_owned_files():
    text = DOC.read_text(encoding="utf-8")
    # The Pipecat-owned image tag pinned by compose.yaml (read from compose,
    # not a literal, so tag drift in compose fails this test).
    compose = (DOC.parent.parent / "compose.yaml").read_text(encoding="utf-8")
    match = re.search(r"(?m)^\s*image:\s*(\S+)", compose)
    assert match, "compose.yaml must pin an image tag"
    assert match.group(1) in text
    # The Ubuntu-Max override and the ignored, uncommitted .env are called out.
    assert "compose.ubuntu-max.yaml" in text
    assert ".env" in text
    # Shared model gateways must stay untouched during a Pipecat rollback.
    lowered = text.lower()
    assert "shared gateway" in lowered or "shared model service" in lowered


def test_doc_includes_source_only_verification_checklist():
    text = DOC.read_text(encoding="utf-8")
    assert "## Source-only verification checklist" in text
    # Offline, source-side checks only: no live probe is presented as proof.
    assert "pytest -q tests" in text or ".venv/bin/python -m pytest -q tests" in text
    lowered = text.lower()
    assert "no service restart" in lowered or "does not restart" in lowered


def test_readme_links_the_checklist():
    readme = (DOC.parent.parent / "README.md").read_text(encoding="utf-8")
    assert "(docs/UBUNTU-MAX-ROLLBACK.md)" in readme