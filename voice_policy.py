"""No-network, fail-closed voice LLM policy for Pipecat 1.14.0.

Only text conversation is supported in this stage. The context guard uses an
intentionally conservative UTF-8-byte upper bound, not an exact provider token
count. It reserves output tokens and message framing before invoking LiteLLM.
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any

from loguru import logger
from openai import APIError, APIStatusError, AsyncOpenAI
from pipecat.adapters.llm.services.open_ai_adapter import OpenAILLMAdapter
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.utils.types import NOT_GIVEN
from pipecat.utils.errors import ErrorCategory
from pipecat.services.openai.llm import OpenAILLMService

CONTEXT_WINDOW_TOKENS = 8192
REPLY_TOKENS = 512
TOKENIZER_SAFETY_TOKENS = 512
PER_MESSAGE_OVERHEAD_TOKENS = 64
MAX_HISTORY_MESSAGES = 96
MAX_RETRY_AFTER_SECONDS = 120
BUSY_WAIT_SECONDS = 15.0
TURN_TIMEOUT_SECONDS = 60.0

# Shared across instances on the same process/event loop. Keep one generation
# and at most one waiting follow-up; never replay a stream or retry a 429.
_TURN_LOCK = asyncio.Lock()
_waiting_turns = 0
_blocked_until = 0.0


class VoiceTurnRejected(RuntimeError):
    """Capacity, rate-limit, or unsupported-content rejection without inference."""


@dataclass(frozen=True)
class BudgetReport:
    bounded_tokens: int
    pruned_messages: int


def _message_bound(message: dict[str, Any], *, allow_tools: bool = False) -> int:
    if not isinstance(message, dict):
        raise VoiceTurnRejected("Only text messages are supported")
    role = message.get("role")
    allowed_roles = {"system", "developer", "user", "assistant"} | ({"tool"} if allow_tools else set())
    if role not in allowed_roles:
        raise VoiceTurnRejected("Unrecognised message role")
    allowed_keys = {"role", "content", "name"} | ({"tool_calls", "tool_call_id"} if allow_tools else set())
    if set(message) - allowed_keys:
        raise VoiceTurnRejected("Tool calls and multimodal fields are unavailable")
    content = message.get("content")
    if allow_tools and role == "assistant" and message.get("tool_calls") and content is None:
        pass
    elif not isinstance(content, str):
        raise VoiceTurnRejected("Only plain-text conversation content is supported")
    # Bound the entire serialised role/content/name envelope, including Unicode.
    return len(json.dumps(message, ensure_ascii=False).encode("utf-8")) + PER_MESSAGE_OVERHEAD_TOKENS


def bound_context(context: LLMContext, *, window: int = CONTEXT_WINDOW_TOKENS,
                  reply: int = REPLY_TOKENS, system_instruction: str = "",
                  allow_tools: bool = False, adapter: OpenAILLMAdapter | None = None) -> BudgetReport:
    if not (2048 <= window <= CONTEXT_WINDOW_TOKENS and 32 <= reply <= REPLY_TOKENS):
        raise VoiceTurnRejected("Invalid bounded context or reply limit")
    messages = list(context.get_messages())
    if not messages or len(messages) > MAX_HISTORY_MESSAGES * 50:
        raise VoiceTurnRejected("Invalid conversation history")
    # No tool schemas, assistant tool messages or attached files unless allow_tools is enabled.
    if not allow_tools and (context.tools is not NOT_GIVEN or context.tool_choice is not NOT_GIVEN):
        raise VoiceTurnRejected("Tool schemas are unsupported by bounded voice mode")

    # Reject unsupported content anywhere, even if later pruning might hide it.
    bound = [_message_bound(m, allow_tools=allow_tools) for m in messages]
    instruction_bytes = len(system_instruction.encode("utf-8"))
    fixed_cost = instruction_bytes + PER_MESSAGE_OVERHEAD_TOKENS + reply + TOKENIZER_SAFETY_TOKENS
    if allow_tools:
        tools = (adapter or OpenAILLMAdapter()).from_standard_tools(context.tools)
        tool_fields = {k: v for k, v in (("tools", tools), ("tool_choice", context.tool_choice))
                       if v is not NOT_GIVEN and v is not None}
        if tool_fields:
            try:
                fixed_cost += len(json.dumps(tool_fields).encode("utf-8"))
            except (TypeError, ValueError, RecursionError) as exc:
                raise VoiceTurnRejected("Unsupported voice tool definitions") from exc
    budget = window - fixed_cost
    if budget < 0:
        raise VoiceTurnRejected("System instructions and tools exceed the voice context budget")

    # Preserve all leading system/developer messages and latest user turn.
    system_end = 0
    while system_end < len(messages) and messages[system_end]["role"] in {"system", "developer"}:
        system_end += 1
    if any(m["role"] in {"system", "developer"} for m in messages[system_end:]):
        raise VoiceTurnRejected("Late system/developer instructions are unsupported")
    if not any(m["role"] == "user" for m in messages[system_end:]):
        raise VoiceTurnRejected("No user turn to send")

    newest = max(i for i, m in enumerate(messages) if m["role"] == "user")
    keep = list(range(system_end)) + list(range(newest, len(messages)))
    if sum(bound[i] for i in keep) > budget:
        raise VoiceTurnRejected("The newest user turn exceeds the configured voice budget")

    # Preserve the most recent history *turns*. Older user and assistant messages
    # are only retained together; avoid dangling oldest assistant messages.
    groups: list[list[int]] = []
    current: list[int] = []
    for i in range(system_end, newest):
        if messages[i]["role"] == "user":
            if current:
                groups.append(current)
            current = [i]
        elif current:
            current.append(i)
        else:
            # Skip orphan assistant messages from an incomplete early turn.
            continue
    if current:
        groups.append(current)

    for group in reversed(groups):
        if (len(keep) + len(group) <= MAX_HISTORY_MESSAGES and
                sum(bound[i] for i in keep) + sum(bound[i] for i in group) <= budget):
            keep.extend(group)
        else:
            break

    keep_set = set(keep)
    trimmed = [msg for i, msg in enumerate(messages) if i in keep_set]
    total = fixed_cost + sum(_message_bound(m, allow_tools=allow_tools) for m in trimmed)
    if total > window or len(trimmed) > MAX_HISTORY_MESSAGES:
        raise VoiceTurnRejected("Conversation context exceeded safe budget")

    if len(trimmed) != len(messages):
        # Shared LLMContext object is used by user and assistant aggregators.
        # In-place pruning keeps future turns bounded as well.
        context.set_messages(trimmed)
    return BudgetReport(total, len(messages) - len(trimmed))


def _cooldown_seconds(error: APIStatusError, default_seconds: int) -> float:
    value = getattr(getattr(error, "response", None), "headers", {}).get("retry-after", "")
    try:
        seconds = float(value)
        if not 0 < seconds < float("inf"):
            raise ValueError()
    except (TypeError, ValueError, OverflowError):
        # Only the upstream hint is capped. The local default is validated at startup.
        return float(default_seconds)
    return max(1.0, min(seconds, MAX_RETRY_AFTER_SECONDS))


class GuardedVoiceLLMService(OpenAILLMService):
    """Streaming LiteLLM client: one in-flight request, zero SDK retries."""

    def __init__(self, *, context_tokens: int = CONTEXT_WINDOW_TOKENS,
                 reply_tokens: int = REPLY_TOKENS, cooldown_seconds: int = 60,
                 busy_wait_seconds: float = BUSY_WAIT_SECONDS,
                 turn_timeout_seconds: float = TURN_TIMEOUT_SECONDS,
                 allow_tools: bool = False, direct_local: bool = False,
                 litellm_fail_fast: bool = False, **kwargs):
        if not (2048 <= context_tokens <= CONTEXT_WINDOW_TOKENS and
                32 <= reply_tokens <= REPLY_TOKENS and
                30 <= cooldown_seconds <= 300):
            raise ValueError("Invalid voice LLM safety limits")
        if not (0 < busy_wait_seconds <= BUSY_WAIT_SECONDS and
                0 < turn_timeout_seconds <= TURN_TIMEOUT_SECONDS):
            raise ValueError("Invalid voice LLM timing limits")
        self._context_tokens = context_tokens
        self._reply_tokens = reply_tokens
        self._cooldown_seconds = cooldown_seconds
        self._busy_wait_seconds = busy_wait_seconds
        self._turn_timeout_seconds = turn_timeout_seconds
        self._allow_tools = allow_tools
        self._direct_local = direct_local
        self._litellm_fail_fast = litellm_fail_fast
        super().__init__(retry_on_timeout=False, **kwargs)
        # OpenAI Python SDK normally retries failed requests twice by default.
        # Pipecat must not amplify provider/LiteLLM 429s.
        self._client = self._client.with_options(max_retries=0, timeout=45.0)

    def create_client(self, api_key=None, base_url=None, organization=None,
                      project=None, default_headers=None, **kwargs):
        if not self._direct_local:
            return super().create_client(api_key=api_key, base_url=base_url,
                                         organization=organization, project=project,
                                         default_headers=default_headers, **kwargs)
        from config import loopback_api_url
        from local_clients import local_http_client
        loopback_api_url(base_url, "LITELLM_BASE_URL")
        return AsyncOpenAI(api_key=api_key, base_url=base_url, max_retries=0,
                           timeout=45.0, http_client=local_http_client(),
                           organization="", project="", default_headers=default_headers)

    def build_chat_completion_params(self, params_from_context):
        params = super().build_chat_completion_params(params_from_context)
        if self._litellm_fail_fast:
            # Pre-call capacity errors can reach the router's global retry policy.
            params["extra_body"] = {
                **(params.get("extra_body") or {}),
                "num_retries": 0,
                "disable_fallbacks": True,
            }
        return params

    async def cleanup(self):
        try:
            await super().cleanup()
        finally:
            if self._direct_local:
                await self._client.close()

    async def _reject(self, description: str):
        # A 429 or a busy turn is transient, not grounds to permanently mark
        # the whole Pipecat pipeline unusable. Never expose provider errors,
        # auth material or full prompts to the browser.
        await self.push_error(error_msg=description, category=ErrorCategory.APPLICATION)

    async def _process_context(self, context: LLMContext):
        global _blocked_until, _waiting_turns
        queued_at = time.monotonic()
        if time.monotonic() < _blocked_until:
            return await self._reject("Voice LLM is cooling down after rate limiting")
        # A released lock can look free before its queued waiter resumes.
        if _waiting_turns:
            return await self._reject("A voice follow-up is already waiting; please try again shortly")
        if _TURN_LOCK.locked():
            _waiting_turns += 1
            try:
                await asyncio.wait_for(_TURN_LOCK.acquire(), timeout=self._busy_wait_seconds)
            except TimeoutError:
                logger.info("voice_llm_queue processor={} outcome=timeout seconds={:.3f}",
                            self.name, time.monotonic() - queued_at)
                return await self._reject(f"Voice pipeline stayed busy for {self._busy_wait_seconds:g} seconds; please try again")
            finally:
                _waiting_turns -= 1
        else:
            await _TURN_LOCK.acquire()
        try:
            if time.monotonic() < _blocked_until:
                return await self._reject("Voice LLM is cooling down after rate limiting")
            try:
                bound_context(
                    context, window=self._context_tokens, reply=self._reply_tokens,
                    system_instruction=self._settings.system_instruction or "",
                    allow_tools=self._allow_tools, adapter=self.get_llm_adapter(),
                )
            except VoiceTurnRejected:
                return await self._reject("Voice conversation exceeded bounded context or contains unsupported content")
            try:
                # Pipecat 1.14.0 consumes incremental OpenAI streaming chunks.
                logger.info("voice_llm_queue processor={} outcome=admitted seconds={:.3f}",
                            self.name, time.monotonic() - queued_at)
                async with asyncio.timeout(self._turn_timeout_seconds):
                    await super()._process_context(context)
            except TimeoutError:
                return await self._reject("Voice response timed out; the pipeline is ready for another turn")
            except APIStatusError as exc:
                if exc.status_code == 429:
                    _blocked_until = max(
                        _blocked_until, time.monotonic() +
                        _cooldown_seconds(exc, self._cooldown_seconds)
                    )
                    return await self._reject("Voice LLM rate-limited; cooldown active")
                if self._direct_local:
                    return await self._reject("Local voice model is unavailable")
                raise
            except APIError:
                if self._direct_local:
                    return await self._reject("Local voice model is unavailable")
                raise
        finally:
            _TURN_LOCK.release()
