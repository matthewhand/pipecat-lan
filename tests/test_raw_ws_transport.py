"""No-network contract tests for the raw-PCM WebSocket transport (thin clients such as a Pi Zero)."""
import asyncio
import json

import numpy as np
import pytest
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    InputAudioRawFrame,
    InputTransportMessageFrame,
    InterruptionFrame,
    OutputAudioRawFrame,
    OutputTransportMessageFrame,
    OutputTransportMessageUrgentFrame,
    TranscriptionFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection
from pipecat.tests.utils import run_test

import config
from raw_pcm_serializer import MAX_AUDIO_MESSAGE_BYTES, MAX_TEXT_MESSAGE_BYTES, RawPCMSerializer
from raw_ws_control import PROTOCOL_VERSION, RawWSControlProcessor, control_reply


class FakeSetup:
    audio_in_sample_rate = 16000
    audio_out_sample_rate = 24000


def run(coro):
    return asyncio.run(coro)


async def ready_serializer(**kwargs):
    serializer = RawPCMSerializer(**kwargs)
    await serializer.setup(FakeSetup())
    return serializer


def tone(rate, seconds=0.1, freq=440):
    t = np.arange(int(rate * seconds)) / rate
    return (np.sin(2 * np.pi * freq * t) * 8000).astype("<i2").tobytes()


# --- client -> server binary audio -----------------------------------------

def test_binary_pcm_becomes_mono_input_audio_at_pipeline_rate():
    pcm = tone(16000)
    frame = run(_deserialize(pcm))
    assert isinstance(frame, InputAudioRawFrame)
    assert frame.audio == pcm
    assert frame.sample_rate == 16000
    assert frame.num_channels == 1


async def _deserialize(data, **kwargs):
    serializer = await ready_serializer(**kwargs)
    return await serializer.deserialize(data)


def test_odd_length_binary_carries_the_dangling_byte_to_the_next_message():
    async def scenario():
        serializer = await ready_serializer()
        first = await serializer.deserialize(b"\x01\x02\x03")
        second = await serializer.deserialize(b"\x04\x05\x06")
        return first, second
    first, second = run(scenario())
    assert first.audio == b"\x01\x02"
    assert second.audio == b"\x03\x04\x05\x06"


def test_single_byte_binary_yields_no_frame_yet():
    assert run(_deserialize(b"\x01")) is None


def test_oversized_binary_message_is_dropped():
    assert run(_deserialize(b"\x00" * (MAX_AUDIO_MESSAGE_BYTES + 2))) is None


@pytest.mark.parametrize("extra", [1, 2])
def test_stream_alignment_after_oversized_audio(extra):
    async def scenario():
        serializer = RawPCMSerializer()
        assert await serializer.deserialize(b"\x01") is None
        assert await serializer.deserialize(b"\x02" * (MAX_AUDIO_MESSAGE_BYTES + extra)) is None
        prefix = b"\x03" if extra == 2 else b""
        frame = await serializer.deserialize(prefix + b"\x04\x05")
        assert frame.audio == b"\x04\x05"
    run(scenario())


def test_client_input_rate_is_resampled_to_pipeline_rate():
    frame = run(_deserialize(tone(8000, seconds=0.5), client_input_sample_rate=8000))
    assert frame.sample_rate == 16000
    # 0.5 s at 16 kHz S16LE is 16000 bytes; a streaming resampler may hold back a little.
    assert 12000 <= len(frame.audio) <= 16000
    assert len(frame.audio) % 2 == 0


# --- client -> server JSON text --------------------------------------------

def test_json_object_with_type_becomes_input_transport_message():
    frame = run(_deserialize(json.dumps({"type": "ping", "id": 7})))
    assert isinstance(frame, InputTransportMessageFrame)
    assert frame.message == {"type": "ping", "id": 7}


@pytest.mark.parametrize("text", [
    "not json", "[1, 2]", "{}", '{"type": 5}', '"ping"',
])
def test_invalid_json_control_messages_are_ignored(text):
    assert run(_deserialize(text)) is None


def test_oversized_text_message_is_ignored():
    text = json.dumps({"type": "image", "jpeg_b64": "A" * MAX_TEXT_MESSAGE_BYTES})
    assert run(_deserialize(text)) is None


# --- server -> client ------------------------------------------------------

