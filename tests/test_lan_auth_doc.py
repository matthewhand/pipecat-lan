"""Fixture-only checks for the LAN auth design document (issue #34)."""
from pathlib import Path

DOC = Path(__file__).resolve().parents[1] / "docs" / "LAN-AUTH-DESIGN.md"


def test_design_doc_is_opt_in_shared_token_default_off():
    text = DOC.read_text(encoding="utf-8")
    assert "shared token" in text.lower()
    assert "PIPECAT_LAN_AUTH=0" in text
    assert "default off" in text.lower()


def test_design_doc_enables_nothing_live_and_contains_no_secret():
    text = DOC.read_text(encoding="utf-8")
    assert "design only" in text.lower()
    assert "nothing enabled" in text.lower()
    assert "hmac.compare_digest" in text
    assert "never committed" in text.lower()
    assert "api_key=" not in text.lower()


def test_raw_wss_checklist_links_to_evidence_and_owner_acceptance():
    docs = DOC.parent
    text = (docs / "RAW-WS-AUTH.md").read_text(encoding="utf-8")
    assert "## Owner approval and rollback checklist" in text
    assert "[owner acceptance (#23)](https://github.com/matthewhand/pipecat-lan-private/issues/23)" in text
    receipt = "receipts/raw_ws_auth_20261203.json"
    assert f"[source receipt]({receipt})" in text
    assert (docs / receipt).is_file()
    readme = (docs.parent / "README.md").read_text(encoding="utf-8")
    assert "(docs/RAW-WS-AUTH.md#owner-approval-and-rollback-checklist)" in readme
