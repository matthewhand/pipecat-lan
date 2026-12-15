"""Offline contracts for the local browser entry point and its asset lifecycle."""
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_recovery_evidence_guide_links_to_synthetic_receipt():
    guide = "docs/BROWSER-RECOVERY-EVIDENCE.md"
    receipt = "receipts/local-voice-first-run.json"
    assert f"]({guide})" in (ROOT / "README.md").read_text(encoding="utf-8")
    text = (ROOT / guide).read_text(encoding="utf-8")
    assert f"]({receipt})" in text
    assert (ROOT / "docs" / receipt).is_file()


def test_recovery_evidence_template_defaults_to_not_run():
    guide = (ROOT / "docs/BROWSER-RECOVERY-EVIDENCE.md").read_text(encoding="utf-8")
    _, _, section = guide.partition("## Copyable recovery template\n")
    _, fence, block = section.partition("```text\n")
    assert fence
    lines = block.split("```", 1)[0].splitlines()
    headers = ["Source revision: <revision>",
               "Browser family and major version or fixture: <browser or fixture>",
               "Evidence type: <synthetic or approved live observation>"]
    for header in headers:
        assert header in lines
    # Content-driven: outcomes follow the last header field, wherever it is.
    outcomes = lines[max(lines.index(header) for header in headers) + 1:]
    assert outcomes
    assert all(line.endswith(": not_run") for line in outcomes if line)
    assert sum(line.endswith(": not_run") for line in outcomes) >= 3


def test_readme_roadmap_marks_mocked_first_run_receipt_complete():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    _, _, roadmap = readme.partition("## Roadmap and handoff\n")
    entry, = (line for line in roadmap.splitlines() if "[#56]" in line)
    assert entry.startswith("- [x] ")
    assert "](docs/receipts/local-voice-first-run.json)" in entry
    assert "mocked browser APIs in Node" in entry
    assert "historical Chromium fake-mic screenshot" in entry
    assert "Neither verifies physical audio playback or a spoken turn" in entry


def test_readme_distinguishes_historical_counts_from_current_verification():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    _, _, rest = readme.partition("## Historical live status (2026-10-26)\n")
    status = rest.split("\n## ", 1)[0]
    assert "[3 December 2026 source receipt](docs/receipts/ming-owner-gate-20261203.json)" in status
    assert "historical offline snapshot" in status
    assert "](#first-run-on-the-development-host)" in status
    assert "not evidence of physical voice acceptance" in status


def test_readme_documents_node_prerequisite_for_browser_checks():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    _, _, rest = readme.partition("## First run on the development host\n")
    offline = rest.split("\n### ", 1)[0]
    assert "node --version" in offline
    assert "node --test tests/local_voice_client.cjs" in offline
    assert "pytest skips the browser lifecycle and receipt check" in offline
    assert "not evidence of live voice acceptance" in offline


def test_readme_documents_read_only_receipt_verification():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    preview = readme.split("## Browser preview\n", 1)[1].split("\n## ", 1)[0]
    assert "tests/test_local_voice_page.py::test_browser_cancellation_and_playback_contracts" in preview
    assert "byte for byte without overwriting" in preview
    assert "Node.js" in preview
    assert "Regenerate only after an intentional change" in preview


def test_local_page_shares_one_set_of_voice_controls():
    """Changing layout must keep the current call and the same consent input."""
    from html.parser import HTMLParser

    class Elements(HTMLParser):
        def __init__(self):
            super().__init__()
            self.by_id = {}
            self.assets = []

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if element_id := attrs.get("id"):
                assert element_id not in self.by_id
                self.by_id[element_id] = attrs
            if tag in {"link", "script"}:
                self.assets.append(attrs.get("src") or attrs.get("href"))

    page = Elements()
    page.feed((ROOT / "clients/local/index.html").read_text(encoding="utf-8"))
    controls = page.by_id
    assert set(page.assets) == {"data:,", "voice.css", "voice.js"}
    actions = [key for key in controls if key in {"connect", "record-transcript", "play"}]
    assert actions == ["connect", "record-transcript", "play"]
    assert controls["status"]["data-state"] == "idle"
    for name in ("status", "turn-notice", "playback-notice"):
        assert controls[name]["role"] == "status"
    assert controls["connect"]["aria-describedby"] == "status"
    assert controls["play"]["aria-describedby"] == "playback-notice"
    assert "hidden" in controls["play"] and "hidden" in controls["record-option"]
    assert "checked" not in controls["record-transcript"]
    assert controls["record-transcript"]["aria-describedby"] in controls
    assert controls["record-transcript"]["aria-labelledby"] in controls
    assert "autoplay" in controls["reply"]


def test_runner_mounts_local_voice_assets():
    # Run the actual entry point with the listen step replaced by ASGI requests.
    probe = """
import os
import runpy
from fastapi.testclient import TestClient
from pipecat.runner import run

def check_routes():
    os.environ.pop("PIPECAT_RECORDINGS_HUB_URL", None)
    with TestClient(run.app) as client:
        redirect = client.get('/local', follow_redirects=False)
        assert redirect.status_code in {301, 302, 307, 308}
        assert redirect.headers['location'].endswith('/local/')
        page = client.get('/local/')
        assert page.status_code == 200
        assert 'id="connect"' in page.text
        assert 'id="record-option" hidden' in page.text
        assert client.get('/local/recordings-config').json() == {'enabled': False}
        os.environ['PIPECAT_RECORDINGS_HUB_URL'] = 'http://127.0.0.1:18081'
        assert client.get('/local/recordings-config').json() == {'enabled': True}
        for asset, media_type in [('voice.js', 'javascript'), ('voice.css', 'text/css')]:
            assert asset in page.text
            response = client.get('/local/' + asset)
            assert response.status_code == 200
            assert media_type in response.headers['content-type']
        assert client.get('/local/bot.py').status_code == 404

run.main = check_routes
runpy.run_path('bot.py', run_name='__main__')
"""
    subprocess.run([sys.executable, "-c", probe], cwd=ROOT, check=True, timeout=30)
    assert "COPY clients/local/ ./clients/local/" in (ROOT / "Dockerfile").read_text()


def test_browser_cancellation_and_playback_contracts():
    node = shutil.which("node")
    if node is None:
        pytest.skip("JavaScript lifecycle fixtures require Node.js")
    subprocess.run([node, "--test", "tests/local_voice_client.cjs"], cwd=ROOT,
                   check=True, timeout=15)
    generated = subprocess.check_output([node, "scripts/local_voice_receipt.cjs"],
                                        cwd=ROOT, timeout=15)
    assert generated == (ROOT / "docs/receipts/local-voice-first-run.json").read_bytes(), (
        "Regenerate with node scripts/local_voice_receipt.cjs > docs/receipts/local-voice-first-run.json"
    )