async def _serialize(frame, **kwargs):
    serializer = await ready_serializer(**kwargs)
    return await serializer.serialize(frame)


def test_tts_audio_is_sent_as_raw_pcm_at_client_output_rate():
    pcm24 = tone(24000, seconds=0.5)
    out = run(_serialize(OutputAudioRawFrame(audio=pcm24, sample_rate=24000, num_channels=1),
                         client_output_sample_rate=16000))
    assert isinstance(out, bytes)
    # 0.5 s at 16 kHz S16LE is 16000 bytes.
    assert 12000 <= len(out) <= 16000
    assert len(out) % 2 == 0


def test_tts_audio_passes_through_when_rates_match():
    pcm24 = tone(24000)
    out = run(_serialize(OutputAudioRawFrame(audio=pcm24, sample_rate=24000, num_channels=1),
                         client_output_sample_rate=24000))
    assert out == pcm24


def test_interruption_tells_the_client_to_flush_playback():
    out = run(_serialize(InterruptionFrame()))
    assert json.loads(out) == {"type": "interrupt"}


@pytest.mark.parametrize("cls", [OutputTransportMessageFrame, OutputTransportMessageUrgentFrame])
def test_transport_messages_are_sent_as_json_text(cls):
    out = run(_serialize(cls(message={"type": "pong", "id": 1})))
    assert isinstance(out, str)
    assert json.loads(out) == {"type": "pong", "id": 1}


def test_rtvi_messages_are_not_leaked_to_raw_clients():
    out = run(_serialize(OutputTransportMessageUrgentFrame(message={"label": "rtvi-ai", "type": "x"})))
    assert out is None


def test_unrelated_frames_serialize_to_nothing():
    assert run(_serialize(TranscriptionFrame(text="hi", user_id="u", timestamp="t"))) is None


# --- control protocol ------------------------------------------------------

RATES = dict(input_sample_rate=16000, output_sample_rate=16000)


def test_ping_gets_pong_echoing_id():
    reply = control_reply({"type": "ping", "id": "abc"}, **RATES)
    assert reply["type"] == "pong"
    assert reply["id"] == "abc"
    assert isinstance(reply["server_time"], float)


def test_hello_gets_ready_with_audio_contract():
    reply = control_reply({"type": "hello", "client": "pizero"}, **RATES)
    assert reply == {
        "type": "ready",
        "protocol": PROTOCOL_VERSION,
        "input": {"encoding": "s16le", "sample_rate": 16000, "channels": 1},
        "output": {"encoding": "s16le", "sample_rate": 16000, "channels": 1},
    }


def test_image_is_reserved_and_reports_not_implemented():
    reply = control_reply({"type": "image", "jpeg_b64": "/9j/"}, **RATES)
    assert reply == {"type": "error", "code": "not_implemented", "for": "image",
                     "detail": "image messages are reserved for the vision step"}


def test_unknown_message_type_reports_error():
    reply = control_reply({"type": "dance"}, **RATES)
    assert reply["type"] == "error"
    assert reply["code"] == "unknown_type"
    assert reply["for"] == "dance"


def collecting_processor(**kwargs):
    sent = []

    async def send(message):
        sent.append(message)

    return RawWSControlProcessor(send, **RATES, **kwargs), sent


def test_processor_answers_control_messages_without_forwarding_them():
    processor, sent = collecting_processor()
    down, _ = run(run_test(
        processor,
        frames_to_send=[InputTransportMessageFrame(message={"type": "ping", "id": 1})],
        expected_down_frames=[],
    ))
    assert [m["type"] for m in sent] == ["pong"]


def test_processor_emits_transcript_and_forwards_the_transcription():
    processor, sent = collecting_processor()
    run(run_test(
        processor,
        frames_to_send=[TranscriptionFrame(text="what can you see", user_id="", timestamp="t")],
        expected_down_frames=[TranscriptionFrame],
    ))
    assert sent == [{"type": "transcript", "text": "what can you see", "final": True}]


def test_processor_can_withhold_transcripts():
    processor, sent = collecting_processor(send_transcripts=False)
    run(run_test(
        processor,
        frames_to_send=[TranscriptionFrame(text="private", user_id="", timestamp="t")],
        expected_down_frames=[TranscriptionFrame],
    ))
    assert sent == []


