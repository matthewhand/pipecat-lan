#!/usr/bin/env python3
"""Reference thin client for pipecat-lan's `-t websocket` raw-PCM transport.

Requires Python 3.9+ and websockets >= 10.0 (Pi OS Bookworm: python3-websockets).
On Bullseye, install websockets >= 10.0 in a virtual environment.

Live microphone to speaker on a Pi (reconnects forever if WiFi drops):

    arecord -q -D plughw:0,0 -f S16_LE -r 16000 -c 1 -t raw \\
      | python3 raw_ws_client.py ws://10.0.0.30:8187/ws-client --stdin --reconnect \\
          --speaker-device bluealsa:DEV=00:5A:5A:A6:02:86,PROFILE=a2dp

One-shot test with a WAV file (16-bit mono at the server's input rate):

    python3 raw_ws_client.py ws://10.0.0.30:8187/ws-client --wav question.wav --out reply.wav --out-wav

Events (ready, transcript, speaking, interrupt, errors) go to stderr as JSON
lines; a JSON summary is printed to stderr at the end of a one-shot run.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import stat
import sys
import time
import wave
from contextlib import suppress
from pathlib import Path

import websockets
from websockets.exceptions import WebSocketException

PING_SECONDS = 10
SPEAKER_STOP_SECONDS = 3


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

    async def interrupt(self):
        # Files and stdout cannot retract data already written.
        pass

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


class SpeakerSink(AudioSink):
    """Own the player so a barge-in can discard its unplayed PCM."""

    def __init__(self, device: str, rate: int):
        super().__init__(None, False, rate)
        self.device = device
        self._queue = asyncio.Queue(maxsize=50)
        self._worker = None
        self._flushing = None

    def write(self, data: bytes):
        if self._flushing is not None:
            if not self._flushing.done():
                return
            self._finish_flush()
        if self._worker is None:
            self._worker = asyncio.create_task(self._play())
        elif self._worker.done():
            self._worker.result()
        if self._queue.full():
            self._queue.get_nowait()
        self._queue.put_nowait(data)

    async def _play(self):
        startup = asyncio.create_task(asyncio.create_subprocess_exec(
            "aplay", "-q", "-f", "S16_LE", "-r", str(self.rate), "-c", "1",
            "-t", "raw", "-D", self.device, stdin=asyncio.subprocess.PIPE,
        ))
        try:
            player = await asyncio.shield(startup)
            while True:
                player.stdin.write(await self._queue.get())
                await player.stdin.drain()
        finally:
            # Startup may finish after the playback task has been cancelled.
            player = await startup
            if player.returncode is None:
                with suppress(ProcessLookupError):
                    player.kill()
            await player.wait()

    async def interrupt(self):
        while not self._queue.empty():
            self._queue.get_nowait()
        if self._worker is None:
            return
        if self._flushing is None:
            self._worker.cancel()
            self._flushing = asyncio.gather(self._worker, return_exceptions=True)
        try:
            await asyncio.wait_for(asyncio.shield(self._flushing), SPEAKER_STOP_SECONDS)
        except asyncio.TimeoutError:
            # Keep reaping in the background. Do not start a second player
            # while the old process may still own the device.
            log_event({"type": "speaker_warning", "detail": "player shutdown timed out"})
            return
        self._finish_flush()

    def _finish_flush(self):
        result, = self._flushing.result()
        self._worker = self._flushing = None
        if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError):
            raise result


class AdmissionError(RuntimeError):
    pass


async def _receiver(ws, sink: AudioSink, state: dict, capture=None, ready=None):
    async for message in ws:
        now = time.monotonic()
        if isinstance(message, bytes):
            if (ready is not None and not ready.is_set()) or (capture is not None and capture.epoch is None):
                continue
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
        if not isinstance(event, dict):
            continue
        log_event(event)
        kind = event.get("type")
        if kind == "error" and event.get("code") in {"busy", "lease_lost"}:
            raise AdmissionError(event["code"])
        if kind == "ready":
            interval = event.get("ping_interval_s")
            if type(interval) in (int, float) and 0 < interval <= PING_SECONDS:
                state["ping_interval_s"] = interval
            if ready is not None:
                ready.set()
            if capture is not None and capture.epoch is None:
                capture.epoch = object()
            out_rate = event.get("output", {}).get("sample_rate")
            in_rate = event.get("input", {}).get("sample_rate")
            if out_rate and out_rate != sink.rate:
                log_event({"type": "client_warning", "detail": f"server output rate {out_rate} != --out-rate {sink.rate}"})
            if in_rate and in_rate != state["rate"]:
                log_event({"type": "client_warning", "detail": f"server input rate {in_rate} != --rate {state['rate']}"})
        elif kind == "interrupt":
            await sink.interrupt()
        elif kind == "transcript":
            state["transcripts"].append(event.get("text", ""))


async def _wait_ready(ready, receiver):
    waiter = asyncio.create_task(ready.wait())
    try:
        done, _ = await asyncio.wait((waiter, receiver), timeout=10,
                                     return_when=asyncio.FIRST_COMPLETED)
        if receiver in done:
            receiver.result()
            raise AdmissionError("closed before ready")
        if waiter not in done:
            raise asyncio.TimeoutError("no ready reply")
    finally:
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)


async def _app_pinger(ws, interval=PING_SECONDS):
    n = 0
    while True:
        await asyncio.sleep(interval)
        n += 1
        await ws.send(json.dumps({"type": "ping", "id": n}))


async def run_once(url: str, *, wav=None, out=None, out_wav=False, rate=16000, out_rate=None,
                   chunk_ms=20, realtime=True, tail_seconds=3.0, idle_exit=4.0, max_seconds=60.0) -> dict:
    """Stream one WAV, wait for the reply audio to go quiet, return a summary."""
    if chunk_ms < 1:
        raise ValueError("chunk_ms must be positive")
    pcm, wav_rate = read_wav_pcm(wav)
    if wav_rate != rate:
        raise ValueError(f"WAV is {wav_rate} Hz but --rate is {rate}; resample first (e.g. sox in.wav -r {rate} out.wav)")
    sink = AudioSink(out, out_wav, out_rate or rate)
    state = {"rate": rate, "first_audio_at": None, "received_audio_bytes": 0,
             "last_rx_at": None, "transcripts": []}

    async def stream_wav():
        async with websockets.connect(url, max_size=None, ping_interval=PING_SECONDS,
                                      ping_timeout=PING_SECONDS) as ws:
            await ws.send(json.dumps({"type": "hello", "client": "raw_ws_client", "sample_rate": rate}))
            ready = asyncio.Event()
            receiver = asyncio.create_task(_receiver(ws, sink, state, ready=ready))
            pinger = None
            try:
                await _wait_ready(ready, receiver)
                pinger = asyncio.create_task(_app_pinger(ws, state.get("ping_interval_s", PING_SECONDS)))
                sent = 0
                for chunk in chunks(pcm, rate, chunk_ms):
                    if receiver.done():
                        receiver.result()
                        raise AdmissionError("closed while sending audio")
                    await ws.send(chunk)
                    sent += len(chunk)
                    if realtime:
                        await asyncio.sleep(len(chunk) / 2 / rate)
                silence = b"\x00" * (int(rate * chunk_ms / 1000) * 2)
                speech_end = time.monotonic()
                while not receiver.done():
                    now = time.monotonic()
                    last = state["last_rx_at"]
                    if now >= speech_end + tail_seconds and state["first_audio_at"] and last and now - last > idle_exit:
                        break
                    if pinger.done():
                        pinger.result()
                    await ws.send(silence)
                    await asyncio.sleep(chunk_ms / 1000)
                if receiver.done():
                    receiver.result()
            finally:
                tasks = (receiver, pinger) if pinger is not None else (receiver,)
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        return sent, speech_end

    try:
        sent, speech_end = await asyncio.wait_for(stream_wav(), timeout=max_seconds)
    except asyncio.TimeoutError as exc:
        # Before Python 3.11, wait_for raises a separate asyncio exception.
        if isinstance(exc, TimeoutError):
            raise
        raise TimeoutError(*exc.args) from exc
    finally:
        sink.close()
    first = state["first_audio_at"]
    return {
        "sent_audio_bytes": sent,
        "received_audio_bytes": state["received_audio_bytes"],
        "received_audio_seconds": round(state["received_audio_bytes"] / 2 / (out_rate or rate), 3),
        "first_audio_latency_s": round(first - speech_end, 3) if first else None,
        "transcripts": state["transcripts"],
    }


class CaptureQueue:
    def __init__(self, max_chunks: int):
        self.epoch = None
        self.queue = asyncio.Queue(maxsize=max_chunks)

    def disconnect(self):
        self.epoch = None
        while not self.queue.empty():
            self.queue.get_nowait()


async def _read_stdin(size: int) -> bytes:
    fd = sys.stdin.fileno()
    if stat.S_ISREG(os.fstat(fd).st_mode):
        return os.read(fd, size)
    loop = asyncio.get_running_loop()
    data = bytearray()
    while len(data) < size:
        readable = asyncio.Event()
        loop.add_reader(fd, readable.set)
        try:
            await readable.wait()
        finally:
            loop.remove_reader(fd)
        chunk = os.read(fd, size - len(data))
        if not chunk:
            break
        data.extend(chunk)
    return bytes(data)


async def _stdin_reader(capture: CaptureQueue, chunk_bytes: int):
    queue = capture.queue
    try:
        while True:
            epoch = capture.epoch
            data = await _read_stdin(chunk_bytes)
            if not data:
                break
            if epoch is not None and epoch is capture.epoch:
                if queue.full():
                    queue.get_nowait()
                queue.put_nowait(data)
    except OSError:
        await queue.put(None)
        raise
    await queue.put(None)


async def _send_stdin(ws, queue: asyncio.Queue):
    while (data := await queue.get()) is not None:
        await ws.send(data)


async def run_stdin(url: str, *, out=None, rate=16000, out_rate=None, chunk_ms=20, reconnect=False,
                    speaker_device=None):
    """Stream stdin after each ready event; never replay capture across sessions."""
    if chunk_ms < 1:
        raise ValueError("chunk_ms must be positive")
    chunk_bytes = max(2, int(rate * chunk_ms / 1000) * 2)
    capture = CaptureQueue(max(1, 2000 // chunk_ms))
    reader = asyncio.create_task(_stdin_reader(capture, chunk_bytes))
    output_rate = out_rate or rate
    sink = (SpeakerSink(speaker_device, output_rate) if speaker_device is not None
            else AudioSink(out, False, output_rate))
    backoff = 1.0
    try:
        while not reader.done():
            state = {"rate": rate, "first_audio_at": None, "received_audio_bytes": 0,
                     "last_rx_at": None, "transcripts": []}
            try:
                async with websockets.connect(url, max_size=None, ping_interval=PING_SECONDS,
                                              ping_timeout=PING_SECONDS, open_timeout=10) as ws:
                    log_event({"type": "client_connected", "url": url})
                    await ws.send(json.dumps({"type": "hello", "client": "raw_ws_client", "sample_rate": rate}))
                    ready = asyncio.Event()
                    receiver = asyncio.create_task(_receiver(ws, sink, state, capture, ready))
                    tasks = (receiver,)
                    try:
                        await _wait_ready(ready, receiver)
                        backoff = 1.0
                        pinger = asyncio.create_task(_app_pinger(ws, state.get("ping_interval_s", PING_SECONDS)))
                        sender = asyncio.create_task(_send_stdin(ws, capture.queue))
                        tasks += (pinger, sender)
                        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                        for task in done:
                            task.result()
                        if sender in done:
                            await reader
                            return
                    finally:
                        capture.disconnect()
                        for task in tasks:
                            task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
                        await sink.interrupt()
            except (AdmissionError, OSError, asyncio.TimeoutError, WebSocketException) as exc:
                log_event({"type": "client_disconnected", "error": exc.__class__.__name__})
            if not reconnect or reader.done():
                break
            done, _ = await asyncio.wait((reader,), timeout=backoff)
            if done:
                break
            backoff = min(backoff * 2, 10.0)
        if reader.done():
            reader.result()
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        sink.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("url", help="e.g. ws://10.0.0.30:8187/ws-client")
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--wav", type=Path, help="16-bit mono WAV to send once")
    src.add_argument("--stdin", action="store_true", help="read raw s16le mono PCM from stdin")
    playback = parser.add_mutually_exclusive_group()
    playback.add_argument("--out", help="'-' for stdout, or a file path")
    playback.add_argument("--speaker-device", help="with --stdin, ALSA device for interruptible aplay playback")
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
    if args.speaker_device is not None and (not args.stdin or args.out_wav):
        parser.error("--speaker-device requires --stdin without --out-wav")
    if args.stdin:
        asyncio.run(run_stdin(args.url, out=args.out, rate=args.rate, out_rate=args.out_rate,
                              chunk_ms=args.chunk_ms, reconnect=args.reconnect, speaker_device=args.speaker_device))
        return 0
    try:
        summary = asyncio.run(run_once(
            args.url, wav=args.wav, out=args.out, out_wav=args.out_wav, rate=args.rate,
            out_rate=args.out_rate, chunk_ms=args.chunk_ms, realtime=not args.no_realtime,
            tail_seconds=args.tail_seconds, idle_exit=args.idle_exit, max_seconds=args.max_seconds))
    except (AdmissionError, OSError, asyncio.TimeoutError, WebSocketException) as exc:
        log_event({"type": "client_disconnected", "error": exc.__class__.__name__})
        return 1
    log_event({"type": "client_summary", **summary})
    return 0 if summary["received_audio_bytes"] else 1


if __name__ == "__main__":
    sys.exit(main())
