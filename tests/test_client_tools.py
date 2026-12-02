"""Client-supplied persona/tools for WebRTC sessions (issue #19). Offline."""
import asyncio
import functools
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.frames.frames import FunctionCallResultFrame

import client_tools as ct


def run_async(fn):
    @functools.wraps(fn)
    def wrapper(*a, **k):
        return asyncio.run(fn(*a, **k))
    return wrapper


def tool(name, desc="does a thing", props=None):
    return {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": props or {}},
    }}


# ---- parsing and caps -------------------------------------------------------

def test_no_body_means_no_client_config():
    for body in (None, {}, {"voice_mode": "pipecat"}, "junk", []):
        cfg = ct.parse_client_config(body)
        assert cfg.instructions is None
        assert cfg.tools == []


def test_valid_tools_and_instructions_are_parsed():
    body = {"voice_mode": "pipecat", "persona": "reachy",
            "instructions": "  You are Reachy.  ",
            "tools": [tool("get_mode"), tool("set_mode", props={"mode": {"type": "string"}})]}
    cfg = ct.parse_client_config(body)
    assert cfg.instructions == "You are Reachy."
    assert [t.name for t in cfg.tools] == ["get_mode", "set_mode"]
    assert cfg.tools[1].properties == {"mode": {"type": "string"}}
    assert cfg.tools[0].required == []


def test_bare_function_objects_are_accepted():
    cfg = ct.parse_client_config({"tools": [{"name": "get_mode", "description": "x",
                                             "parameters": {"type": "object", "properties": {}}}]})
    assert [t.name for t in cfg.tools] == ["get_mode"]


def test_invalid_entries_are_dropped_individually():
    body = {"tools": [
        "nope", {"type": "function"}, tool("bad name!"), tool("x" * 65),
        tool("ok_one"), tool("ok_one"),  # duplicate dropped
        {"type": "function", "function": {"name": "params_not_obj", "parameters": "str"}},
    ]}
    cfg = ct.parse_client_config(body)
    assert [t.name for t in cfg.tools] == ["ok_one"]


def test_reserved_server_tool_names_are_dropped():
    cfg = ct.parse_client_config({"tools": [tool("look"), tool("get_mode")]})
    assert [t.name for t in cfg.tools] == ["get_mode"]


def test_tool_count_is_capped():
    cfg = ct.parse_client_config({"tools": [tool(f"t{i}") for i in range(ct.MAX_CLIENT_TOOLS + 10)]})
    assert len(cfg.tools) == ct.MAX_CLIENT_TOOLS


def test_total_schema_bytes_are_capped():
    big = "d" * (ct.MAX_TOOL_SCHEMA_BYTES - 200)
    cfg = ct.parse_client_config({"tools": [tool(f"t{i}", desc=big) for i in range(20)]})
    total = sum(len(json.dumps(ct._schema_dict(t))) for t in cfg.tools)
    assert total <= ct.MAX_TOTAL_TOOL_BYTES
    assert 0 < len(cfg.tools) < 20


def test_single_oversize_tool_is_dropped_not_fatal():
    cfg = ct.parse_client_config({"tools": [tool("huge", desc="d" * (ct.MAX_TOOL_SCHEMA_BYTES + 1)),
                                            tool("small")]})
    assert [t.name for t in cfg.tools] == ["small"]


def test_instructions_are_capped_on_utf8_bytes():
    cfg = ct.parse_client_config({"instructions": "é" * ct.MAX_INSTRUCTION_BYTES})
    assert len(cfg.instructions.encode("utf-8")) <= ct.MAX_INSTRUCTION_BYTES
    cfg = ct.parse_client_config({"instructions": 42})
    assert cfg.instructions is None


# ---- session LLM setup ------------------------------------------------------

def test_session_setup_without_client_config_matches_legacy():
    s = ct.session_llm_setup(None, has_vision=False)
    assert s.system_instruction == ct.DEFAULT_SYSTEM_INSTRUCTION
    assert s.tools is None
    assert s.allow_tools is False
    assert s.client_tool_names == []


