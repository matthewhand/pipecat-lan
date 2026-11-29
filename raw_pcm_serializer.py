"""Raw PCM frame serializer for thin WebSocket voice clients (e.g. a Pi Zero W).

Wire contract (see README "WebSocket raw-audio transport"):

* Binary messages, both directions: headerless signed 16-bit little-endian
  mono PCM (``s16le``). Client -> server at ``client_input_sample_rate``;
  server -> client at ``client_output_sample_rate``.
* Text messages, both directions: one JSON object with a string ``type``.

The serializer only converts bytes <-> frames. Control replies and events are
produced by :class:`raw_ws_control.RawWSControlProcessor`.
"""
import json

from loguru import logger
from pipecat.audio.utils import create_stream_resampler
from pipecat.frames.frames import (
    Frame,
    InputAudioRawFrame,
    InputTransportMessageFrame,
    InterruptionFrame,
    OutputAudioRawFrame,
    OutputTransportMessageFrame,
    OutputTransportMessageUrgentFrame,
)
from pipecat.processors.frame_processor import FrameProcessorSetup
from pipecat.serializers.base_serializer import FrameSerializer

# 64 KiB is 2 s of 16 kHz mono S16LE; real clients send 20-100 ms chunks.
MAX_AUDIO_MESSAGE_BYTES = 64 * 1024
# Room for a future base64 JPEG snapshot (`image` message) without unbounded parsing.
MAX_TEXT_MESSAGE_BYTES = 1024 * 1024


class RawPCMSerializer(FrameSerializer):
    """Headerless S16LE mono PCM over binary messages, JSON objects over text messages."""

    def __init__(self, *, client_input_sample_rate: int = 16000,
                 client_output_sample_rate: int = 16000, **kwargs):
        super().__init__(**kwargs)
        self.client_input_sample_rate = client_input_sample_rate
        self.client_output_sample_rate = client_output_sample_rate
        self._pipeline_input_sample_rate = client_input_sample_rate
        self._carry = b""
        self._skip_byte = False
        self._input_resampler = create_stream_resampler(
            clear_after_secs=self._params.resampler_clear_after_secs)
        self._output_resampler = create_stream_resampler(
            clear_after_secs=self._params.resampler_clear_after_secs)

    async def setup(self, setup: FrameProcessorSetup):
        self._pipeline_input_sample_rate = setup.audio_in_sample_rate

    async def serialize(self, frame: Frame) -> str | bytes | None:
        if isinstance(frame, OutputAudioRawFrame):
            audio = frame.audio
            if frame.num_channels != 1:
                logger.warning("raw_ws dropping non-mono output audio frame")
                return None
            if frame.sample_rate != self.client_output_sample_rate:
                audio = await self._output_resampler.resample(
                    audio, frame.sample_rate, self.client_output_sample_rate)
            return audio or None
        if isinstance(frame, InterruptionFrame):
            return json.dumps({"type": "interrupt"})
        if isinstance(frame, (OutputTransportMessageFrame, OutputTransportMessageUrgentFrame)):
            if self.should_ignore_frame(frame):
                return None
            if isinstance(frame.message, dict) and isinstance(frame.message.get("type"), str):
                return json.dumps(frame.message, separators=(",", ":"))
            return None
        return None

    async def deserialize(self, data: str | bytes) -> Frame | None:
        if isinstance(data, (bytes, bytearray)):
            return await self._deserialize_audio(bytes(data))
        return self._deserialize_text(data)

    async def _deserialize_audio(self, data: bytes) -> Frame | None:
        if len(data) > MAX_AUDIO_MESSAGE_BYTES:
            logger.warning("raw_ws dropping oversized audio message ({} bytes)", len(data))
            # Drop the incomplete sample but keep the stream's byte phase.
            self._skip_byte = bool((len(self._carry) + self._skip_byte + len(data)) % 2)
            self._carry = b""
            return None
        if self._skip_byte and data:
            data = data[1:]
            self._skip_byte = False
        data = self._carry + data
        usable = len(data) - (len(data) % 2)
        self._carry = data[usable:]
        audio = data[:usable]
        if not audio:
            return None
        if self.client_input_sample_rate != self._pipeline_input_sample_rate:
            audio = await self._input_resampler.resample(
                audio, self.client_input_sample_rate, self._pipeline_input_sample_rate)
            if not audio:
                return None
        return InputAudioRawFrame(
            audio=audio, sample_rate=self._pipeline_input_sample_rate, num_channels=1)

    def _deserialize_text(self, data: str) -> Frame | None:
        if len(data) > MAX_TEXT_MESSAGE_BYTES:
            logger.warning("raw_ws dropping oversized text message ({} chars)", len(data))
            return None
        try:
            message = json.loads(data)
        except ValueError:
            logger.warning("raw_ws dropping non-JSON text message")
            return None
        if not isinstance(message, dict) or not isinstance(message.get("type"), str):
            logger.warning("raw_ws dropping text message without a string 'type'")
            return None
        return InputTransportMessageFrame(message=message)
