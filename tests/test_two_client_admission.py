"""Synthetic, fixture-only two-client admission tests (issue #7).

No network, microphone, user audio or live inference: each client is a scripted
control-message sender with a recorder for server replies. Physical kiosk and
browser acceptance stays a separate, later exercise.
"""
import asyncio
from pathlib import Path

import pytest
from pipecat.frames.frames import CancelFrame, EndFrame, InputTransportMessageFrame, StopFrame
from pipecat.processors.frame_processor import FrameDirection
from pipecat.tests.utils import run_test

from client_admission import ClientAdmission
from raw_ws_control import RawWSControlProcessor, control_reply

RATES = dict(input_sample_rate=16000, output_sample_rate=16000)


class SyntheticClient:
    """A scripted client; a synthetic microphone opens only after `ready`."""

    def __init__(self, name: str, admission: ClientAdmission):
        self.name = name
        self.admission = admission
        self.replies: list[dict] = []
        self.mic_opened = False

        async def send(message: dict):
            self.replies.append(message)

        self.processor = RawWSControlProcessor(send, **RATES, admission=admission)

    lease: tuple[str, int] | None = None

    def hello(self) -> dict:
        reply = control_reply(
            {"type": "hello", "client": self.name}, **RATES, admission=self.admission,
            lease=self.lease,
        )
        self.replies.append(reply)
        if reply["type"] == "ready":
            self.lease = (reply["session"], reply["generation"])
            self.mic_opened = True
        return reply

    def bye(self) -> dict:
        return control_reply({"type": "bye"}, **RATES, admission=self.admission,
                             lease=self.lease)


def test_admission_module_uses_no_threading_lock():
    src = (Path(__file__).resolve().parents[1] / "client_admission.py").read_text()
    assert "threading" not in src
    assert "asyncio.Lock" not in src


def test_concurrent_admission_is_safe_on_one_event_loop():
    async def scenario():
        gate = ClientAdmission()

        async def hello(index):
            await asyncio.sleep(0)
            return gate.admit(f"client-{index}")

        results = await asyncio.gather(*(hello(i) for i in range(12)))
        assert sum(ok for ok, _ in results) == 1
        assert gate.active_client in {name for _, name in results if name}

    asyncio.run(scenario())


def test_ready_advertises_heartbeat_that_renews_short_leases():
    now = [0.0]
    gate = ClientAdmission(ttl_s=3, clock=lambda: now[0])
    client = SyntheticClient("kiosk", gate)
    interval = client.hello()["ping_interval_s"]
    assert interval == 1.0
    for _ in range(6):
        now[0] += interval
        reply = control_reply({"type": "ping"}, **RATES, admission=gate, lease=client.lease)
        assert reply["type"] == "pong"
    assert not gate.admit("another")[0]


def test_first_client_gets_turn_lock():
    admission = ClientAdmission()
    kiosk = SyntheticClient("kiosk", admission)

    reply = kiosk.hello()

    assert reply["type"] == "ready"
    assert reply["session"] == "kiosk"
    assert admission.active_client == "kiosk"
    assert kiosk.mic_opened


def test_second_client_receives_busy_rejection():
    admission = ClientAdmission()
    kiosk = SyntheticClient("kiosk", admission)
    browser = SyntheticClient("browser", admission)
    assert kiosk.hello()["type"] == "ready"

    asyncio.run(run_test(
        browser.processor,
        frames_to_send=[InputTransportMessageFrame(message={"type": "hello", "client": "browser"})],
        expected_down_frames=[],
    ))

    reply = browser.replies[-1]
    assert reply["type"] == "error"
    assert reply["code"] == "busy"
    assert "wait" in reply["detail"].lower()
    assert reply["active_client"] == "kiosk"
    assert not browser.mic_opened
    assert admission.active_client == "kiosk"
    assert all(m["type"] not in ("interrupt", "error") for m in kiosk.replies)