def test_session_setup_legacy_vision():
    s = ct.session_llm_setup({}, has_vision=True)
    assert s.allow_tools is True
    assert [t.name for t in s.tools.standard_tools] == ["look"]
    assert "look tool" in s.system_instruction


def test_session_setup_with_client_tools_and_persona():
    s = ct.session_llm_setup({"instructions": "You are Reachy, a robot.",
                              "tools": [tool("get_mode")]}, has_vision=False)
    assert s.allow_tools is True
    assert isinstance(s.tools, ToolsSchema)
    assert [t.name for t in s.tools.standard_tools] == ["get_mode"]
    assert s.client_tool_names == ["get_mode"]
    assert s.system_instruction.startswith("You are Reachy, a robot.")
    assert "spoken" in s.system_instruction  # voice brevity rule kept
    assert "concise voice assistant" not in s.system_instruction


def test_session_setup_persona_only_has_no_tools():
    s = ct.session_llm_setup({"instructions": "You are Reachy."}, has_vision=False)
    assert s.allow_tools is False and s.tools is None
    assert s.system_instruction.startswith("You are Reachy.")


# ---- RTVI function-call bridge ----------------------------------------------

class FakeParams:
    def __init__(self, name="get_mode", call_id="call-1", args=None):
        self.function_name = name
        self.tool_call_id = call_id
        self.arguments = args or {}
        self.results = []

    async def result_callback(self, result, *, properties=None):
        self.results.append(result)


@run_async
async def test_bridge_forwards_call_and_returns_client_result():
    sent = []
    dispatched = asyncio.Event()

    async def send(message):
        sent.append(message)
        dispatched.set()

    bridge = ct.ClientToolBridge(send, timeout_s=2.0)
    params = FakeParams(args={"verbose": True})
    task = asyncio.create_task(bridge.handle(params))
    await asyncio.wait_for(dispatched.wait(), 2)
    assert sent == [{"label": "rtvi-ai", "type": "llm-function-call",
                     "data": {"function_name": "get_mode", "tool_call_id": "call-1",
                              "args": {"verbose": True}}}]
    assert bridge.resolve("call-1", {"ok": True, "mode": "sleep"}) is True
    await asyncio.wait_for(task, 1)
    assert params.results == [{"ok": True, "mode": "sleep"}]
    assert bridge.pending == 0


@run_async
async def test_bridge_times_out_with_structured_error():
    async def send(message):
        pass

    bridge = ct.ClientToolBridge(send, timeout_s=0.05)
    params = FakeParams()
    await bridge.handle(params)
    assert params.results == [{"ok": False, "error": "client tool timed out"}]
    assert bridge.pending == 0
    assert bridge.resolve("call-1", {"ok": True}) is False  # late result ignored


@run_async
async def test_bridge_send_failure_returns_error():
    async def send(message):
        raise RuntimeError("transport gone")

    bridge = ct.ClientToolBridge(send, timeout_s=1.0)
    params = FakeParams()
    await bridge.handle(params)
    assert params.results == [{"ok": False, "error": "client tool unavailable"}]
    assert bridge.pending == 0


@run_async
async def test_bridge_caps_oversize_results():
    async def send(message):
        pass

    bridge = ct.ClientToolBridge(send, timeout_s=1.0)
    params = FakeParams()
    task = asyncio.create_task(bridge.handle(params))
    await asyncio.sleep(0)
    bridge.resolve("call-1", "x" * (ct.MAX_TOOL_RESULT_BYTES * 2))
    await task
    out = params.results[0]
    assert len(json.dumps(out).encode()) <= ct.MAX_TOOL_RESULT_BYTES + 200
    assert out["truncated"] is True


