"""Local-only latency benchmark for short-voice replies (issue #8).

The CLI targets loopback services on Ubuntu-Max and uses synthetic fixture
speech. A loopback gateway may still route to a paid or remote provider; verify
its routing and obtain approval before running inference. The report omits
transcripts and credentials.
"""
import argparse
import asyncio
import io
import json
import re
import statistics
import time
import wave
from datetime import date

import httpx

TARGET_SECONDS = 1.0
PHRASE = "The front door is closed."
PROMPT = "Answer with exactly one short word: yes."

STT_CANDIDATES = (
    ("nemotron-asr", 18083, {}),
    ("superwhisper_lite", 18084, {}),
    ("superwhisper_cohere", 18084, {}),
    ("small", 9002, {}),
)
TTS_CANDIDATES = (
    ("qwen3-vd", 18081, {"voice": "", "instructions": "A gentle narrator"}),
    ("zonos3_mini", 29572, {}),
    ("breeze", 18080, {}),
)
LLM_CANDIDATES = (
    ("flash-lite", "http://127.0.0.1:8000/v1/chat/completions"),
    ("bonsai", "http://127.0.0.1:8000/v1/chat/completions"),
)


def normalize_transcript(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9\s]", " ", str(text).lower()).split())


def transcript_is_correct(text: str, expected: str = PHRASE) -> bool:
    return bool(text) and normalize_transcript(text) == normalize_transcript(expected)


def summarize(samples: list[float]) -> dict:
    if not samples:
        return {"median": None, "min": None, "max": None}
    return {"median": statistics.median(samples), "min": min(samples), "max": max(samples)}


def build_e2e_result(stt: float, llm: float, tts: float, *, target: float = TARGET_SECONDS) -> dict:
    total = stt + llm + tts
    return {"stt": stt, "llm": llm, "tts": tts, "total": total,
            "meets_target": total < target, "target": target}


def _sanitize(text: str) -> str:
    blocked = ("api_key", "secret", "token", "password", "credential", "transcript")
    lines = [line for line in str(text).splitlines()
             if not any(word in line.lower() for word in blocked)]
    return "\n".join(lines)


def build_report(candidates: list[dict], e2e: dict, *, evidence_date: str,
                 notes: str = "") -> str:
    lines = [
        "# Local model latency (ubuntu-max)",
        "",
        f"Measured: {_sanitize(evidence_date)}. Loopback services only; synthetic fixture speech.",
        "",
        "## Candidates",
        "",
        "| Role | Model | Median s | Correct/audio |",
        "| --- | --- | ---: | ---: |",
    ]
    for row in candidates:
        lines.append("| {} | {} | {:.3f} | {}/{} |".format(
            row["role"], row["name"], row["summary"]["median"],
            row.get("accurate", row.get("audio", 0)), row.get("repeats", 4),
        ))
    lines += [
        "",
        "## Estimated pipeline latency (STT + first text token + complete WAV)",
        "",
        f"- STT: {e2e['stt']:.3f} s",
        f"- LLM first token: {e2e['llm']:.3f} s",
        f"- TTS complete WAV: {e2e['tts']:.3f} s",
        f"- Total: {e2e['total']:.3f} s (target < {e2e['target']:.3f} s: "
        f"{'met' if e2e['meets_target'] else 'not met'})",
        "",
    ]
    clean_notes = _sanitize(notes)
    if clean_notes:
        lines += [clean_notes, ""]
    return "\n".join(lines)


async def benchmark_stt(client, port: int, model: str, wav_path: str,
                        *, repeats: int = 4) -> dict:
    timings, correct = [], 0
    for _ in range(repeats):
        start = time.monotonic()
        with open(wav_path, "rb") as handle:
            response = await client.post(
                f"http://127.0.0.1:{port}/v1/audio/transcriptions",
                data={"model": model}, files={"file": ("fixture.wav", handle, "audio/wav")},
            )
        response.raise_for_status()
        timings.append(time.monotonic() - start)
        correct += int(transcript_is_correct(response.json().get("text", "")))
    return {"role": "stt", "name": model, "summary": summarize(timings),
            "accurate": correct, "repeats": repeats}


async def complete_wav(client, port: int, payload: dict) -> None:
    response = await client.post(f"http://127.0.0.1:{port}/v1/audio/speech", json=payload)
    response.raise_for_status()
    with wave.open(io.BytesIO(response.content), "rb") as wav:
        expected = wav.getnframes() * wav.getnchannels() * wav.getsampwidth()
        if not expected or len(wav.readframes(wav.getnframes())) != expected:
            raise ValueError("TTS response contained empty or incomplete WAV audio")


