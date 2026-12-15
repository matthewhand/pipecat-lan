"""Offline contracts for the opt-in session recording handoff (recording_job).

No hub is contacted: ``submit_recording`` runs against a fake httpx client and
``SessionRecording`` runs with the Pipecat base processor stubbed out, so no
pipeline, socket or model call is involved.
"""
import asyncio
import io
import wave
from unittest.mock import AsyncMock

import pytest
from pipecat.frames.frames import (
    AudioBufferStopRecordingFrame, CancelFrame, EndFrame, InputAudioRawFrame, StartFrame,
)
from pipecat.processors.frame_processor import FrameProcessor

import recording_job
from recording_job import MAX_BYTES, SessionRecording, recordings_origin, submit_recording

ORIGIN = "http://127.0.0.1:18081"


@pytest.mark.parametrize("value,expected", [
    (None, None),
    ("", None),
    ("   ", None),
    (ORIGIN, ORIGIN),
    (ORIGIN + "/", ORIGIN),
    (ORIGIN + "  ", ORIGIN),
    ("http://10.0.0.30:18081", None),          # non-loopback
    ("http://localhost:18081", None),          # hostname cannot be IP-checked loopback
    ("https://127.0.0.1:18081", None),         # https is not accepted
    ("http://127.0.0.1", None),                # explicit port required
    ("http://127.0.0.1:18081/api", None),      # path not allowed
    ("http://127.0.0.1:18081?x=1", None),      # query not allowed
    ("http://user@127.0.0.1:18081", None),     # userinfo not allowed
    ("not a url", None),
])
def test_recordings_origin_accepts_only_bare_loopback_http(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("PIPECAT_RECORDINGS_HUB_URL", raising=False)
    else:
        monkeypatch.setenv("PIPECAT_RECORDINGS_HUB_URL", value)
    assert recordings_origin() == expected


class _FakeResponse:
    def __init__(self, status_code):
        self.status_code = status_code


class _FakeClient:
    calls = []
    status_code = 202

    def __init__(self, **kwargs):
        self.kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, data=None, files=None):
        _FakeClient.calls.append({"url": url, "data": data, "files": files, "kwargs": self.kwargs})
        return _FakeResponse(_FakeClient.status_code)


def _pcm(seconds=1, rate=16000):
    return b"\x01\x00" * rate * seconds


def test_submit_recording_posts_bounded_wav_to_hub(monkeypatch):
    _FakeClient.calls.clear()
    _FakeClient.status_code = 202
    monkeypatch.setattr(recording_job.httpx, "AsyncClient", _FakeClient)
    asyncio.run(submit_recording(ORIGIN, _pcm()))
    (call,) = _FakeClient.calls
    assert call["url"] == ORIGIN + "/api/recordings"
    assert call["data"] == {"mode": "transcribe-speakers", "source": "pipecat"}
    assert call["kwargs"]["trust_env"] is False  # never proxy the loopback handoff
    name, payload, content_type = call["files"]["file"]
    assert (name, content_type) == ("session.wav", "audio/wav")
    with wave.open(io.BytesIO(payload), "rb") as wav:
        assert wav.getparams()[:3] == (1, 2, 16000)
        assert wav.getnframes() == 16000


@pytest.mark.parametrize("status_code", [202, 500])
def test_submit_recording_tolerates_hub_rejection(monkeypatch, status_code):
    _FakeClient.calls.clear()
    _FakeClient.status_code = status_code
    monkeypatch.setattr(recording_job.httpx, "AsyncClient", _FakeClient)
    # HTTP 500 must warn-and-return, never raise into the voice session.
    asyncio.run(submit_recording(ORIGIN, _pcm()))


def test_session_recording_captures_mono_mic_audio_only_until_finish(monkeypatch):
    monkeypatch.setattr(FrameProcessor, "process_frame", AsyncMock())
    submitted = []

    async def fake_submit(origin, pcm):
        submitted.append((origin, bytes(pcm)))

    monkeypatch.setattr(recording_job, "submit_recording", fake_submit)

    async def run():
        proc = SessionRecording(ORIGIN)
        proc.push_frame = AsyncMock()
        await proc.process_frame(StartFrame(), None)
        await proc.process_frame(InputAudioRawFrame(audio=_pcm(), sample_rate=16000, num_channels=1), None)
        # Stereo mic frames are ignored: the handoff is mono microphone audio only.
        await proc.process_frame(InputAudioRawFrame(audio=_pcm(), sample_rate=16000, num_channels=2), None)
        assert len(proc.pcm) == 32000
        proc.finish()
        proc.finish()  # idempotent: exactly one handoff
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(run())
    assert submitted == [(ORIGIN, b"\x01\x00" * 16000)]
    assert MAX_BYTES == 600 * 16000 * 2  # ten minutes of 16 kHz mono S16LE


def test_session_recording_finish_without_audio_sends_nothing(monkeypatch):
    submitted = []

    async def fake_submit(origin, pcm):
        submitted.append(bytes(pcm))

    monkeypatch.setattr(recording_job, "submit_recording", fake_submit)

    async def run():
        proc = SessionRecording(ORIGIN)
        proc.finish()
        await asyncio.sleep(0)

    asyncio.run(run())
    assert submitted == []

