#!/usr/bin/env python3
"""Reference thin client for pipecat-lan's `-t websocket` raw-PCM transport.

Only needs Python 3.9+ and `websockets` (Pi OS: `sudo apt install python3-websockets`).

Live microphone to speaker on a Pi (reconnects forever if WiFi drops):

    arecord -q -D plughw:0,0 -f S16_LE -r 16000 -c 1 -t raw \\
      | python3 raw_ws_client.py ws://10.0.0.30:8187/ws-client --stdin --reconnect --out - \\
      | aplay -q -f S16_LE -r 16000 -c 1 -t raw -D bluealsa:DEV=00:5A:5A:A6:02:86,PROFILE=a2dp

One-shot test with a WAV file (16-bit mono at the server's input rate):

    python3 raw_ws_client.py ws://10.0.0.30:8187/ws-client --wav question.wav --out reply.wav --out-wav

Events (ready, transcript, speaking, interrupt, errors) go to stderr as JSON
lines; a JSON summary is printed to stderr at the end of a one-shot run.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import wave
from pathlib import Path

import websockets

PING_SECONDS = 10


def read_wav_pcm(path) -> tuple[bytes, int]:
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2 or w.getnchannels() != 1 or w.getcomptype() != "NONE":
            raise ValueError("WAV must be 16-bit PCM mono (s16le)")
        return w.readframes(w.getnframes()), w.getframerate()


def chunks(data: bytes, rate: int, chunk_ms: int):
    size = max(2, int(rate * chunk_ms / 1000) * 2)
    for start in range(0, len(data), size):
        yield data[start:start + size]


def log_event(event: dict):
    print(json.dumps(event), file=sys.stderr, flush=True)


class AudioSink:
    """Writes received PCM to stdout, a raw file, or a WAV file."""

    def __init__(self, out: str | None, as_wav: bool, rate: int):
        self.out, self.as_wav, self.rate = out, as_wav, rate
        self._fh = None
        self._wav = None

    def write(self, data: bytes):
        if not self.out:
            return
        if self.out == "-":
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
            return
        if self._fh is None and self._wav is None:
            if self.as_wav:
                self._wav = wave.open(self.out, "wb")
                self._wav.setnchannels(1)
                self._wav.setsampwidth(2)
                self._wav.setframerate(self.rate)
            else:
                self._fh = open(self.out, "wb")
        (self._wav.writeframes if self._wav else self._fh.write)(data)

    def close(self):
        if self._wav:
            self._wav.close()
        elif self._fh:
            self._fh.close()
        elif self.out and self.out != "-" and self.as_wav:
            # No audio came back; still leave a valid empty WAV.
            with wave.open(self.out, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(self.rate)


async def _receiver(ws, sink: AudioSink, state: dict):
    async for message in ws:
        now = time.monotonic()
        if isinstance(message, bytes):
            if state["first_audio_at"] is None:
                state["first_audio_at"] = now
            state["received_audio_bytes"] += len(message)
            state["last_rx_at"] = now
            sink.write(message)
            continue
        try:
            event = json.loads(message)
        except ValueError:
            continue
        state["last_rx_at"] = now
        log_event(event)
        kind = event.get("type")
        if kind == "ready":
            out_rate = event.get("output", {}).get("sample_rate")
            in_rate = event.get("input", {}).get("sample_rate")
            if out_rate and out_rate != sink.rate:
                log_event({"type": "client_warning", "detail": f"server output rate {out_rate} != --out-rate {sink.rate}"})
            if in_rate and in_rate != state["rate"]:
                log_event({"type": "client_warning", "detail": f"server input rate {in_rate} != --rate {state['rate']}"})
        elif kind == "transcript":
            state["transcripts"].append(event.get("text", ""))


async def _app_pinger(ws):
    n = 0
    while True:
        await asyncio.sleep(PING_SECONDS)
        n += 1
        await ws.send(json.dumps({"type": "ping", "id": n}))


async def run_once(url: str, *, wav=None, out=None, out_wav=False, rate=16000, out_rate=None,
                   chunk_ms=20, realtime=True, tail_seconds=3.0, idle_exit=4.0, max_seconds=60.0) -> dict:
    """Stream one WAV, wait for the reply audio to go quiet, return a summary."""
    pcm, wav_rate = read_wav_pcm(wav)
    if wav_rate != rate:
        raise ValueError(f"WAV is {wav_rate} Hz but --rate is {rate}; resample first (e.g. sox in.wav -r {rate} out.wav)")
    sink = AudioSink(out, out_wav, out_rate or rate)
    state = {"rate": rate, "first_audio_at": None, "received_audio_bytes": 0,
             "last_rx_at": None, "transcripts": []}
    started = time.monotonic()
    async with websockets.connect(url, max_size=None, ping_interval=PING_SECONDS,
                                  ping_timeout=PING_SECONDS) as ws:
        receiver = asyncio.create_task(_receiver(ws, sink, state))
        await ws.send(json.dumps({"type": "hello", "client": "raw_ws_client", "sample_rate": rate}))
        sent = 0
        for chunk in chunks(pcm, rate, chunk_ms):
            await ws.send(chunk)
            sent += len(chunk)
            if realtime:
                await asyncio.sleep(len(chunk) / 2 / rate)
        # Trailing silence lets server-side VAD detect end of speech.
        silence = b"\x00" * (int(rate * chunk_ms / 1000) * 2)
        tail_end = time.monotonic() + tail_seconds
        speech_end = time.monotonic()
        while time.monotonic() < tail_end:
            await ws.send(silence)
            await asyncio.sleep(chunk_ms / 1000)
        # Keep feeding silence (as a live mic would) until the reply finishes.
        deadline = started + max_seconds
        while time.monotonic() < deadline and not receiver.done():
            last = state["last_rx_at"]
            if state["first_audio_at"] and last and time.monotonic() - last > idle_exit:
                break
            await ws.send(silence)
            await asyncio.sleep(chunk_ms / 1000)
        receiver.cancel()
        await asyncio.gather(receiver, return_exceptions=True)
    sink.close()
    first = state["first_audio_at"]
    return {
        "sent_audio_bytes": sent,
        "received_audio_bytes": state["received_audio_bytes"],
        "received_audio_seconds": round(state["received_audio_bytes"] / 2 / (out_rate or rate), 3),
        "first_audio_latency_s": round(first - speech_end, 3) if first else None,
        "transcripts": state["transcripts"],
    }


async def _stdin_reader(queue: asyncio.Queue, chunk_bytes: int):
    loop = asyncio.get_running_loop()
    while True:
        data = await loop.run_in_executor(None, sys.stdin.buffer.read, chunk_bytes)
        if not data:
            await queue.put(None)
            return
        if queue.full():  # disconnected: drop the oldest audio instead of blocking arecord
            queue.get_nowait()
        await queue.put(data)


async def run_stdin(url: str, *, out=None, rate=16000, out_rate=None, chunk_ms=20, reconnect=False):
    """Pipe live PCM from stdin; optionally reconnect with backoff when WiFi drops."""
    chunk_bytes = int(rate * chunk_ms / 1000) * 2
    queue: asyncio.Queue = asyncio.Queue(maxsize=max(1, 2000 // chunk_ms))  # ~2 s buffer
    reader = asyncio.create_task(_stdin_reader(queue, chunk_bytes))
    sink = AudioSink(out, False, out_rate or rate)
    backoff = 1.0
    try:
        while True:
            state = {"rate": rate, "first_audio_at": None, "received_audio_bytes": 0,
                     "last_rx_at": None, "transcripts": []}
            try:
                async with websockets.connect(url, max_size=None, ping_interval=PING_SECONDS,
                                              ping_timeout=PING_SECONDS, open_timeout=10) as ws:
                    backoff = 1.0
                    log_event({"type": "client_connected", "url": url})
                    await ws.send(json.dumps({"type": "hello", "client": "raw_ws_client", "sample_rate": rate}))
                    receiver = asyncio.create_task(_receiver(ws, sink, state))
                    pinger = asyncio.create_task(_app_pinger(ws))
                    try:
                        while True:
                            data = await queue.get()
                            if data is None:
                                return
                            await ws.send(data)
                            if receiver.done():
                                break
                    finally:
                        pinger.cancel()
                        receiver.cancel()
            except (OSError, asyncio.TimeoutError, websockets.exceptions.WebSocketException) as exc:
                log_event({"type": "client_disconnected", "error": exc.__class__.__name__})
            if not reconnect:
                return
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 10.0)
    finally:
        reader.cancel()
        sink.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("url", help="e.g. ws://10.0.0.30:8187/ws-client")
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--wav", type=Path, help="16-bit mono WAV to send once")
    src.add_argument("--stdin", action="store_true", help="read raw s16le mono PCM from stdin")
    parser.add_argument("--out", help="'-' for stdout (pipe to aplay), or a file path")
    parser.add_argument("--out-wav", action="store_true", help="write --out as WAV instead of raw PCM")
    parser.add_argument("--rate", type=int, default=16000, help="input sample rate (server RAW_WS_INPUT_SAMPLE_RATE)")
    parser.add_argument("--out-rate", type=int, help="output sample rate (server RAW_WS_OUTPUT_SAMPLE_RATE; default --rate)")
    parser.add_argument("--chunk-ms", type=int, default=20)
    parser.add_argument("--no-realtime", action="store_true", help="send the WAV as fast as possible")
    parser.add_argument("--tail-seconds", type=float, default=1.5)
    parser.add_argument("--idle-exit", type=float, default=3.0)
    parser.add_argument("--max-seconds", type=float, default=60.0)
    parser.add_argument("--reconnect", action="store_true", help="with --stdin, reconnect with backoff")
    args = parser.parse_args(argv)
    if args.stdin:
        asyncio.run(run_stdin(args.url, out=args.out, rate=args.rate, out_rate=args.out_rate,
                              chunk_ms=args.chunk_ms, reconnect=args.reconnect))
        return 0
    summary = asyncio.run(run_once(
        args.url, wav=args.wav, out=args.out, out_wav=args.out_wav, rate=args.rate,
        out_rate=args.out_rate, chunk_ms=args.chunk_ms, realtime=not args.no_realtime,
        tail_seconds=args.tail_seconds, idle_exit=args.idle_exit, max_seconds=args.max_seconds))
    log_event({"type": "client_summary", **summary})
    return 0 if summary["received_audio_bytes"] else 1


if __name__ == "__main__":
    sys.exit(main())