@run_async
async def test_bridge_cancellation_notifies_client_and_clears_pending():
    sent = []
    dispatched = asyncio.Event()

    async def send(message):
        sent.append(message)
        if message["type"] == "llm-function-call":
            asyncio.get_running_loop().call_soon(dispatched.set)

    bridge = ct.ClientToolBridge(send, timeout_s=5.0)
    params = FakeParams()
    task = asyncio.create_task(bridge.handle(params))
    await asyncio.wait_for(dispatched.wait(), 2)
    assert bridge.pending == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await bridge.cancel_all()
    assert bridge.pending == 0
    assert not params.results
    assert [message["type"] for message in sent] == ["llm-function-call", "llm-function-call-cancel"]
    assert sent[-1]["data"] == {"tool_call_id": "call-1"}


@pytest.mark.parametrize("resolved", [False, True])
@run_async
async def test_cancel_during_dispatch_respects_received_result(resolved):
    started = asyncio.Event()
    sent = []
    tasks_before = asyncio.all_tasks()

    async def send(message):
        sent.append(message["type"])
        if message["type"] == "llm-function-call":
            started.set()
            await asyncio.Future()

    bridge = ct.ClientToolBridge(send, timeout_s=5)
    params = FakeParams()
    handler = asyncio.create_task(bridge.handle(params))
    await asyncio.wait_for(started.wait(), 2)
    if resolved:
        assert bridge.resolve(params.tool_call_id, "received")
    handler.cancel()
    with pytest.raises(asyncio.CancelledError):
        await handler

    assert sent == (["llm-function-call"] if resolved else
                    ["llm-function-call", "llm-function-call-cancel"])
    assert params.results == []
    assert bridge.pending == 0
    assert not bridge.resolve(params.tool_call_id, "late")
    assert asyncio.all_tasks() == tasks_before


@pytest.mark.parametrize("teardown_first", [False, True])
@run_async
async def test_handler_cancellation_overlapping_teardown_has_one_owner(teardown_first):
    started, notifying, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    tasks_before = asyncio.all_tasks()
    sent = []

    async def send(message):
        sent.append(message["type"])
        if message["type"] == "llm-function-call":
            started.set()
            await asyncio.Future()
        else:
            notifying.set()
            await release.wait()

    bridge = ct.ClientToolBridge(send, timeout_s=5)
    params = FakeParams()
    handler = asyncio.create_task(bridge.handle(params))
    await asyncio.wait_for(started.wait(), 2)
    handler.cancel()
    if teardown_first:
        # Claim pending calls before the cancelled dispatch yields to the handler.
        shutdown = asyncio.create_task(bridge.cancel_all())
    try:
        await asyncio.wait_for(notifying.wait(), 2)
        if not teardown_first:
            duplicate = FakeParams(call_id=params.tool_call_id)
            await bridge.handle(duplicate)
            assert duplicate.results == [{"ok": False, "error": "duplicate client tool call"}]
            await bridge.cancel_all()
        assert not bridge.resolve(params.tool_call_id, "late")
    finally:
        release.set()
        if teardown_first:
            await shutdown
        with pytest.raises(asyncio.CancelledError):
            await handler

    assert sent == ["llm-function-call", "llm-function-call-cancel"]
    assert params.results == []
    assert bridge.pending == 0
    assert asyncio.all_tasks() == tasks_before


@run_async
async def test_teardown_claims_result_wait_immediately_after_handler_cancel():
    sent, dispatched = [], asyncio.Event()

    async def send(message):
        sent.append(message["type"])
        if message["type"] == "llm-function-call":
            asyncio.get_running_loop().call_soon(dispatched.set)

    bridge = ct.ClientToolBridge(send, timeout_s=5)
    params = FakeParams()
    handler = asyncio.create_task(bridge.handle(params))
    await asyncio.wait_for(dispatched.wait(), 2)
    handler.cancel()
    await bridge.cancel_all()
    with pytest.raises(asyncio.CancelledError):
        await handler

    assert sent == ["llm-function-call", "llm-function-call-cancel"]
    assert params.results == []
    assert bridge.pending == 0