def test_second_client_waits_then_admitted_after_release():
    admission = ClientAdmission()
    kiosk = SyntheticClient("kiosk", admission)
    browser = SyntheticClient("browser", admission)
    kiosk.hello()
    assert browser.hello()["code"] == "busy"

    assert admission.release("browser", admission.generation) is False
    assert admission.release("kiosk", admission.generation) is True

    ready = browser.hello()
    assert ready["type"] == "ready"
    assert ready["session"] == "browser"
    assert browser.mic_opened
    assert admission.active_client == "browser"


def test_concurrent_hello_race():
    async def scenario():
        admission = ClientAdmission()
        clients = [SyntheticClient(f"client-{i}", admission) for i in range(12)]

        async def greet(client):
            await asyncio.sleep(0)
            return client.hello()

        replies = await asyncio.gather(*(greet(client) for client in clients))

        winners = [client for client, reply in zip(clients, replies) if reply["type"] == "ready"]
        assert len(winners) == 1
        assert sum(reply.get("code") == "busy" for reply in replies) == len(clients) - 1
        assert admission.active_client == winners[0].name
        assert sum(client.mic_opened for client in clients) == 1

    asyncio.run(scenario())


def test_abandoned_session_expires_after_ttl():
    clock = [0.0]
    admission = ClientAdmission(ttl_s=30.0, clock=lambda: clock[0])
    assert admission.admit("kiosk")[0]

    clock[0] = 31.0
    ok, session = admission.admit("browser")

    assert ok and session == "browser"


def test_connection_bound_heartbeat_and_bye():
    clock = [0.0]
    admission = ClientAdmission(ttl_s=30.0, clock=lambda: clock[0])
    kiosk = SyntheticClient("kiosk", admission)
    impostor = SyntheticClient("kiosk", admission)
    first_ready = kiosk.hello()
    assert impostor.hello()["code"] == "busy"
    assert kiosk.hello()["generation"] == first_ready["generation"]
    impostor.bye()
    assert admission.active_client == "kiosk"

    clock[0] = 20.0
    control_reply({"type": "ping"}, **RATES, admission=admission, lease=kiosk.lease)
    clock[0] = 31.0
    assert impostor.hello()["code"] == "busy"

    clock[0] = 51.0
    assert control_reply({"type": "ping"}, **RATES, admission=admission, lease=kiosk.lease)["code"] == "lease_lost"
    assert impostor.hello()["type"] == "ready"
    kiosk.bye()
    assert admission.active_client == "kiosk"
    assert admission.generation == impostor.lease[1]


def test_release_rejects_stale_generation():
    admission = ClientAdmission()
    admission.admit("kiosk")
    first_generation = admission.generation
    assert admission.release("kiosk", first_generation) is True

    admission.admit("kiosk")
    second_generation = admission.generation
    assert second_generation > first_generation
    assert admission.release("kiosk", first_generation) is False
    assert admission.active_client == "kiosk"


def test_kiosk_browser_personas():
    admission = ClientAdmission()
    kiosk = SyntheticClient("kiosk", admission)
    browser = SyntheticClient("browser", admission)

    assert kiosk.hello()["type"] == "ready"
    assert browser.hello()["code"] == "busy"
    # Re-hello keeps the admitted session: no interruption or double admission.
    assert kiosk.hello()["type"] == "ready"
    assert browser.hello()["code"] == "busy"
    assert admission.active_client == "kiosk"

    assert kiosk.bye()["type"] == "bye"
    assert admission.active_client is None
    assert browser.hello()["type"] == "ready"


@pytest.mark.parametrize("frame_type", [CancelFrame, EndFrame, StopFrame])
def test_shutdown_releases_admitted_slot_without_a_bye(frame_type):
    admission = ClientAdmission()
    kiosk = SyntheticClient("kiosk", admission)
    asyncio.run(run_test(
        kiosk.processor,
        frames_to_send=[InputTransportMessageFrame(message={"type": "hello", "client": "kiosk"})],
        expected_down_frames=[],
    ))
    assert kiosk.replies[-1]["type"] == "ready"

    asyncio.run(kiosk.processor.process_frame(frame_type(), FrameDirection.DOWNSTREAM))

    assert admission.active_client is None
    assert SyntheticClient("browser", admission).hello()["type"] == "ready"