async def benchmark_tts(client, port: int, model: str, extra: dict, *, text: str = "yes",
                        repeats: int = 4) -> dict:
    timings, audio = [], 0
    payload = {"model": model, "input": text, "response_format": "wav", **extra}
    for _ in range(repeats):
        start = time.monotonic()
        await complete_wav(client, port, payload)
        timings.append(time.monotonic() - start)
        audio += 1
    return {"role": "tts", "name": model, "summary": summarize(timings),
            "audio": audio, "repeats": repeats}


async def first_content(response) -> str:
    response.raise_for_status()
    async for line in response.aiter_lines():
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            break
        choices = json.loads(payload).get("choices") or []
        if choices:
            token = choices[0].get("delta", {}).get("content")
            if isinstance(token, str) and token.strip():
                return token.strip()
    raise ValueError("LLM response contained no text")


async def benchmark_llm(client, url: str, model: str, *, repeats: int = 4) -> dict:
    timings = []
    for _ in range(repeats):
        start = time.monotonic()
        async with client.stream("POST", url, json={
            "model": model,
            "messages": [{"role": "user", "content": PROMPT}],
            "stream": True,
            "max_tokens": 16,
        }) as response:
            await first_content(response)
            timings.append(time.monotonic() - start)
    return {"role": "llm", "name": model, "summary": summarize(timings),
            "repeats": repeats}


async def benchmark_end_to_end(client, *, wav_path: str, stt_port: int, stt_model: str,
                               llm_url: str, llm_model: str,
                               tts_port: int, tts_model: str, tts_extra: dict,
                               repeats: int = 4) -> dict:
    stt_samples, llm_samples, tts_samples = [], [], []
    for _ in range(repeats):
        start = time.monotonic()
        with open(wav_path, "rb") as handle:
            transcript = await client.post(
                f"http://127.0.0.1:{stt_port}/v1/audio/transcriptions",
                data={"model": stt_model}, files={"file": ("fixture.wav", handle, "audio/wav")},
            )
        stt_samples.append(time.monotonic() - start)
        transcript.raise_for_status()
        if not transcript_is_correct(transcript.json().get("text", "")):
            raise ValueError("STT did not recognize the synthetic fixture")
        llm_start = time.monotonic()
        async with client.stream("POST", llm_url, json={
            "model": llm_model,
            "messages": [{"role": "user", "content": PROMPT}],
            "stream": True,
            "max_tokens": 16,
        }) as response:
            token = await first_content(response)
            llm_samples.append(time.monotonic() - llm_start)
        tts_start = time.monotonic()
        await complete_wav(client, tts_port, {"model": tts_model, "input": token,
                                             "response_format": "wav", **tts_extra})
        tts_samples.append(time.monotonic() - tts_start)
    stt, llm, tts = (summarize(samples)["median"] for samples in
                     (stt_samples, llm_samples, tts_samples))
    return build_e2e_result(stt, llm, tts), {
        "stt": summarize(stt_samples), "llm": summarize(llm_samples), "tts": summarize(tts_samples),
    }


async def main(wav_path: str):
    async with httpx.AsyncClient(timeout=40.0, trust_env=False) as client:
        candidates = []
        for model, port, extra in STT_CANDIDATES:
            candidates.append(await benchmark_stt(client, port, model, wav_path))
        for model, port, extra in TTS_CANDIDATES:
            candidates.append(await benchmark_tts(client, port, model, extra))
        for model, url in LLM_CANDIDATES:
            candidates.append(await benchmark_llm(client, url, model))
        e2e, stages = await benchmark_end_to_end(
            client, wav_path=wav_path, stt_port=18083, stt_model="nemotron-asr",
            llm_url=LLM_CANDIDATES[0][1], llm_model=LLM_CANDIDATES[0][0],
            tts_port=18081, tts_model="qwen3-vd",
            tts_extra={"voice": "", "instructions": "A gentle narrator"},
        )
    print(build_report(candidates, e2e, evidence_date=date.today().isoformat()))
    print("stages:", stages)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture_wav", help=f'Synthetic WAV saying "{PHRASE}"')
    asyncio.run(main(parser.parse_args().fixture_wav))
