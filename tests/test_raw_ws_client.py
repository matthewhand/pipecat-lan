"""Offline tests for the reference raw-PCM WebSocket client (clients/raw_ws_client.py)."""
import asyncio
import io
import json
import os
import sys
import wave
from contextlib import asynccontextmanager, suppress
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
    pings = []

    async def handler(ws, path=None):
        async for message in ws:
            if isinstance(message, str):
                msg = json.loads(message)
                if msg["type"] == "hello":
                    hello.update(msg)
                    await ws.send(json.dumps({
                        "type": "ready", "protocol": 1, "ping_interval_s": 0.05,
                        "input": {"encoding": "s16le", "sample_rate": 16000, "channels": 1},
                        "output": {"encoding": "s16le", "sample_rate": 16000, "channels": 1},
                    }))
                elif msg["type"] == "ping":
                    pings.append(msg["id"])
                    await ws.send(json.dumps({"type": "pong", "id": msg["id"]}))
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
            summary = await asyncio.wait_for(raw_ws_client.run_once(
                f"ws://127.0.0.1:{port}/ws-client",
                wav=in_wav, out=str(out_wav), out_wav=True, rate=16000,
                chunk_ms=20, realtime=False, tail_seconds=0.2, idle_exit=0.5, max_seconds=10,
            ), 3)
        return summary, out_wav

    summary, out_wav = asyncio.run(scenario())
    assert hello["type"] == "hello"
    assert pings
    assert len(received) >= 3200
    assert summary["received_audio_bytes"] == 3200
    assert summary["transcripts"] == ["hello"]
    assert summary["first_audio_latency_s"] is not None
    with wave.open(str(out_wav), "rb") as w:
        assert w.getframerate() == 16000
        assert w.getnchannels() == 1
        assert w.getnframes() == 1600


class FakeSocket:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.sent = asyncio.Queue()
        self.reading = asyncio.Queue()

    async def send(self, message):
        self.sent.put_nowait(message)

    def __aiter__(self):
        return self

    async def __anext__(self):
        self.reading.put_nowait(None)
        message = await self.incoming.get()
        if message is None:
            raise StopAsyncIteration
        return message


def test_wav_deadline_cancels_blocked_upload(tmp_path, monkeypatch):
    class BlockedSocket(FakeSocket):
        async def send(self, message):
            await super().send(message)
            if isinstance(message, bytes):
                await asyncio.Future()

    async def scenario():
        ws = BlockedSocket()
        ws.incoming.put_nowait('{"type":"ready"}')
        closed = asyncio.Event()

        @asynccontextmanager
        async def connect(*args, **kwargs):
            try:
                yield ws
            finally:
                closed.set()

        monkeypatch.setattr(raw_ws_client.websockets, "connect", connect)
        wav = tmp_path / "input.wav"
        wav.write_bytes(wav_bytes())
        out = tmp_path / "reply.wav"
        prior_tasks = asyncio.all_tasks()
        with pytest.raises(TimeoutError):
            await raw_ws_client.run_once("ws://fixture", wav=wav, out=str(out),
                                         out_wav=True, max_seconds=0.25)
        with wave.open(str(out), "rb") as reply:
            assert reply.getnframes() == 0
        assert isinstance(ws.sent.get_nowait(), str)
        assert isinstance(ws.sent.get_nowait(), bytes)
        assert closed.is_set()
        assert asyncio.all_tasks() == prior_tasks

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_wav_busy_exits_without_sending_audio(tmp_path, monkeypatch):
    async def scenario():
        ws = FakeSocket()
        ws.incoming.put_nowait(b"premature")
        ws.incoming.put_nowait('{"type":"error","code":"busy"}')

        @asynccontextmanager
        async def connect(*args, **kwargs):
            yield ws

        monkeypatch.setattr(raw_ws_client.websockets, "connect", connect)
        wav = tmp_path / "input.wav"
        wav.write_bytes(wav_bytes())
        with pytest.raises(raw_ws_client.AdmissionError, match="busy"):
            await raw_ws_client.run_once("ws://fixture", wav=wav)
        assert json.loads(ws.sent.get_nowait())["type"] == "hello"
        assert ws.sent.empty()

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_wav_cli_logs_os_error_without_traceback(monkeypatch, capsys):
    async def fail(*args, **kwargs):
        raise OSError("fixture error")

    monkeypatch.setattr(raw_ws_client, "run_once", fail)
    assert raw_ws_client.main(["ws://fixture", "--wav", "fixture.wav"]) == 1
    assert json.loads(capsys.readouterr().err) == {"type": "client_disconnected", "error": "OSError"}


