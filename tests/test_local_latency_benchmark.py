"""Fixture-only tests for the local latency benchmark helpers (issue #8).

No network, microphone, user audio, credentials or live inference here: the
real loopback benchmark lives in scripts/local_latency_benchmark.py.
"""
import re

import pytest

from local_latency_benchmark import (
    LLM_CANDIDATES,
    build_e2e_result,
    build_report,
    normalize_transcript,
    summarize,
    transcript_is_correct,
)

PHRASE = "The front door is closed."


def test_flash_lite_is_the_default_llm_candidate():
    assert LLM_CANDIDATES[0][0] == "flash-lite"
    assert any(name == "bonsai" for name, _ in LLM_CANDIDATES)


def test_transcript_normalization_ignores_punctuation_and_case():
    assert normalize_transcript(PHRASE) == normalize_transcript("the front door is closed")
    assert normalize_transcript("  The   front door  is closed! ") == normalize_transcript(PHRASE)


@pytest.mark.parametrize("text,expected", [
    (PHRASE, True),
    ("The front door is closed", True),
    ("", False),
    ("the back door is closed", False),
])
def test_accuracy_gate_accepts_only_the_synthetic_phrase(text, expected):
    assert transcript_is_correct(text, PHRASE) is expected


def test_summarize_reports_median_min_max():
    assert summarize([0.5, 0.1, 0.3]) == {"median": pytest.approx(0.3),
                                          "min": pytest.approx(0.1),
                                          "max": pytest.approx(0.5)}


def test_end_to_end_target_uses_sum_of_stages():
    fast = build_e2e_result(0.05, 0.5, 0.24, target=1.0)
    assert fast["total"] == pytest.approx(0.79)
    assert fast["meets_target"] is True

    slow = build_e2e_result(0.05, 1.5, 0.24, target=1.0)
    assert slow["total"] == pytest.approx(1.79)
    assert slow["meets_target"] is False


def test_report_is_privacy_safe_and_contains_measured_states():
    candidates = [
        {"name": "nemotron-asr", "role": "stt", "summary": summarize([0.05, 0.04]), "accurate": 4},
        {"name": "qwen3-vd", "role": "tts", "summary": summarize([0.24, 0.26]), "accurate": 4},
    ]
    e2e = build_e2e_result(0.05, 0.5, 0.24)
    report = build_report(candidates, e2e, evidence_date="2026-11-28",
                          notes="secret api_key=do-not-print; transcript: private words")

    assert "nemotron-asr" in report and "qwen3-vd" in report
    assert "0.79" in report and "2026-11-28" in report
    for forbidden in ("do-not-print", "private words", "secret", "api_key"):
        assert forbidden not in report.lower()
    assert re.search(r"# Local model latency", report)
