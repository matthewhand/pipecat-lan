"""Explicit opt-in synthetic voice acceptance: sequential turns, then reconnect."""
import argparse
import asyncio
import json
import time
import wave
from fractions import Fraction
from pathlib import Path

import aiohttp
import numpy as np
import soxr
from aiortc import MediaStreamTrack, RTCPeerConnection, RTCSessionDescription
from av import AudioFrame, AudioResampler


class QueuedAudio(MediaStreamTrack):
    kind = "audio"

    def __init__(self):
        super().__init__()
        self.data = np.zeros(0, dtype="<i2")
        self.pos = 0
        self.pts = 0
        self.clock_start = None
        self.finished_at = None

    def enqueue(self, path):
        with wave.open(str(path), "rb") as w:
            if w.getsampwidth() != 2 or w.getnchannels() != 1:
                raise ValueError("Fixture must be PCM16 mono")
            data = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32)
            data = soxr.resample(data, w.getframerate(), 48000)
        self.data = np.clip(data, -32768, 32767).astype("<i2")
        self.pos = 0
        self.finished_at = None
        return len(self.data) / 48000

    async def recv(self):
        now = time.monotonic()
        if self.clock_start is None:
            self.clock_start = now
        await asyncio.sleep(max(0, self.clock_start + self.pts / 48000 - now))
        part = self.data[self.pos:self.pos + 960]
        if len(part) < 960:
            part = np.pad(part, (0, 960 - len(part)))
        if self.pos < len(self.data):
            self.pos += 960
            if self.pos >= len(self.data):
                self.finished_at = time.monotonic()
        frame = AudioFrame(format="s16", layout="mono", samples=960)
        frame.planes[0].update(part.tobytes())
        frame.sample_rate = 48000
        frame.pts = self.pts
        frame.time_base = Fraction(1, 48000)
        self.pts += 960
        return frame


async def session(url, fixtures, timeout):
    pc = RTCPeerConnection()
    source = QueuedAudio()
    pc.addTrack(source)
    channel = pc.createDataChannel("data")
    ready, data_ready = asyncio.Event(), asyncio.Event()
    state = {"speech_frames": 0, "last_speech": 0.0, "first_speech": None}
    tasks = []

    @pc.on("connectionstatechange")
    async def connection_changed():
        if pc.connectionState == "connected":
            ready.set()

    @channel.on("open")
    def channel_open():
        data_ready.set()

    async def drain(track):
        resampler = AudioResampler(format="s16", layout="mono", rate=48000)
        try:
            while True:
                frame = await track.recv()
                for mono in resampler.resample(frame):
                    data = mono.to_ndarray().reshape(-1).astype(np.float32)
                    if len(data) and float(np.sqrt(np.mean(data ** 2))) > 300:
                        now = time.monotonic()
                        state["speech_frames"] += 1
                        state["last_speech"] = now
                        if state["first_speech"] is None:
                            state["first_speech"] = now
        except asyncio.CancelledError:
            raise
        except Exception:
            if pc.connectionState not in {"closed", "disconnected"}:
                raise

    @pc.on("track")
    def on_track(track):
        tasks.append(asyncio.create_task(drain(track)))

    turns = []
    try:
        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as http:
            async with http.post(url.rstrip("/") + "/api/offer",
                                 json={"sdp": pc.localDescription.sdp,
                                       "type": pc.localDescription.type,
                                       "requestData": {}}) as response:
                if response.status != 200:
                    raise RuntimeError(f"Signaling HTTP {response.status}")
                answer = await response.json()
        await pc.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]))
        await asyncio.wait_for(ready.wait(), 15)
        if channel.readyState == "open":
            data_ready.set()
        await asyncio.wait_for(data_ready.wait(), 15)
        for number, fixture in enumerate(fixtures, 1):
            baseline = state["speech_frames"]
            state["first_speech"] = None
            queued_at = time.monotonic()
            input_s = source.enqueue(fixture)
            deadline = queued_at + timeout
            while time.monotonic() < deadline:
                await asyncio.sleep(.1)
                if any(task.done() and task.exception() for task in tasks):
                    raise RuntimeError("Audio receiver stopped")
                received = state["speech_frames"] - baseline
                if (source.finished_at and received >= 5
                        and time.monotonic() - state["last_speech"] >= 2.5):
                    break
                if pc.connectionState in {"failed", "closed"}:
                    raise RuntimeError(f"Peer {pc.connectionState}")
            else:
                raise RuntimeError(f"Turn {number} produced no complete speech response within {timeout}s")
            turns.append({"turn": number, "input_s": round(input_s, 3),
                          "speech_frames": state["speech_frames"] - baseline,
                          "first_audio_after_input_s": round(
                              state["first_speech"] - source.finished_at, 3),
                          "turn_elapsed_s": round(time.monotonic() - queued_at, 3)})
        return {"peer": pc.connectionState, "data_channel": channel.readyState, "turns": turns}
    finally:
        await pc.close()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def main(args):
    started = time.monotonic()
    result = {"server": args.url, "status": "failed"}
    try:
        result["initial"] = await session(args.url, args.fixtures, args.timeout)
        if args.reconnect:
            result["reconnected"] = await session(args.url, args.fixtures[:1], args.timeout)
        result["status"] = "passed"
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    result["elapsed_s"] = round(time.monotonic() - started, 3)
    args.report.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))
    if result["status"] != "passed":
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--fixtures", type=Path, nargs="+", required=True)
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("--reconnect", action="store_true")
    parser.add_argument("--report", type=Path, required=True)
    asyncio.run(main(parser.parse_args()))
