"""Client-supplied persona and tools for WebRTC voice sessions (issue #19).

A WebRTC client (e.g. a robot) may send ``instructions`` and ``tools`` (OpenAI
function format) in its ``/start`` / offer ``request_data``. Each tool is
registered with one generic handler that forwards the call to the client as an
RTVI ``llm-function-call`` message and waits for the matching
``llm-function-call-result``. With no such fields the session is unchanged.

Every input is capped: tool count, per-tool and total schema bytes, name
syntax, instruction bytes, tool-result bytes and the round-trip timeout.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from loguru import logger
from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.frames.frames import CancelFrame, EndFrame, StopFrame
from pipecat.processors.frameworks.rtvi import RTVIProcessor

from vision_tool import LOOK_SCHEMA

DEFAULT_SYSTEM_INSTRUCTION = (
    "You are a concise voice assistant. Reply briefly in natural spoken "
    "language, without verbose formatting. You may use cloud models "
    "only through the locally hosted LiteLLM routing gateway."
)
VOICE_STYLE_RULE = (
    "Reply briefly in natural spoken language, without verbose formatting."
)
LOOK_HINT = " When the user asks what you can see or about their surroundings, call the look tool."

MAX_CLIENT_TOOLS = 64
MAX_TOOL_SCHEMA_BYTES = 4096
MAX_TOTAL_TOOL_BYTES = 48 * 1024
MAX_INSTRUCTION_BYTES = 2000
MAX_TOOL_RESULT_BYTES = 1200
DEFAULT_CLIENT_TOOL_TIMEOUT_S = 10.0
MAX_CLIENT_TOOL_TIMEOUT_S = 30.0
RESERVED_TOOL_NAMES = frozenset({"look"})
_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
RTVI_LABEL = "rtvi-ai"


@dataclass(frozen=True)
class ClientConfig:
    instructions: str | None = None
    tools: list[FunctionSchema] = field(default_factory=list)


@dataclass(frozen=True)
class SessionLLM:
    system_instruction: str
    tools: ToolsSchema | None
    allow_tools: bool
    client_tool_names: list[str]


def _schema_dict(schema: FunctionSchema) -> dict[str, Any]:
    return schema.to_default_dict()


def _cap_utf8(text: str, limit: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[:limit].decode("utf-8", "ignore").rstrip()


def _parse_tool(item: Any) -> FunctionSchema | None:
    if not isinstance(item, dict):
        return None
    fn = item.get("function") if item.get("type") == "function" else item
    if not isinstance(fn, dict):
        return None
    name = fn.get("name")
    if not isinstance(name, str) or not _NAME_RE.match(name) or name in RESERVED_TOOL_NAMES:
        return None
    desc = fn.get("description") or ""
    params = fn.get("parameters", {"type": "object", "properties": {}})
    if not isinstance(desc, str) or not isinstance(params, dict):
        return None
    props = params.get("properties") or {}
    required = params.get("required") or []
    if not isinstance(props, dict) or not isinstance(required, list) or \
            not all(isinstance(r, str) for r in required):
        return None
    schema = FunctionSchema(name=name, description=desc, properties=props, required=required)
    try:
        size = len(json.dumps(_schema_dict(schema), ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError, RecursionError):
        return None
    if size > MAX_TOOL_SCHEMA_BYTES:
        return None
    return schema


def parse_client_config(body: Any) -> ClientConfig:
    """Validated, capped persona/tools from a session body; empty when absent."""
    if not isinstance(body, dict):
        return ClientConfig()
    instructions = body.get("instructions")
    if isinstance(instructions, str) and instructions.strip():
        instructions = _cap_utf8(instructions.strip(), MAX_INSTRUCTION_BYTES)
    else:
        instructions = None
    raw_tools = body.get("tools")
    tools: list[FunctionSchema] = []
    dropped = 0
    if isinstance(raw_tools, list):
        seen: set[str] = set()
        total = 0
        for item in raw_tools:
            schema = _parse_tool(item)
            if schema is None or schema.name in seen:
                dropped += 1
                continue
            try:
                size = len(json.dumps(_schema_dict(schema), ensure_ascii=False).encode("utf-8"))
            except (TypeError, ValueError, RecursionError):
                dropped += 1
                continue
            if len(tools) >= MAX_CLIENT_TOOLS or total + size > MAX_TOTAL_TOOL_BYTES:
                dropped += 1
                continue
            seen.add(schema.name)
            total += size
            tools.append(schema)
    if dropped:
        logger.warning("client_tools dropped={} kept={}", dropped, len(tools))
    return ClientConfig(instructions, tools)


def session_llm_setup(body: Any, *, has_vision: bool) -> SessionLLM:
    """System prompt and tool schema for one session.

    No client config reproduces the legacy behaviour exactly.
    """
    cfg = parse_client_config(body)
    if cfg.instructions:
        system_instruction = f"{cfg.instructions}\n\n{VOICE_STYLE_RULE}"
    else:
        system_instruction = DEFAULT_SYSTEM_INSTRUCTION
    standard = []
    if has_vision:
        system_instruction += LOOK_HINT
        standard.append(LOOK_SCHEMA)
    standard.extend(cfg.tools)
    tools = ToolsSchema(standard_tools=standard) if standard else None
    return SessionLLM(system_instruction, tools, bool(standard), [t.name for t in cfg.tools])


def client_tool_timeout_s() -> float:
    raw = (os.getenv("PIPECAT_CLIENT_TOOL_TIMEOUT_S") or "").strip()
    try:
        value = float(raw) if raw else DEFAULT_CLIENT_TOOL_TIMEOUT_S
    except ValueError:
        return DEFAULT_CLIENT_TOOL_TIMEOUT_S
    if not 0 < value < float("inf"):
        return DEFAULT_CLIENT_TOOL_TIMEOUT_S
    return min(value, MAX_CLIENT_TOOL_TIMEOUT_S)


def _cap_result(result: Any) -> Any:
    try:
        encoded = json.dumps(result, ensure_ascii=False)
        size = len(encoded.encode("utf-8"))
    except (TypeError, ValueError, RecursionError):
        return {"ok": False, "error": "unserializable client tool result"}
    if size <= MAX_TOOL_RESULT_BYTES:
        return result
    if isinstance(result, str):
        truncated = _cap_utf8(result, MAX_TOOL_RESULT_BYTES - 128)
    else:
        truncated = _cap_utf8(encoded, MAX_TOOL_RESULT_BYTES - 128)
    capped = {"truncated": True, "result": truncated}
    while len(json.dumps(capped, ensure_ascii=False).encode("utf-8")) > MAX_TOOL_RESULT_BYTES:
        if not truncated:
            return {"truncated": True, "result": ""}
        truncated = truncated[:-64]
        capped = {"truncated": True, "result": truncated}
    return capped


class ClientToolBridge:
    """Forward function calls to the client and await their results."""

    def __init__(self, send: Callable[[dict], Awaitable[None]], *, timeout_s: float):
        self._send = send
        self._timeout_s = timeout_s
        self._pending: dict[str, asyncio.Future] = {}
        self._dispatches: dict[str, asyncio.Task] = {}
        self._closed_reason: str | None = None

    @property
    def pending(self) -> int:
        return len(self._pending)

    def resolve(self, tool_call_id: str, result: Any) -> bool:
        fut = self._pending.get(tool_call_id)
        if fut is None or fut.done():
            return False
        fut.set_result(result)
        return True

    async def _notify_cancel(self, call_id: str) -> None:
        try:
            async with asyncio.timeout(min(1.0, self._timeout_s)):
                await self._send({"label": RTVI_LABEL, "type": "llm-function-call-cancel",
                                  "data": {"tool_call_id": call_id}})
        except Exception:
            logger.warning("client_tool cancel send failed")

    async def cancel_all(self, *, reason: str = "client disconnected") -> None:
        """Settle all pending calls before attempting best-effort notifications."""
        self._closed_reason = reason
        pending, self._pending = self._pending, {}
        for dispatch in self._dispatches.values():
            dispatch.cancel()
        cancelled = []
        for call_id, fut in pending.items():
            if not fut.done():
                fut.set_result({"ok": False, "error": reason})
                cancelled.append(call_id)
        await asyncio.gather(*(self._notify_cancel(call_id) for call_id in cancelled))

    async def handle(self, params) -> None:
        call_id = params.tool_call_id
        if self._closed_reason is not None or call_id in self._pending:
            await params.result_callback({"ok": False, "error": self._closed_reason or "duplicate client tool call"})
            return
        fut = asyncio.get_running_loop().create_future()
        self._pending[call_id] = fut
        try:
            try:
                async with asyncio.timeout(self._timeout_s):
                    dispatch = asyncio.ensure_future(self._send({
                        "label": RTVI_LABEL, "type": "llm-function-call", "data": {
                            "function_name": params.function_name,
                            "tool_call_id": call_id,
                            "args": dict(params.arguments or {}),
                        },
                    }))
                    self._dispatches[call_id] = dispatch
                    try:
                        await dispatch
                    except asyncio.CancelledError:
                        if self._closed_reason is None or asyncio.current_task().cancelling():
                            raise
                    finally:
                        self._dispatches.pop(call_id)
                    # The bridge owns this future. A cancelled handler must race
                    # teardown on the same state during dispatch and result wait.
                    result = await asyncio.shield(fut)
            except asyncio.CancelledError:
                # Settle first and retain the ID until notification finishes.
                # A client result or teardown may already have settled the call.
                if fut.cancel():
                    await self._notify_cancel(call_id)
                raise
            except TimeoutError:
                logger.warning("client_tool timeout name={} seconds={}",
                               params.function_name, self._timeout_s)
                result = {"ok": False, "error": self._closed_reason or "client tool timed out"}
                if fut.cancel():
                    await self._notify_cancel(call_id)
            except Exception:
                logger.warning("client_tool send failed name={}", params.function_name)
                result = {"ok": False, "error": self._closed_reason or "client tool unavailable"}
            await params.result_callback(_cap_result(result))
        finally:
            if self._pending.get(call_id) is fut:
                self._pending.pop(call_id)


class ClientToolRTVIProcessor(RTVIProcessor):
    """RTVI processor that hands client tool results to the bridge.

    The stock processor pushes a bare ``FunctionCallResultFrame``; the bridge's
    handler already owns the call and reports through ``result_callback``.
    """

    def __init__(self, bridge: ClientToolBridge, **kwargs):
        super().__init__(**kwargs)
        self._bridge = bridge

    async def process_frame(self, frame, direction):
        if isinstance(frame, (CancelFrame, EndFrame, StopFrame)):
            await self._bridge.cancel_all()
        await super().process_frame(frame, direction)

    async def _handle_function_call_result(self, data):
        if not self._bridge.resolve(data.tool_call_id, data.result):
            logger.warning("client_tool stray result dropped")


def create_bridge_and_processor(frame_factory: Callable[[dict], Any], *, timeout_s: float):
    """Build a processor and bridge that captures the initialized processor."""
    processor = ClientToolRTVIProcessor(None)
    bridge = ClientToolBridge(
        lambda message, _p=processor: _p.push_frame(frame_factory(message)),
        timeout_s=timeout_s,
    )
    processor._bridge = bridge
    return processor, bridge