def test_processor_emits_speaking_events_once_per_state_change():
    processor, sent = collecting_processor()
    run(run_test(
        processor,
        frames_to_send=[
            UserStartedSpeakingFrame(), UserStartedSpeakingFrame(), UserStoppedSpeakingFrame(),
            BotStartedSpeakingFrame(), BotStoppedSpeakingFrame(), BotStoppedSpeakingFrame(),
        ],
        frames_to_send_direction=FrameDirection.UPSTREAM,
        expected_up_frames=[
            UserStartedSpeakingFrame, UserStartedSpeakingFrame, UserStoppedSpeakingFrame,
            BotStartedSpeakingFrame, BotStoppedSpeakingFrame, BotStoppedSpeakingFrame,
        ],
    ))
    assert [m["type"] for m in sent] == [
        "user_started_speaking", "user_stopped_speaking",
        "bot_started_speaking", "bot_stopped_speaking",
    ]


# --- configuration ---------------------------------------------------------

def test_websocket_audio_settings_defaults(monkeypatch):
    for name in ("RAW_WS_INPUT_SAMPLE_RATE", "RAW_WS_OUTPUT_SAMPLE_RATE", "RAW_WS_SEND_TRANSCRIPTS"):
        monkeypatch.delenv(name, raising=False)
    ws = config.WebSocketAudioSettings.from_env()
    assert (ws.input_sample_rate, ws.output_sample_rate, ws.send_transcripts) == (16000, 16000, True)


def test_websocket_audio_settings_overrides(monkeypatch):
    monkeypatch.setenv("RAW_WS_INPUT_SAMPLE_RATE", "48000")
    monkeypatch.setenv("RAW_WS_OUTPUT_SAMPLE_RATE", "22050")
    monkeypatch.setenv("RAW_WS_SEND_TRANSCRIPTS", "0")
    ws = config.WebSocketAudioSettings.from_env()
    assert (ws.input_sample_rate, ws.output_sample_rate, ws.send_transcripts) == (48000, 22050, False)


@pytest.mark.parametrize("name,value", [
    ("RAW_WS_INPUT_SAMPLE_RATE", "12345"),
    ("RAW_WS_OUTPUT_SAMPLE_RATE", "abc"),
    ("RAW_WS_SEND_TRANSCRIPTS", "maybe"),
])
def test_websocket_audio_settings_reject_bad_values(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        config.WebSocketAudioSettings.from_env()


# --- transport selection ---------------------------------------------------

class FakeWebSocket:
    client_state = None
    application_state = None


def test_websocket_runner_args_select_raw_pcm_fastapi_transport():
    from pipecat.runner.types import WebSocketRunnerArguments
    from pipecat.transports.websocket.fastapi import FastAPIWebsocketTransport
    from lan_transport import create_transport

    args = WebSocketRunnerArguments(websocket=FakeWebSocket(), transport_type="websocket")
    ws = config.WebSocketAudioSettings(input_sample_rate=16000, output_sample_rate=22050, send_transcripts=True)
    transport, control, enable_rtvi = create_transport(args, ws_settings=ws)
    assert isinstance(transport, FastAPIWebsocketTransport)
    # Raw clients do not speak RTVI; the default RTVI processor would warn on every ping.
    assert enable_rtvi is False
    assert isinstance(control, RawWSControlProcessor)
    params = transport._params
    assert isinstance(params.serializer, RawPCMSerializer)
    assert params.serializer.client_output_sample_rate == 22050
    assert params.audio_in_enabled and params.audio_out_enabled
    assert not params.add_wav_header


def test_unsupported_runner_args_fail_closed():
    from pipecat.runner.types import RunnerArguments
    from lan_transport import create_transport

    with pytest.raises(ValueError):
        create_transport(RunnerArguments())


def test_webrtc_runner_args_select_smallwebrtc_transport_without_control():
    from unittest.mock import Mock

    from pipecat.runner.types import SmallWebRTCRunnerArguments
    from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport

    from lan_transport import create_transport

    transport, control, enable_rtvi = create_transport(
        SmallWebRTCRunnerArguments(webrtc_connection=Mock()))
    assert isinstance(transport, SmallWebRTCTransport)
    # Browser/WebRTC path keeps Pipecat's default RTVI and needs no raw-WS
    # control processor or admission lease.
    assert control is None
    assert enable_rtvi is None
