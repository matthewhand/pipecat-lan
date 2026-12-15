"""Offline replay of fast local STT and TTS timings (issue #125).

No sockets, model calls, or microphone audio. Live loopback measurement
stays in tools/local_latency_benchmark.py and is not invoked here.
"""
import json
import math
import sys
from pathlib import Path

ROLES = ("stt", "tts")
MAX_BUDGET = {"stt": 0.100, "tts": 0.400}
MAX_SAMPLES = 8
MAX_SAMPLE_SECONDS = 30.0
FORBIDDEN_KEYS = frozenset({
    "transcript", "text", "prompt", "api_key", "token", "secret", "password",
    "credential", "audio", "wav", "url", "authorization", "bearer",
})
TOP_FIELDS = frozenset({"samples", "budgets", "source"})
SAMPLE_FIELDS = frozenset({"role", "name", "seconds", "accurate", "repeats"})

HELP = """\
Offline replay of fast local STT and TTS timings. No sockets, model calls, or microphone audio.

Usage: python tools/fast_stt_tts_benchmark.py [--help] FIXTURE.json

FIXTURE.json lists STT and TTS samples only. The command selects the fastest
fully accurate candidate for each role and exits 0 when both medians are
within budget (less than or equal). Budgets cannot exceed 0.100 s (STT) or
0.400 s (TTS). This does not measure the LLM stage, playback, or a live turn.
"""


class FixtureError(ValueError):
    """The timing fixture is not a safe STT/TTS replay."""


def _reject_keys(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or key.lower() in FORBIDDEN_KEYS:
                raise FixtureError("forbidden key")
            _reject_keys(item)
    elif isinstance(value, list):
        for item in value:
            _reject_keys(item)
    elif isinstance(value, str):
        if len(value) > 80 or "://" in value or value.startswith("/"):
            raise FixtureError("unexpected url or path")
    elif value is not None and not isinstance(value, bool) and not isinstance(value, (int, float)):
        raise FixtureError("unexpected value")


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FixtureError("expected number")
    number = float(value)
    if not math.isfinite(number):
        raise FixtureError("non-finite number")
    return number


def _median(samples):
    ordered = sorted(samples)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def _valid_name(name):
    if not isinstance(name, str) or not name or len(name) > 41:
        return False
    if not (name[0].isalnum() and name[0].islower()):
        return False
    return all(char.islower() or char.isdigit() or char in "-_" for char in name)


def load_fixture(document):
    if not isinstance(document, dict):
        raise FixtureError("fixture must be an object")
    _reject_keys(document)
    if set(document) - TOP_FIELDS or "samples" not in document or "budgets" not in document:
        raise FixtureError("unexpected fixture field")
    source = document.get("source", "")
    if not isinstance(source, str):
        raise FixtureError("unexpected fixture field")
    budgets_in = document["budgets"]
    if not isinstance(budgets_in, dict) or set(budgets_in) != set(ROLES):
        raise FixtureError("budgets must name stt and tts")
    budgets = {}
    for role in ROLES:
        budget = _finite(budgets_in[role])
        if not 0 < budget <= MAX_BUDGET[role] + 1e-12:
            raise FixtureError(f"{role} budget exceeds the fast-local ceiling")
        budgets[role] = budget
    samples_in = document["samples"]
    if not isinstance(samples_in, list) or not samples_in:
        raise FixtureError("samples must be a non-empty list")
    samples = []
    for row in samples_in:
        if not isinstance(row, dict) or set(row) != SAMPLE_FIELDS:
            raise FixtureError("sample fields are incomplete")
        role = row["role"]
        if role not in ROLES:
            raise FixtureError("role must be stt or tts")
        if not _valid_name(row["name"]):
            raise FixtureError("invalid candidate name")
        seconds = row["seconds"]
        if not isinstance(seconds, list) or not 1 <= len(seconds) <= MAX_SAMPLES:
            raise FixtureError("seconds must contain 1 to 8 samples")
        timings = []
        for sample in seconds:
            timing = _finite(sample)
            if timing < 0 or timing > MAX_SAMPLE_SECONDS:
                raise FixtureError("timing out of range")
            timings.append(timing)
        repeats = row["repeats"]
        accurate = row["accurate"]
        if isinstance(repeats, bool) or not isinstance(repeats, int) or not 1 <= repeats <= MAX_SAMPLES:
            raise FixtureError("repeats out of range")
        if len(timings) != repeats:
            raise FixtureError("seconds length must equal repeats")
        if isinstance(accurate, bool) or not isinstance(accurate, int) or not 0 <= accurate <= repeats:
            raise FixtureError("accurate out of range")
        samples.append({
            "role": role, "name": row["name"], "seconds": timings,
            "accurate": accurate, "repeats": repeats,
        })
    return {"source": source, "budgets": budgets, "samples": samples}


def evaluate(fixture):
    winners = {}
    missing = []
    for role in ROLES:
        eligible = [row for row in fixture["samples"]
                    if row["role"] == role and row["accurate"] == row["repeats"]]
        if not eligible:
            missing.append(role)
            continue
        winner = min(eligible, key=lambda row: (_median(row["seconds"]), row["name"]))
        median = _median(winner["seconds"])
        budget = fixture["budgets"][role]
        winners[role] = {
            "name": winner["name"], "median": median, "budget": budget,
            "passed": median <= budget,
        }
    ok = not missing and all(item["passed"] for item in winners.values())
    return {"ok": ok, "winners": winners, "missing": missing}


def render(result):
    lines = ["# Fast local STT/TTS budget", ""]
    for role in ROLES:
        item = result["winners"].get(role)
        if item is None:
            lines.append(f"{role} missing")
            continue
        state = "pass" if item["passed"] else "fail"
        lines.append(
            f"{role} {item['name']} median {item['median']:.3f} s "
            f"budget {item['budget']:.3f} s {state}"
        )
    lines.extend(["", "Replay only. No LLM stage, playback, or live turn.", ""])
    return "\n".join(lines)


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if any(arg in ("-h", "--help") for arg in args):
        print(HELP.strip())
        return 0
    if len(args) != 1 or args[0].startswith("-"):
        print(HELP.strip(), file=sys.stderr)
        return 2
    try:
        document = json.loads(Path(args[0]).read_text(encoding="utf-8"))
        result = evaluate(load_fixture(document))
    except json.JSONDecodeError:
        print("fixture rejected: invalid JSON", file=sys.stderr)
        return 1
    except FixtureError as exc:
        print(f"fixture rejected: {exc}", file=sys.stderr)
        return 1
    except OSError:
        print("fixture rejected: unreadable", file=sys.stderr)
        return 1
    sys.stdout.write(render(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
