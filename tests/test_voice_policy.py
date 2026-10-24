"""Offline bounded voice LLM tests. No network / provider inference."""
import asyncio
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from openai import RateLimitError, NOT_GIVEN
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.utils.errors import ErrorCategory
import voice_policy as vp
from config import Settings
from voice_policy import (
    GuardedVoiceLLMService, VoiceTurnRejected, bound_context,
    _cooldown_seconds,
)


def context_for(*messages):
    return LLMContext(messages=list(messages))


def make_service():
    return GuardedVoiceLLMService(
        api_key="fictional-not-real", base_url="http://127.0.0.1:8000/v1",
        context_tokens=8192, reply_tokens=512,
        settings=GuardedVoiceLLMService.Settings(
            model="tiny", system_instruction="Be concise.",
            max_completion_tokens=512,
        ),
    )


def fake_429(retry_after="60"):
    response=httpx.Response(429,request=httpx.Request("POST","http://127.0.0.1:8000/v1/chat/completions"),
                            headers={"retry-after":retry_after})
    return RateLimitError("fictional provider rate-limit", response=response, body={})


def test_small_context_counts_output_and_stream_params():
    ctx=context_for({"role":"user","content":"Hello!"})
    report=bound_context(ctx,system_instruction="Brief.")
    assert report.bounded_tokens <= 8192
    assert report.bounded_tokens >= 512
    assert report.pruned_messages==0
    service=make_service()
    params=service.build_chat_completion_params({"messages":ctx.messages})
    assert params["model"]=="tiny"
    assert params["stream"] is True
    assert params["max_completion_tokens"]==512
    assert params["max_tokens"] is NOT_GIVEN
    assert service._client.max_retries==0
    assert service._client.timeout==45.0
    assert service._retry_on_timeout is False


def test_prune_old_complete_turns_and_preserve_latest():
    msgs = [{"role":"system","content":"You are a voice assistant"}]
    for i in range(40):
        msgs.append({"role":"user","content":("old utterance " + str(i) + " ") * 30})
        msgs.append({"role":"assistant","content":("old response " + str(i) + " ") * 30})
    msgs.append({"role":"user","content":"Newest user request must survive!"})
    ctx=context_for(*msgs)
    out=bound_context(ctx,system_instruction="Be concise")
    result=ctx.get_messages()
    assert out.pruned_messages>0
    assert out.bounded_tokens<=8192
    assert result[0]["role"]=="system"
    assert result[-1]["content"]=="Newest user request must survive!"
    assert result[1]["role"]=="user"  # no orphan assistant
    assert all(isinstance(x["content"],str) for x in result)


def test_reject_oversized_latest_user_without_silent_truncation():
    ctx=context_for({"role":"user","content":"x"*8000})
    with pytest.raises(VoiceTurnRejected,match="newest"):
        bound_context(ctx)
    assert len(ctx.get_messages()[0]["content"])==8000


@pytest.mark.parametrize("message", [
    {"role":"user","content":[{"type":"image_url","image_url":{"url":"data:..."}}]},
    {"role":"tool","content":"no tools"},
    {"role":"user","content":"Hi","tool_calls":[{"id":"x"}]},
    {"role":"user","content": {"type":"text","text":"Hi"}},
    {"role":"assistant","content":"unmatched"},
])
def test_unsupported_context_rejected(message):
    ctx=context_for(message)
    with pytest.raises(VoiceTurnRejected):
        bound_context(ctx)


def test_unsupported_late_system_rejected():
    ctx=context_for({"role":"user","content":"hello"},{"role":"system","content":"override"})
    with pytest.raises(VoiceTurnRejected,match="Late"):
        bound_context(ctx)


def test_bad_limits_rejected():
    c=context_for({"role":"user","content":"hi"})
    for window,reply in [(200,512),(9000,512),(8192,1024),(8192,0)]:
        with pytest.raises(VoiceTurnRejected):
            bound_context(c,window=window,reply=reply)


def test_cooldown_header_bounded_and_no_sleep():
    assert _cooldown_seconds(fake_429("3600"),60)==120
    assert _cooldown_seconds(fake_429("3"),60)==3
    assert _cooldown_seconds(fake_429("bad-header"),60)==60


def test_rate_limit_one_call_then_circuit_breaker():
    async def perform():
        vp._blocked_until=0.0
        service=make_service()
        service.push_error=AsyncMock()
        upstream=AsyncMock(side_effect=fake_429("15"))
        with patch.object(OpenAILLMService, "_process_context", upstream):
            ctx=context_for({"role":"user","content":"first"})
            await service._process_context(ctx)
            assert vp._blocked_until > 0
            assert upstream.await_count==1
            await service._process_context(ctx)
            assert upstream.await_count==1  # no subsequent API call during cooldown
        assert service.push_error.await_count==2
        assert all(x.kwargs["category"] == ErrorCategory.APPLICATION for x in service.push_error.await_args_list)
        vp._blocked_until=0.0
    asyncio.run(perform())


def test_no_second_concurrent_llm_turn():
    async def perform():
        vp._blocked_until=0.0
        started=asyncio.Event()
        release=asyncio.Event()
        async def slow(self,context):
            started.set()
            await release.wait()
        first=make_service()
        second=make_service()
        second.push_error=AsyncMock()
        with patch.object(OpenAILLMService,"_process_context",slow):
            task=asyncio.create_task(first._process_context(context_for({"role":"user","content":"first"})))
            await asyncio.wait_for(started.wait(),timeout=1)
            await second._process_context(context_for({"role":"user","content":"second"}))
            assert second.push_error.await_count==1
            assert "already running" in second.push_error.await_args.kwargs["error_msg"]
            release.set()
            await asyncio.wait_for(task,timeout=1)
        assert not vp._TURN_LOCK.locked()
    asyncio.run(perform())


def test_rejects_unsupported_content_without_firing_model():
    async def perform():
        service=make_service()
        service.push_error=AsyncMock()
        backend=AsyncMock()
        with patch.object(OpenAILLMService, "_process_context", backend):
            await service._process_context(context_for({"role":"user","content":"x"*9000}))
        backend.assert_not_awaited()
        service.push_error.assert_awaited_once()
    asyncio.run(perform())


@pytest.mark.parametrize("key,value",[
    ("LLM_CONTEXT_TOKENS","9000"),
    ("LLM_CONTEXT_TOKENS","100"),
    ("LLM_MAX_REPLY_TOKENS","513"),
    ("LLM_429_COOLDOWN_SECONDS","5"),
    ("LLM_429_COOLDOWN_SECONDS","-1"),
])
def test_invalid_env_guard_values(key,value):
    base={"LITELLM_API_KEY":"fictional","TTS_INSTRUCTIONS":"A narrator",key:value}
    with patch.dict("os.environ",base,clear=True):
        with pytest.raises(ValueError,match=key):
            Settings.from_env()


def test_configured_context_and_reply_limits():
    with patch.dict("os.environ",{"LITELLM_API_KEY":"fictional","TTS_INSTRUCTIONS":"A narrator"},clear=True):
        cfg=Settings.from_env()
    assert cfg.llm_model=="tiny"
    assert cfg.llm_context_tokens==8192
    assert cfg.llm_reply_tokens==512
    assert cfg.llm_429_cooldown_seconds==60
