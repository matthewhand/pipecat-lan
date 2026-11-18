"""Offline tests for the reference raw-PCM WebSocket client (clients/raw_ws_client.py)."""
import asyncio
import io
import json
import sys
import wave
from pathlib import Path

import pytest
import websockets

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clients"))
import raw_ws_client  # noqa: E402


def wav_bytes(rate=16000, channels=1, width=2, frames=1600):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as w:
        w.setframerate(rate)
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.writeframes(b"\x01\x00" * frames * channels if width == 2 else b"\x01" * frames)
    return stream.getvalue()


def test_read_wav_pcm_accepts_16bit_mono(tmp_path):
    path = tmp_path / "in.wav"
    path.write_bytes(wav_bytes())
    pcm, rate = raw_ws_client.read_wav_pcm(path)
    assert rate == 16000
    assert len(pcm) == 3200


@pytest.mark.parametrize("kwargs", [dict(channels=2), dict(width=1)])
def test_read_wav_pcm_rejects_other_formats(tmp_path, kwargs):
    path = tmp_path / "in.wav"
    path.write_bytes(wav_bytes(**kwargs))
    with pytest.raises(ValueError):
        raw_ws_client.read_wav_pcm(path)


def test_chunks_are_even_sized_and_cover_input():
    data = bytes(range(256)) * 10
    chunks = list(raw_ws_client.chunks(data, 16000, 20))
    assert all(len(c) == 640 for c in chunks[:-1])
    assert b"".join(chunks) == data


def test_round_trip_against_fake_server(tmp_path):
    """The client says hello, streams PCM, records events, and writes returned audio as WAV."""
    received = bytearray()
    hello = {}

    async def handler(ws):
        async for message in ws:
            if isinstance(message, str):
                msg = json.loads(message)
                if msg["type"] == "hello":
                    hello.update(msg)
                    await ws.send(json.dumps({
                        "type": "ready", "protocol": 1,
                        "input": {"encoding": "s16le", "sample_rate": 16000, "channels": 1},
                        "output": {"encoding": "s16le", "sample_rate": 16000, "channels": 1},
                    }))
                continue
            received.extend(message)
            if len(received) >= 3200 and not getattr(handler, "replied", False):
                handler.replied = True
                await ws.send(json.dumps({"type": "transcript", "text": "hello", "final": True}))
                await ws.send(b"\x02\x00" * 800)
                await ws.send(b"\x03\x00" * 800)

    async def scenario():
        in_wav = tmp_path / "in.wav"
        in_wav.write_bytes(wav_bytes())
        out_wav = tmp_path / "out.wav"
        async with websockets.serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            summary = await raw_ws_client.run_once(
                f"ws://127.0.0.1:{port}/ws-client",
                wav=in_wav, out=str(out_wav), out_wav=True, rate=16000,
                chunk_ms=20, realtime=False, tail_seconds=0.2, idle_exit=0.5, max_seconds=10,
            )
        return summary, out_wav

    summary, out_wav = asyncio.run(scenario())
    assert hello["type"] == "hello"
    assert len(received) >= 3200
    assert summary["received_audio_bytes"] == 3200
    assert summary["transcripts"] == ["hello"]
    assert summary["first_audio_latency_s"] is not None
    with wave.open(str(out_wav), "rb") as w:
        assert w.getframerate() == 16000
        assert w.getnchannels() == 1
        assert w.getnframes() == 1600