def test_stdin_reconnects_after_busy_and_lost_lease(monkeypatch):
    async def scenario():
        busy, expired, final = FakeSocket(), FakeSocket(), FakeSocket()
        busy.incoming.put_nowait('{"type":"error","code":"busy"}')
        sockets = iter((busy, expired, final))

        @asynccontextmanager
        async def connect(*args, **kwargs):
            yield next(sockets)

        async def read(size):
            await asyncio.Future()

        monkeypatch.setattr(raw_ws_client.websockets, "connect", connect)
        monkeypatch.setattr(raw_ws_client, "_read_stdin", read)
        task = asyncio.create_task(raw_ws_client.run_stdin("ws://fixture", reconnect=True))
        try:
            assert json.loads(await busy.sent.get())["type"] == "hello"
            assert json.loads(await expired.sent.get())["type"] == "hello"
            expired.incoming.put_nowait('{"type":"ready"}')
            await expired.reading.get()
            await expired.reading.get()
            expired.incoming.put_nowait('{"type":"error","code":"lease_lost"}')
            assert json.loads(await final.sent.get())["type"] == "hello"
            assert busy.sent.empty() and expired.sent.empty()
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(asyncio.wait_for(scenario(), 5))


def test_pipe_read_is_cancellable_without_closing_writer(monkeypatch):
    async def scenario(reader):
        monkeypatch.setattr(raw_ws_client.sys, "stdin", reader)
        task = asyncio.create_task(raw_ws_client._read_stdin(640))
        await asyncio.sleep(0)
        assert not task.done()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    fd, writer = os.pipe()
    try:
        with os.fdopen(fd, "rb") as reader:
            asyncio.run(asyncio.wait_for(scenario(reader), 2))
    finally:
        os.close(writer)


def test_stdin_drops_capture_from_before_ready_and_previous_socket(monkeypatch):
    async def scenario():
        first, second = FakeSocket(), FakeSocket()
        sockets = iter((first, second))
        reads = asyncio.Queue()
        keepalives = asyncio.Queue()
        stopped = []

        async def app_pinger(ws, interval):
            keepalives.put_nowait((ws, interval))
            try:
                await asyncio.Future()
            finally:
                stopped.append(ws)

        @asynccontextmanager
        async def connect(*args, **kwargs):
            yield next(sockets)

        async def read_stdin(size):
            result = asyncio.get_running_loop().create_future()
            reads.put_nowait(result)
            return await result

        monkeypatch.setattr(raw_ws_client.websockets, "connect", connect)
        monkeypatch.setattr(raw_ws_client, "_read_stdin", read_stdin)
        monkeypatch.setattr(raw_ws_client, "_app_pinger", app_pinger)
        task = asyncio.create_task(raw_ws_client.run_stdin("ws://fixture", reconnect=True))
        try:
            assert json.loads(await first.sent.get())["type"] == "hello"
            await first.reading.get()
            (await reads.get()).set_result(b"before-ready")
            pending = await reads.get()
            assert first.sent.empty()
            assert keepalives.empty()
            first.incoming.put_nowait('{"type":"ready","ping_interval_s":2}')
            await first.reading.get()
            assert await keepalives.get() == (first, 2)
            pending.set_result(b"read-started-before-ready")
            (await reads.get()).set_result(b"fresh-first")
            pending = await reads.get()
            assert await first.sent.get() == b"fresh-first"

            first.incoming.put_nowait(None)
            assert json.loads(await second.sent.get())["type"] == "hello"
            await second.reading.get()
            assert second.sent.empty()
            assert stopped == [first]
            assert keepalives.empty()
            second.incoming.put_nowait('{"type":"ready"}')
            await second.reading.get()
            assert await keepalives.get() == (second, raw_ws_client.PING_SECONDS)
            pending.set_result(b"read-started-on-first-socket")
            (await reads.get()).set_result(b"fresh-second")
            pending = await reads.get()
            assert await second.sent.get() == b"fresh-second"
            assert second.sent.empty()
            pending.set_result(b"")
            await task
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    asyncio.run(asyncio.wait_for(scenario(), 4))