def test_bridge_rejects_non_utf8_result():
    assert ct._cap_result({"bad": "\ud800"}) == {
        "ok": False, "error": "unserializable client tool result",
    }


def test_timeout_env_is_bounded(monkeypatch):
    monkeypatch.setenv("PIPECAT_CLIENT_TOOL_TIMEOUT_S", "999")
    assert ct.client_tool_timeout_s() == ct.MAX_CLIENT_TOOL_TIMEOUT_S
    monkeypatch.setenv("PIPECAT_CLIENT_TOOL_TIMEOUT_S", "nope")
    assert ct.client_tool_timeout_s() == ct.DEFAULT_CLIENT_TOOL_TIMEOUT_S
    monkeypatch.delenv("PIPECAT_CLIENT_TOOL_TIMEOUT_S")
    assert ct.client_tool_timeout_s() == ct.DEFAULT_CLIENT_TOOL_TIMEOUT_S


@run_async
async def test_rtvi_processor_routes_results_to_bridge_not_pipeline():
    async def send(message):
        pass

    bridge = ct.ClientToolBridge(send, timeout_s=1.0)
    rtvi = ct.ClientToolRTVIProcessor(bridge)
    pushed = []

    async def push_frame(frame, *a, **k):
        pushed.append(frame)

    rtvi.push_frame = push_frame
    params = FakeParams()
    task = asyncio.create_task(bridge.handle(params))
    await asyncio.sleep(0)
    from pipecat.processors.frameworks.rtvi import models as RTVI
    await rtvi._handle_function_call_result(RTVI.LLMFunctionCallResultData(
        function_name="get_mode", tool_call_id="call-1", arguments={}, result={"ok": True}))
    await task
    assert params.results == [{"ok": True}]
    assert not any(isinstance(f, FunctionCallResultFrame) for f in pushed)


@run_async
async def test_rtvi_processor_without_pending_call_drops_result():
    async def send(message):
        pass

    rtvi = ct.ClientToolRTVIProcessor(ct.ClientToolBridge(send, timeout_s=1.0))
    pushed = []

    async def push_frame(frame, *a, **k):
        pushed.append(frame)

    rtvi.push_frame = push_frame
    from pipecat.processors.frameworks.rtvi import models as RTVI
    await rtvi._handle_function_call_result(RTVI.LLMFunctionCallResultData(
        function_name="get_mode", tool_call_id="stray", arguments={}, result="x"))
    assert pushed == []


def test_bot_source_is_read_without_depending_on_cwd():
    src = (Path(__file__).resolve().parents[1] / "bot.py").read_text(encoding="utf-8")
    assert "session_llm_setup(" in src
    assert "create_bridge_and_processor(" in src
    assert "lambda message: rtvi_processor.push_frame" not in src


def test_bridge_helper_captures_initialized_processor():
    pushed = []
    processor, bridge = ct.create_bridge_and_processor(lambda message: {"wrapped": message}, timeout_s=1.0)

    async def push_frame(frame, *args, **kwargs):
        pushed.append(frame)

    processor.push_frame = push_frame
    asyncio.run(bridge._send({"type": "llm-function-call"}))

    assert processor._bridge is bridge
    assert pushed == [{"wrapped": {"type": "llm-function-call"}}]


def test_deeply_nested_schema_is_dropped_without_crashing():
    props = {}
    cursor = props
    for _ in range(2000):
        cursor["nested"] = {}
        cursor = cursor["nested"]
    item = tool("deep", props=props)
    assert ct._parse_tool(item) is None


def test_cap_result_stays_valid_json_within_byte_limit():
    assert ct._cap_result({"n": 5}) == {"n": 5}
    for value in ("漢字" * 2000, {"payload": "é" * 2000}):
        capped = ct._cap_result(value)
        encoded = json.dumps(capped, ensure_ascii=False).encode("utf-8")
        assert len(encoded) <= ct.MAX_TOOL_RESULT_BYTES
        assert isinstance(capped, dict)
        assert "result" in capped
        assert json.loads(encoded) == capped


