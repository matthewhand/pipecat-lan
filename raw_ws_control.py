"""Control replies and client events for the raw-PCM WebSocket transport.

Placed right after STT in the pipeline, this processor sees:

* ``InputTransportMessageFrame`` (client JSON) flowing downstream: answered
  here (ping/hello/image) and not forwarded.
* ``TranscriptionFrame`` flowing downstream: echoed to the client as a
  ``transcript`` event (opt-out with ``RAW_WS_SEND_TRANSCRIPTS=0``) and forwarded.
* User/bot speaking frames (broadcast upstream by the user aggregator and
  output transport): turned into one event per state change and forwarded.

Messages leave through ``send`` (in production: an urgent transport message
queued straight onto the output transport, so they are not delayed behind TTS).
"""
import time
from collections.abc import Awaitable, Callable

from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    CancelFrame,
    EndFrame,
    Frame,
    InputTransportMessageFrame,
    StopFrame,
    TranscriptionFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from client_admission import ClientAdmission
from vision_tool import ImageStore, parse_image_message

PROTOCOL_VERSION = 1


def _audio(rate: int) -> dict:
    return {"encoding": "s16le", "sample_rate": rate, "channels": 1}


def control_reply(
    message: dict,
    *,
    input_sample_rate: int,
    output_sample_rate: int,
    image_store: ImageStore | None = None,
    admission: ClientAdmission | None = None,
    lease: tuple[str, int] | None = None,
) -> dict:
    """Return the server's reply to one client JSON control message."""
    kind = message.get("type")
    if kind == "ping":
        if admission is not None and lease is not None and not admission.touch(*lease):
            return {"type": "error", "code": "lease_lost", "for": "ping", "id": message.get("id")}
        return {"type": "pong", "id": message.get("id"), "server_time": time.time()}
    if kind == "hello":
        reply = {
            "type": "ready",
            "protocol": PROTOCOL_VERSION,
            "input": _audio(input_sample_rate),
            "output": _audio(output_sample_rate),
        }
        if admission is not None:
            client = message.get("client")
            generation = lease[1] if lease else None
            admitted, session = admission.admit(client or (lease[0] if lease else None), generation)
            if not admitted:
                return {
                    "type": "error", "code": "busy", "for": "hello",
                    "detail": "another voice session is active; wait and reconnect",
                    "active_client": session,
                }
            reply["session"] = session
            reply["generation"] = admission.generation
            reply["ping_interval_s"] = admission.ping_interval_s
        return reply
    if kind == "bye":
        if admission is not None and lease is not None:
            admission.release(*lease)
        return {"type": "bye"}
    if kind == "image":
        if image_store is None:
            return {"type": "error", "code": "not_implemented", "for": "image",
                    "detail": "image messages are reserved for the vision step"}
        try:
            raw = parse_image_message(message)
        except ValueError as exc:
            return {"type": "error", "code": "invalid_image", "for": "image", "detail": str(exc)}
        seq = image_store.put(raw)
        return {"type": "image_ack", "bytes": len(raw), "seq": seq}
    return {"type": "error", "code": "unknown_type", "for": str(kind)[:64],
            "detail": "unsupported message type"}


Send = Callable[[dict], Awaitable[None]]

_SPEAKING_EVENTS = {
    UserStartedSpeakingFrame: ("user", True, "user_started_speaking"),
    UserStoppedSpeakingFrame: ("user", False, "user_stopped_speaking"),
    BotStartedSpeakingFrame: ("bot", True, "bot_started_speaking"),
    BotStoppedSpeakingFrame: ("bot", False, "bot_stopped_speaking"),
}


class RawWSControlProcessor(FrameProcessor):
    def __init__(self, send: Send, *, input_sample_rate: int, output_sample_rate: int,
                 send_transcripts: bool = True, image_store: ImageStore | None = None,
                 admission: ClientAdmission | None = None, **kwargs):
        super().__init__(**kwargs)
        self.send = send
        self.image_store = image_store
        self.admission = admission
        self._send = send
        self._rates = dict(input_sample_rate=input_sample_rate,
                           output_sample_rate=output_sample_rate)
        self._send_transcripts = send_transcripts
        self._speaking = {"user": False, "bot": False}
        self._lease: tuple[str, int] | None = None

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if isinstance(frame, (CancelFrame, EndFrame, StopFrame)) and self.admission and self._lease:
            self.admission.release(*self._lease)
            self._lease = None

        if isinstance(frame, InputTransportMessageFrame):
            if isinstance(frame.message, dict):
                reply = control_reply(frame.message, **self._rates, image_store=self.image_store,
                                      admission=self.admission, lease=self._lease)
                if reply["type"] == "ready" and "session" in reply:
                    self._lease = (reply["session"], reply["generation"])
                elif reply["type"] == "bye":
                    self._lease = None
                await self._send(reply)
            return

        if isinstance(frame, TranscriptionFrame) and self._send_transcripts and frame.text.strip():
            await self._send({"type": "transcript", "text": frame.text, "final": True})

        event = _SPEAKING_EVENTS.get(type(frame))
        if event:
            who, speaking, name = event
            if self._speaking[who] != speaking:
                self._speaking[who] = speaking
                await self._send({"type": name})

        await self.push_frame(frame, direction)