def test_interrupt_discards_unplayed_speaker_buffer_and_next_reply_plays(monkeypatch):
    class BufferedPlayer:
        def __init__(self):
            self.stdin = self
            self.queued = []
            self.written = asyncio.Event()
            self.returncode = None
            self.reaped = False

        def write(self, data):
            self.queued.append(data)
            self.written.set()

        async def drain(self):
            await asyncio.Future()

        def kill(self):
            self.queued.clear()
            self.returncode = -9

        async def wait(self):
            assert self.returncode is not None
            self.reaped = True
            return self.returncode

    async def scenario():
        ws = FakeSocket()
        players = asyncio.Queue()

        async def start(*args, **kwargs):
            assert args[0] == "aplay"
            player = BufferedPlayer()
            players.put_nowait(player)
            return player

        monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
        sink = raw_ws_client.SpeakerSink("fixture-device", 16000)
        state = {"rate": 16000, "first_audio_at": None, "received_audio_bytes": 0,
                 "last_rx_at": None, "transcripts": []}
        receiver = asyncio.create_task(raw_ws_client._receiver(ws, sink, state))
        try:
            ws.incoming.put_nowait(b"old-1")
            first = await players.get()
            await first.written.wait()
            assert first.queued == [b"old-1"]
            ws.incoming.put_nowait(b"old-2")
            ws.incoming.put_nowait('{"type":"interrupt"}')
            ws.incoming.put_nowait(b"new-audio")
            second = await players.get()
            await second.written.wait()
            assert first.queued == []
            assert first.reaped
            assert second.queued == [b"new-audio"]
            ws.incoming.put_nowait(None)
            await receiver
        finally:
            receiver.cancel()
            await asyncio.gather(receiver, return_exceptions=True)
            await sink.interrupt()

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_disconnect_finishes_player_cleanup_if_receiver_is_cancelled(monkeypatch):
    async def scenario():
        spawning = asyncio.Event()
        finish_spawn = asyncio.Event()
        reaped = asyncio.Event()

        class Player:
            returncode = None

            def kill(self):
                self.returncode = -9

            async def wait(self):
                assert self.returncode == -9
                reaped.set()

        async def start(*args, **kwargs):
            spawning.set()
            await finish_spawn.wait()
            return Player()

        monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
        sink = raw_ws_client.SpeakerSink("fixture-device", 16000)
        sink.write(b"old-audio")
        await spawning.wait()
        interrupt = asyncio.create_task(sink.interrupt())
        await asyncio.sleep(0)
        interrupt.cancel()
        with pytest.raises(asyncio.CancelledError):
            await interrupt
        finish_spawn.set()
        await sink.interrupt()
        assert reaped.is_set()

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_capture_drops_oldest_chunk_without_blocking(monkeypatch):
    async def scenario():
        capture = raw_ws_client.CaptureQueue(max_chunks=2)
        capture.epoch = object()
        chunks = iter((b"oldest", b"older", b"newest"))
        reading = asyncio.Event()

        async def read(size):
            chunk = next(chunks, None)
            if chunk is not None:
                return chunk
            reading.set()
            return b""

        monkeypatch.setattr(raw_ws_client, "_read_stdin", read)
        task = asyncio.create_task(raw_ws_client._stdin_reader(capture, 640))
        await reading.wait()
        assert await capture.queue.get() == b"older"
        assert await capture.queue.get() == b"newest"
        assert await capture.queue.get() is None
        await task

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_slow_player_exit_blocks_overlap_and_allows_later_audio(monkeypatch):
    async def scenario():
        players = asyncio.Queue()

        class Player:
            def __init__(self):
                self.stdin = self
                self.queued = []
                self.written = asyncio.Event()
                self.killed = asyncio.Event()
                self.exited = asyncio.Event()
                self.returncode = None

            def write(self, data):
                self.queued.append(data)
                self.written.set()

            async def drain(self):
                pass

            def kill(self):
                self.queued.clear()
                self.killed.set()

            async def wait(self):
                await self.exited.wait()
                self.returncode = -9

        async def start(*args, **kwargs):
            player = Player()
            players.put_nowait(player)
            return player

        monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
        monkeypatch.setattr(raw_ws_client, "SPEAKER_STOP_SECONDS", 0.01)
        sink = raw_ws_client.SpeakerSink("fixture-device", 16000)
        sink.write(b"old")
        first = await players.get()
        await first.written.wait()
        try:
            await sink.interrupt()
            assert first.killed.is_set()
            sink.write(b"must-drop")
            assert players.empty()
        finally:
            first.exited.set()
            await sink.interrupt()
        sink.write(b"new")
        second = await players.get()
        try:
            await second.written.wait()
            assert second.queued == [b"new"]
        finally:
            second.exited.set()
            await sink.interrupt()

    asyncio.run(asyncio.wait_for(scenario(), 2))
