"""Freeze the published 2026-11-28 pipeline latencies as regression fixtures (#126).

Loads tests/fixtures/published_pipeline_latency.json — the stage triples
recorded in docs/LOCAL-MODEL-PROFILE.md — and recomputes each total with
the existing build_e2e_result helper. The published facts being frozen:
both flash-lite turns missed the 1 s owner target, bonsai missed it by
far more, and flash-lite first-token sits well below bonsai's. Historical
numbers only: no benchmark run, no network call, no inference. The live
routing/cost decision remains #55.
"""
import copy
import json
from pathlib import Path

import pytest

from tools.local_latency_benchmark import build_e2e_result

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "published_pipeline_latency.json"
STAGE_KEYS = ("stt_seconds", "llm_first_token_seconds", "tts_first_audio_seconds")


def load_fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def result_for_turn(turn, target):
    """Recompute a turn total, refusing incomplete or non-numeric stages.

    A partial stage set must never be markable as meeting the target:
    missing/None/string/negative stages raise instead of totalling.
    """
    values = []
    for key in STAGE_KEYS:
        if key not in turn:
            raise ValueError(f"missing stage {key} in turn {turn.get('label')!r}")
        value = turn[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"stage {key} must be numeric seconds, got {value!r}")
        if value < 0:
            raise ValueError(f"stage {key} must be >= 0, got {value!r}")
        values.append(float(value))
    return build_e2e_result(*values, target=target)


def computed_turns(fixture=None):
    fixture = load_fixture() if fixture is None else fixture
    target = fixture["target_seconds"]
    return [(turn, result_for_turn(turn, target)) for turn in fixture["turns"]]


def test_published_latency_fixture_shape_is_frozen_historical_evidence():
    fixture = load_fixture()
    assert fixture["source"] == "docs/LOCAL-MODEL-PROFILE.md"
    assert fixture["measured"] == "2026-11-28"
    assert fixture["historical"] is True
    assert fixture["target_seconds"] == 1.0
    assert [turn["label"] for turn in fixture["turns"]] == [
        "flash-lite turn 1", "flash-lite turn 2", "bonsai turn 1"]
    for turn in fixture["turns"]:
        assert set(turn) == {"label", "llm", *STAGE_KEYS, "published_total_seconds"}


def test_recomputed_totals_match_published_totals_and_all_miss_target():
    fixture = load_fixture()
    for turn, result in computed_turns(fixture):
        assert result["total"] == pytest.approx(
            turn["published_total_seconds"], abs=1e-9)
        assert result["total"] > fixture["target_seconds"]
        assert result["meets_target"] is False


def test_bonsai_misses_by_more_and_flash_lite_first_token_is_faster():
    fixture = load_fixture()
    by_label = {turn["label"]: (turn, result) for turn, result in computed_turns(fixture)}
    flash = [by_label["flash-lite turn 1"], by_label["flash-lite turn 2"]]
    bonsai_turn, bonsai = by_label["bonsai turn 1"]
    target = fixture["target_seconds"]
    # Bonsai overshoots the target by more than either flash-lite turn.
    for _, flash_result in flash:
        assert (bonsai["total"] - target) > (flash_result["total"] - target)
    # flash-lite first-token (both samples) stays below bonsai's.
    assert max(turn["llm_first_token_seconds"] for turn, _ in flash) \
        < bonsai_turn["llm_first_token_seconds"]


def test_complete_fast_turn_can_meet_target_so_partial_guard_is_about_completeness():
    fast = {"label": "synthetic fast", "llm": "fixture",
            "stt_seconds": 0.05, "llm_first_token_seconds": 0.5,
            "tts_first_audio_seconds": 0.24}
    result = result_for_turn(fast, target=1.0)
    assert result["meets_target"] is True


@pytest.mark.parametrize("dropped", STAGE_KEYS)
def test_partial_stage_set_cannot_be_marked_as_meeting_target(dropped):
    turn = copy.deepcopy(load_fixture()["turns"][0])
    del turn[dropped]
    with pytest.raises(ValueError, match="missing stage"):
        result_for_turn(turn, target=1.0)


@pytest.mark.parametrize("bad", [None, "0.358", -0.1, True])
def test_non_numeric_or_negative_stage_values_are_rejected(bad):
    turn = copy.deepcopy(load_fixture()["turns"][0])
    turn["tts_first_audio_seconds"] = bad
    with pytest.raises(ValueError):
        result_for_turn(turn, target=1.0)