@run_async
async def test_asyncio_timeout_returns_structured_error():
    async def send(message):
        await asyncio.Future()

    bridge = ct.ClientToolBridge(send, timeout_s=0.01)
    results = []

    async def result_callback(value):
        results.append(value)

    params = SimpleNamespace(tool_call_id="t1", function_name="get_mode",
                             arguments={}, result_callback=result_callback)
    await bridge.handle(params)
    assert results == [{"ok": False, "error": "client tool timed out"}]
    assert bridge.pending == 0


def test_tool_round_trip_context_fits_deployed_4k_budget():
    from pipecat.processors.aggregators.llm_context import LLMContext
    from voice_policy import bound_context
    s = ct.session_llm_setup({"instructions": "You are Reachy. " * 20,
                              "tools": [tool("get_mode")]}, has_vision=False)
    ctx = LLMContext(messages=[
        {"role": "user", "content": "What mode are you in?"},
        {"role": "assistant", "tool_calls": [{"id": "c1", "type": "function",
            "function": {"name": "get_mode", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1",
         "content": json.dumps(ct._cap_result("x" * 5000))},
    ], tools=s.tools)
    bound_context(ctx, window=4096, reply=512, system_instruction=s.system_instruction,
                  allow_tools=s.allow_tools)


def test_voice_session_checks_budget_at_setup():
    from bot import setup_voice_session
    from voice_policy import VoiceTurnRejected

    settings = SimpleNamespace(llm_context_tokens=4096, llm_reply_tokens=512)
    fitting = setup_voice_session(settings, {"tools": [tool("fixture")]}, has_vision=False)
    assert fitting.client_tool_names == ["fixture"]
    assert not setup_voice_session(settings, None, has_vision=False).allow_tools
    with pytest.raises(VoiceTurnRejected, match="voice context budget"):
        setup_voice_session(settings, {"tools": [tool(f"t{i}", desc="x" * 600) for i in range(8)]},
                            has_vision=False)


def test_voice_session_rejects_non_utf8_instructions():
    from bot import setup_voice_session
    from voice_policy import VoiceTurnRejected

    with pytest.raises(VoiceTurnRejected, match="valid UTF-8"):
        setup_voice_session(None, {"instructions": "\ud800"}, has_vision=False)


def test_oversized_catalogue_does_not_reach_provider():
    from pipecat.processors.aggregators.llm_context import LLMContext
    from voice_policy import GuardedVoiceLLMService

    async def scenario():
        setup = ct.session_llm_setup({"tools": [tool(f"t{i}", desc="x" * 600) for i in range(8)]},
                                     has_vision=False)
        context = LLMContext(messages=[{"role": "user", "content": "hello"}], tools=setup.tools)
        service = GuardedVoiceLLMService(api_key="fixture", context_tokens=4096, allow_tools=True)
        service._client.chat.completions.create = AsyncMock()
        service.push_error = AsyncMock()
        await service._process_context(context)
        service._client.chat.completions.create.assert_not_awaited()
        service.push_error.assert_awaited_once()
        await service._client.close()

    asyncio.run(scenario())


def test_robot_sized_catalogue_is_kept_whole():
    # Reachy advertised 34 tools (~22 KB) on the first live session; keep
    # headroom for gated rover tools instead of silently dropping the tail.
    tools = [tool(f"t{i}", desc="d" * 600) for i in range(48)]
    cfg = ct.parse_client_config({"tools": tools})
    assert len(cfg.tools) == 48


@run_async
async def test_timeout_sends_rtvi_cancel_before_error():
    sent = []

    async def send(message):
        sent.append(message)
        if message["type"] == "llm-function-call-cancel":
            await asyncio.Future()

    bridge = ct.ClientToolBridge(send, timeout_s=0.01)
    results = []

    async def result_callback(value):
        results.append(value)

    params = SimpleNamespace(tool_call_id="t2", function_name="get_mode",
                             arguments={}, result_callback=result_callback)
    await bridge.handle(params)

    assert any(m.get("type") == "llm-function-call-cancel" for m in sent)
    assert results == [{"ok": False, "error": "client tool timed out"}]


@run_async
async def test_cancel_all_clears_pending_on_disconnect():
    sent = []

    async def send(message):
        sent.append(message)

    bridge = ct.ClientToolBridge(send, timeout_s=30)
    results = []

    async def result_callback(value):
        results.append(value)

    params = SimpleNamespace(tool_call_id="t3", function_name="get_mode",
                             arguments={}, result_callback=result_callback)
    task = asyncio.create_task(bridge.handle(params))
    await asyncio.sleep(0)
    assert bridge.pending == 1

    await bridge.cancel_all()
    await asyncio.wait_for(task, 2)

    assert bridge.pending == 0
    assert results == [{"ok": False, "error": "client disconnected"}]
    assert any(m.get("type") == "llm-function-call-cancel" for m in sent)


@run_async
async def test_shutdown_cancels_blocked_dispatch():
    started, stopped = asyncio.Event(), asyncio.Event()

    async def send(message):
        if message["type"] == "llm-function-call":
            started.set()
            try:
                await asyncio.Future()
            finally:
                stopped.set()

    bridge = ct.ClientToolBridge(send, timeout_s=30)
    callback = AsyncMock()
    call = asyncio.create_task(bridge.handle(SimpleNamespace(
        tool_call_id="blocked", function_name="fixture", arguments={}, result_callback=callback)))
    await asyncio.wait_for(started.wait(), 2)
    await bridge.cancel_all()
    await asyncio.wait_for(call, 2)
    assert stopped.is_set()
    assert bridge.pending == 0
    callback.assert_awaited_once_with({"ok": False, "error": "client disconnected"})


@run_async
async def test_shutdown_settles_calls_before_cancel_send_completes():
    call_sent, cancelling, allow_cancel = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def send(message):
        if message["type"] == "llm-function-call":
            call_sent.set()
        else:
            cancelling.set()
            await allow_cancel.wait()

    bridge = ct.ClientToolBridge(send, timeout_s=30)
    first, late = AsyncMock(), AsyncMock()
    call = asyncio.create_task(bridge.handle(SimpleNamespace(
        tool_call_id="first", function_name="fixture", arguments={}, result_callback=first)))
    await asyncio.wait_for(call_sent.wait(), 2)
    shutdown = asyncio.create_task(bridge.cancel_all())
    try:
        await asyncio.wait_for(cancelling.wait(), 2)
        await asyncio.wait_for(bridge.handle(SimpleNamespace(tool_call_id="late", result_callback=late)), 2)
        await asyncio.wait_for(call, 2)
        assert bridge.pending == 0
        for callback in (first, late):
            callback.assert_awaited_once_with({"ok": False, "error": "client disconnected"})
    finally:
        allow_cancel.set()
        await shutdown


@pytest.mark.parametrize("frame_type", [ct.CancelFrame, ct.EndFrame, ct.StopFrame])
@run_async
async def test_rtvi_processor_cancels_bridge_on_shutdown(frame_type):
    from pipecat.processors.frame_processor import FrameDirection

    async def send(message):
        pass

    bridge = ct.ClientToolBridge(send, timeout_s=30)
    processor = ct.ClientToolRTVIProcessor(bridge)
    processor._bridge = bridge
    fut = asyncio.get_running_loop().create_future()
    bridge._pending["t4"] = fut

    await processor.process_frame(frame_type(), FrameDirection.DOWNSTREAM)

    assert bridge.pending == 0
    assert fut.done()
