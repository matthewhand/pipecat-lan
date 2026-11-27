"""Pick the Pipecat transport for a runner session.

``-t webrtc`` keeps the existing SmallWebRTC browser/Playground path unchanged.
``-t websocket`` serves ``/ws-client`` with the raw-PCM contract for thin
clients that cannot run WebRTC (e.g. a single-core Pi Zero W).
"""
from typing import NamedTuple

from pipecat.frames.frames import OutputTransportMessageUrgentFrame
from pipecat.runner.types import SmallWebRTCRunnerArguments, WebSocketRunnerArguments
from pipecat.transports.base_transport import BaseTransport, TransportParams

from client_admission import ClientAdmission
from config import WebSocketAudioSettings
from raw_pcm_serializer import RawPCMSerializer
from raw_ws_control import RawWSControlProcessor
from vision_tool import ImageStore

# One gate per runner process: a kiosk and a browser must not open two sessions.
CLIENT_ADMISSION = ClientAdmission()


class LanTransport(NamedTuple):
    transport: BaseTransport
    # Inserted after STT for raw WebSocket sessions; None for WebRTC.
    control: RawWSControlProcessor | None
    # Passed to PipelineWorker(enable_rtvi=...). None keeps Pipecat's default (WebRTC
    # Playground needs RTVI); raw clients do not speak RTVI, so it is disabled for them.
    enable_rtvi: bool | None


def create_transport(runner_args, ws_settings: WebSocketAudioSettings | None = None) -> LanTransport:
    if isinstance(runner_args, WebSocketRunnerArguments):
        from pipecat.transports.websocket.fastapi import (
            FastAPIWebsocketParams, FastAPIWebsocketTransport,
        )
        ws = ws_settings or WebSocketAudioSettings.from_env()
        transport = FastAPIWebsocketTransport(
            websocket=runner_args.websocket,
            params=FastAPIWebsocketParams(
                audio_in_enabled=True,
                audio_out_enabled=True,
                add_wav_header=False,
                serializer=RawPCMSerializer(
                    client_input_sample_rate=ws.input_sample_rate,
                    client_output_sample_rate=ws.output_sample_rate,
                ),
            ),
        )

        async def send(message: dict):
            await transport.output().queue_frame(OutputTransportMessageUrgentFrame(message=message))

        control = RawWSControlProcessor(
            send,
            input_sample_rate=ws.input_sample_rate,
            output_sample_rate=ws.output_sample_rate,
            send_transcripts=ws.send_transcripts,
            image_store=ImageStore(),
            admission=CLIENT_ADMISSION,
        )
        return LanTransport(transport, control, False)

    if isinstance(runner_args, SmallWebRTCRunnerArguments):
        from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
        return LanTransport(SmallWebRTCTransport(
            webrtc_connection=runner_args.webrtc_connection,
            params=TransportParams(audio_in_enabled=True, audio_out_enabled=True),
        ), None, None)

    raise ValueError(f"unsupported runner transport: {type(runner_args).__name__}; use -t webrtc or -t websocket")