@pytest.mark.parametrize("stop_at_limit", [False, True])
@pytest.mark.parametrize("end_frame", [EndFrame, CancelFrame])
def test_capture_stops_without_upload_until_session_ends(monkeypatch, stop_at_limit, end_frame):
    monkeypatch.setattr(FrameProcessor, "process_frame", AsyncMock())
    monkeypatch.setattr(recording_job, "MAX_BYTES", 8 if stop_at_limit else 16)
    submit = AsyncMock()
    monkeypatch.setattr(recording_job, "submit_recording", submit)

    async def run():
        recorder = SessionRecording(ORIGIN)
        recorder.push_frame = AsyncMock()
        await recorder.process_frame(StartFrame(), None)
        frame = InputAudioRawFrame(audio=bytes(range(12)), sample_rate=16000, num_channels=1)
        await recorder.process_frame(frame, None)
        if not stop_at_limit:
            await recorder.process_frame(AudioBufferStopRecordingFrame(), None)
        await recorder.process_frame(frame, None)
        await asyncio.sleep(0)
        submit.assert_not_awaited()
        assert not recorder.active
        assert recorder.pcm == frame.audio[:recording_job.MAX_BYTES]
        await recorder.process_frame(end_frame(), None)
        recorder.finish()
        await asyncio.sleep(0)
        submit.assert_awaited_once_with(ORIGIN, frame.audio[:recording_job.MAX_BYTES])
        assert not recorder.pcm

    asyncio.run(run())


def test_finish_without_running_loop_drops_handoff_without_raising():
    # Teardown can run outside an event loop during shutdown; finish() must
    # degrade to a logged drop instead of raising RuntimeError (which would
    # mask the original teardown path in bot.py).
    proc = SessionRecording(ORIGIN)
    proc.pcm.extend(_pcm())
    proc.finish()
    assert proc.finished
    assert not proc.pcm
    assert not recording_job.PENDING


def test_submit_recording_swallows_encode_errors(monkeypatch):
    _FakeClient.calls.clear()
    monkeypatch.setattr(recording_job.httpx, "AsyncClient", _FakeClient)
    # Non-bytes payload fails WAV encoding inside the handoff; that must be
    # warn-and-return, never an exception escaping the background task.
    asyncio.run(submit_recording(ORIGIN, "not-bytes"))
    assert _FakeClient.calls == []


def test_drain_awaits_own_in_flight_handoff(monkeypatch):
    submitted = []

    async def slow_submit(origin, pcm):
        await asyncio.sleep(0.05)
        submitted.append((origin, bytes(pcm)))

    monkeypatch.setattr(recording_job, "submit_recording", slow_submit)

    async def run():
        proc = SessionRecording(ORIGIN)
        proc.pcm.extend(_pcm())
        proc.finish()
        assert recording_job.PENDING
        await proc.drain(timeout=5.0)
        assert proc._submit_task is None
        assert not recording_job.PENDING

    asyncio.run(run())
    assert submitted == [(ORIGIN, _pcm())]


def test_drain_never_touches_another_sessions_handoff(monkeypatch):
    submitted = []

    async def submit(origin, pcm):
        await asyncio.sleep(0.05 if pcm[:1] == b"\x01" else 0.3)
        submitted.append(bytes(pcm))

    monkeypatch.setattr(recording_job, "submit_recording", submit)

    async def run():
        mine = SessionRecording(ORIGIN)
        mine.pcm.extend(b"\x01\x00" * 16000)
        mine.finish()
        other = SessionRecording(ORIGIN)
        other.pcm.extend(b"\x02\x00" * 16000)
        other.finish()
        await mine.drain(timeout=5.0)
        # The other session's slower handoff is still in flight, uncancelled.
        assert other._submit_task is not None and not other._submit_task.cancelled()
        await other.drain(timeout=5.0)

    asyncio.run(run())
    assert submitted == [b"\x01\x00" * 16000, b"\x02\x00" * 16000]


def test_non_mono_audio_warns_once_and_captures_nothing(monkeypatch):
    monkeypatch.setattr(FrameProcessor, "process_frame", AsyncMock())
    messages = []
    sink_id = recording_job.logger.add(lambda m: messages.append(m.record["message"]), level="WARNING")

    async def run():
        proc = SessionRecording(ORIGIN)
        proc.push_frame = AsyncMock()
        await proc.process_frame(StartFrame(), None)
        frame = InputAudioRawFrame(audio=_pcm(), sample_rate=16000, num_channels=2)
        await proc.process_frame(frame, None)
        await proc.process_frame(frame, None)
        assert not proc.pcm

    try:
        asyncio.run(run())
    finally:
        recording_job.logger.remove(sink_id)
    warnings = [m for m in messages if "non-mono" in m]
    assert len(warnings) == 1



def test_drain_reports_resistant_task_without_releasing_its_queue_slot(monkeypatch):
    messages = []
    monkeypatch.setattr(recording_job.logger, "warning", messages.append)

    async def scenario():
        started = asyncio.Event()
        release = asyncio.Event()

        async def submit(_origin, _pcm):
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()

        monkeypatch.setattr(recording_job, "submit_recording", submit)
        proc = SessionRecording(ORIGIN)
        proc.pcm.extend(_pcm())
        proc.finish()
        task = proc._submit_task
        await started.wait()
        try:
            await proc.drain(timeout=0)
            assert task in recording_job.PENDING
            assert any("still pending after cancellation" in message for message in messages)
        finally:
            release.set()
            await task
        assert task not in recording_job.PENDING

    asyncio.run(scenario())
