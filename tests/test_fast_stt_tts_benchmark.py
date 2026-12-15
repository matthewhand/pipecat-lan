"""Offline replay of the fast local STT/TTS pair (issue #125).

No network, microphone, credentials, or live inference. The loopback
benchmark in tools/local_latency_benchmark.py is not invoked.
"""
import ast
import json
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from tools.fast_stt_tts_benchmark import FixtureError, evaluate, load_fixture, main

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "fast_stt_tts_budget.json"
TOOL = ROOT / "tools" / "fast_stt_tts_benchmark.py"


def _document():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_checked_in_fixture_selects_the_published_fast_pair():
    result = evaluate(load_fixture(_document()))
    assert result["ok"] is True
    assert result["missing"] == []
    assert result["winners"]["stt"]["name"] == "nemotron-asr"
    assert result["winners"]["stt"]["median"] == pytest.approx(0.046)
    assert result["winners"]["tts"]["name"] == "qwen3-vd"
    assert result["winners"]["tts"]["median"] == pytest.approx(0.262)
    names = {row["name"] for row in _document()["samples"]}
    assert {"small", "breeze", "moss-ttsd", "zonos3_mini"} <= names


def test_report_names_winners_and_stays_free_of_speech_or_secrets(capsys):
    assert main([str(FIXTURE)]) == 0
    report = capsys.readouterr().out
    assert "stt nemotron-asr median 0.046 s budget 0.100 s pass" in report
    assert "tts qwen3-vd median 0.262 s budget 0.400 s pass" in report
    assert "Replay only" in report
    for forbidden in ("small", "transcript", "api_key", "flash-lite", "http://", "prompt"):
        assert forbidden not in report.lower()


def test_budget_miss_exits_nonzero(capsys, tmp_path):
    document = _document()
    for row in document["samples"]:
        if row["name"] == "qwen3-vd":
            row["seconds"] = [0.5, 0.5, 0.5, 0.5]
        elif row["name"] == "zonos3_mini":
            row["seconds"] = [0.6, 0.6, 0.6, 0.6]
    result = evaluate(load_fixture(document))
    assert result["ok"] is False
    assert result["winners"]["tts"]["name"] == "qwen3-vd"
    assert result["winners"]["tts"]["passed"] is False
    path = tmp_path / "budget-miss.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    assert main([str(path)]) == 1
    assert "tts qwen3-vd median 0.500 s budget 0.400 s fail" in capsys.readouterr().out


def test_dropped_accuracy_falls_through_to_the_next_accurate_candidate():
    document = _document()
    for row in document["samples"]:
        if row["name"] == "nemotron-asr":
            row["accurate"] = 3
    document["samples"].append({
        "role": "stt", "name": "fixture-stt",
        "seconds": [0.08, 0.08], "accurate": 2, "repeats": 2,
    })
    result = evaluate(load_fixture(document))
    assert result["winners"]["stt"]["name"] == "fixture-stt"
    assert result["ok"] is True

    document["samples"] = [row for row in document["samples"] if row["name"] != "fixture-stt"]
    missed = evaluate(load_fixture(document))
    assert missed["winners"]["stt"]["name"] == "small"
    assert missed["ok"] is False


def test_equal_medians_break_ties_by_name():
    document = _document()
    document["samples"].append({
        "role": "stt", "name": "alpha-asr",
        "seconds": [0.046, 0.046, 0.046, 0.046], "accurate": 4, "repeats": 4,
    })
    assert evaluate(load_fixture(document))["winners"]["stt"]["name"] == "alpha-asr"


def test_secret_like_keys_urls_and_llm_samples_are_rejected():
    secret = _document()
    secret["api_key"] = "fixture-value"
    with pytest.raises(FixtureError, match="forbidden key"):
        load_fixture(secret)
    linked = _document()
    linked["source"] = "http://127.0.0.1/fixture"
    with pytest.raises(FixtureError, match="url"):
        load_fixture(linked)
    llm = _document()
    llm["samples"].append({
        "role": "llm", "name": "flash-lite",
        "seconds": [0.6], "accurate": 1, "repeats": 1,
    })
    with pytest.raises(FixtureError, match="stt or tts"):
        load_fixture(llm)


@pytest.mark.parametrize("mutate, message", [
    (lambda doc: doc["budgets"].__setitem__("stt", 0.101), "ceiling"),
    (lambda doc: doc["samples"][0]["seconds"].__setitem__(0, -0.01), "out of range"),
    (lambda doc: doc["samples"][0].__setitem__("seconds", [float("nan")] * 4), "non-finite"),
    (lambda doc: doc.__setitem__("samples", [row for row in doc["samples"] if row["role"] != "tts"]), "missing"),
])
def test_fixture_guards(mutate, message, capsys, tmp_path):
    document = _document()
    mutate(document)
    if message == "missing":
        result = evaluate(load_fixture(document))
        assert result["ok"] is False and result["missing"] == ["tts"]
        return
    with pytest.raises(FixtureError, match=message):
        load_fixture(document)
    # The CLI must surface the same guard-specific rejection for the
    # mutated document (not a generic downstream error).
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    assert main([str(path)]) == 1
    err = capsys.readouterr().err
    assert err.startswith("fixture rejected: ") and message in err


def test_cli_rejects_invalid_json(capsys, tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("{", encoding="utf-8")
    assert main([str(path)]) == 1
    assert capsys.readouterr().err == "fixture rejected: invalid JSON\n"


def test_help_and_usage_do_not_read_a_fixture(monkeypatch, capsys):
    def blocked(*args, **kwargs):
        raise AssertionError("fixture read")

    monkeypatch.setattr(Path, "read_text", blocked)
    assert main(["--help", "missing.json"]) == 0
    assert "Usage: python tools/fast_stt_tts_benchmark.py" in capsys.readouterr().out
    assert main([]) == 2
    assert main(["--fixture"]) == 2


def test_missing_fixture_is_rejected(capsys):
    assert main(["/tmp/pipecat-issue-125-missing.json"]) == 1
    assert capsys.readouterr().err == "fixture rejected: unreadable\n"


def test_cli_help_and_checked_in_fixture():
    help_run = subprocess.run(
        [sys.executable, str(TOOL), "--help"],
        cwd=ROOT, capture_output=True, text=True, timeout=30, check=False,
    )
    assert help_run.returncode == 0
    assert "No sockets" in help_run.stdout
    replay = subprocess.run(
        [sys.executable, str(TOOL), str(FIXTURE)],
        cwd=ROOT, capture_output=True, text=True, timeout=30, check=False,
    )
    assert replay.returncode == 0
    assert "nemotron-asr" in replay.stdout and "qwen3-vd" in replay.stdout
    assert replay.stderr == ""


def test_module_imports_no_http_client():
    tree = ast.parse(TOOL.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported.isdisjoint({"httpx", "urllib", "socket", "requests"})


def test_replay_does_not_open_a_socket(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("socket opened")

    monkeypatch.setattr(socket, "socket", blocked)
    assert main([str(FIXTURE)]) == 0
