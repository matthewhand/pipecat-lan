"""Offline bounded voice LLM tests. No network / provider inference."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from openai import AsyncOpenAI, RateLimitError, NOT_GIVEN
from pipecat.frames.frames import LLMTextFrame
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


def make_service(**limits):
    return GuardedVoiceLLMService(
        api_key="fictional-not-real", base_url="http://127.0.0.1:8000/v1",
        context_tokens=8192, reply_tokens=512, **limits,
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
    assert "extra_body" not in params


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
    assert _cooldown_seconds(fake_429("bad-header"), 300) == 300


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


@pytest.mark.parametrize("cooldown", [60, 300])
def test_litellm_pre_call_429_recovers_across_sessions(monkeypatch, cooldown):
    calls = []
    now = 100.0

    async def respond(request):
        body = json.loads(request.content)
        assert body["num_retries"] == 0
        assert body["disable_fallbacks"] is True
        assert body["stream"] is True
        calls.append(body)
        if len(calls) == 1:
            # LiteLLM 1.99 hides the pre-call exception type and sends no Retry-After.
            return httpx.Response(429, json={"error": {
                "message": "No deployments available for selected model.",
                "type": "None", "param": "None", "code": "429",
            }})
        delta = {"id": "local-test", "object": "chat.completion.chunk",
                 "created": 0, "model": "fixture",
                 "choices": [{"index": 0, "delta": {"content": "Yellow."}, "finish_reason": "stop"}]}
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text=f"data: {json.dumps(delta)}\n\ndata: [DONE]\n\n")

    async def perform():
        nonlocal now
        monkeypatch.setattr(vp, "_TURN_LOCK", asyncio.Lock())
        monkeypatch.setattr(vp, "_waiting_turns", 0)
        monkeypatch.setattr(vp, "_blocked_until", 0.0)
        # Limit the fake clock to the voice guard. asyncio keeps its actual time.
        monkeypatch.setattr(vp, "time", SimpleNamespace(monotonic=lambda: now))
        first, reconnect = [make_service(litellm_fail_fast=True, cooldown_seconds=cooldown) for _ in range(2)]
        async with AsyncOpenAI(
            api_key="fictional-not-real", base_url="http://127.0.0.1:8000/v1",
            max_retries=0, http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        ) as client:
            for service in (first, reconnect):
                await service._client.close()
                service._client = client
                service.push_error = AsyncMock()
                service.push_frame = AsyncMock()
            ctx = context_for({"role": "user", "content": "What color is a ripe banana?"})
            await first._process_context(ctx)
            first.push_error.assert_awaited_once_with(
                error_msg="Voice LLM rate-limited; cooldown active", category=ErrorCategory.APPLICATION)
            assert vp._blocked_until == 100.0 + cooldown
            assert len(calls) == 1

            now = 100.0 + cooldown - 0.1
            await reconnect._process_context(ctx)
            reconnect.push_error.assert_awaited_once_with(
                error_msg="Voice LLM is cooling down after rate limiting", category=ErrorCategory.APPLICATION)
            assert len(calls) == 1

            now = 100.0 + cooldown
            await reconnect._process_context(ctx)
            assert len(calls) == 2
            assert reconnect.push_error.await_count == 1
            assert any(isinstance(call.args[0], LLMTextFrame) and call.args[0].text == "Yellow."
                       for call in reconnect.push_frame.await_args_list)

    asyncio.run(perform())


def test_queue_slot_stays_reserved_until_the_waiter_resumes(monkeypatch):
    async def perform():
        lock = asyncio.Lock()
        await lock.acquire()
        monkeypatch.setattr(vp, "_TURN_LOCK", lock)
        monkeypatch.setattr(vp, "_waiting_turns", 0)
        monkeypatch.setattr(vp, "_blocked_until", 0.0)
        queued, newcomer = make_service(), make_service()
        newcomer.push_error = AsyncMock()
        backend = AsyncMock()
        with patch.object(OpenAILLMService, "_process_context", backend):
            pending = asyncio.create_task(queued._process_context(
                context_for({"role": "user", "content": "queued"})))
            await asyncio.sleep(0)
            assert vp._waiting_turns == 1
            # Enter before the woken waiter gets the event loop back.
            lock.release()
            await newcomer._process_context(context_for({"role": "user", "content": "new"}))
            await asyncio.wait_for(pending, timeout=1)
        newcomer.push_error.assert_awaited_once()
        assert "already waiting" in newcomer.push_error.await_args.kwargs["error_msg"]
        backend.assert_awaited_once()
        assert not lock.locked() and vp._waiting_turns == 0
        await queued._client.close()
        await newcomer._client.close()

    asyncio.run(perform())


def test_busy_followup_waits_then_runs_once_without_overlap():
    async def perform():
        vp._blocked_until=0.0
        vp._TURN_LOCK=asyncio.Lock()
        started=asyncio.Event()
        release=asyncio.Event()
        calls=[]
        async def slow(self,context):
            calls.append(self)
            if len(calls)==1:
                started.set()
                await release.wait()
        first=make_service()
        second=make_service()
        second.push_error=AsyncMock()
        with patch.object(OpenAILLMService,"_process_context",slow):
            task=asyncio.create_task(first._process_context(context_for({"role":"user","content":"first"})))
            await asyncio.wait_for(started.wait(),timeout=1)
            pending=asyncio.create_task(second._process_context(context_for({"role":"user","content":"second"})))
            await asyncio.sleep(.01)
            assert calls==[first]
            assert not pending.done()
            release.set()
            await asyncio.wait_for(task,timeout=1)
            await asyncio.wait_for(pending,timeout=1)
            assert calls==[first,second]
            second.push_error.assert_not_awaited()
        assert not vp._TURN_LOCK.locked()
        assert vp._waiting_turns==0
    asyncio.run(perform())


def test_busy_wait_times_out_without_calling_model_or_unlocking_owner():
    async def perform():
        vp._TURN_LOCK=asyncio.Lock()
        await vp._TURN_LOCK.acquire()
        service=make_service(busy_wait_seconds=.01)
        service.push_error=AsyncMock()
        backend=AsyncMock()
        try:
            with patch.object(OpenAILLMService,'_process_context',backend):
                await service._process_context(context_for({'role':'user','content':'followup'}))
            backend.assert_not_awaited()
            assert 'stayed busy' in service.push_error.await_args.kwargs['error_msg']
            assert vp._TURN_LOCK.locked()
            assert vp._waiting_turns==0
        finally:vp._TURN_LOCK.release()
    asyncio.run(perform())


def test_only_one_waiting_followup_and_cancel_cleans_capacity():
    async def perform():
        vp._TURN_LOCK=asyncio.Lock()
        await vp._TURN_LOCK.acquire()
        second,third=make_service(),make_service()
        third.push_error=AsyncMock()
        pending=asyncio.create_task(second._process_context(context_for({'role':'user','content':'second'})))
        await asyncio.sleep(.01)
        assert vp._waiting_turns==1
        await third._process_context(context_for({'role':'user','content':'third'}))
        assert 'already waiting' in third.push_error.await_args.kwargs['error_msg']
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):await pending
        assert vp._waiting_turns==0
        assert vp._TURN_LOCK.locked()
        vp._TURN_LOCK.release()
    asyncio.run(perform())


def test_stuck_generation_has_deadline_and_releases_slot():
    async def perform():
        vp._TURN_LOCK=asyncio.Lock()
        service=make_service(turn_timeout_seconds=.01)
        service.push_error=AsyncMock()
        async def stuck(self,context):await asyncio.Event().wait()
        with patch.object(OpenAILLMService,'_process_context',stuck):
            await service._process_context(context_for({'role':'user','content':'first'}))
        assert not vp._TURN_LOCK.locked()
        assert 'timed out' in service.push_error.await_args.kwargs['error_msg']
    asyncio.run(perform())


def test_cancel_active_generation_releases_slot_without_replay():
    async def perform():
        vp._TURN_LOCK=asyncio.Lock()
        started=asyncio.Event()
        calls=[]
        async def partial(self,context):
            calls.append('partial response')
            started.set()
            await asyncio.Event().wait()
        with patch.object(OpenAILLMService,'_process_context',partial):
            task=asyncio.create_task(make_service()._process_context(context_for({'role':'user','content':'first'})))
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):await task
        assert calls==['partial response']
        assert not vp._TURN_LOCK.locked()
    asyncio.run(perform())


def test_waiting_followup_respects_rate_limit_from_previous_turn():
    async def perform():
        vp._TURN_LOCK=asyncio.Lock()
        vp._blocked_until=0.0
        started,release=asyncio.Event(),asyncio.Event()
        first,second=make_service(),make_service()
        first.push_error=second.push_error=AsyncMock()
        calls=[]
        async def limited(self,context):
            calls.append(self)
            started.set()
            await release.wait()
            raise fake_429('15')
        try:
            with patch.object(OpenAILLMService,'_process_context',limited):
                task=asyncio.create_task(first._process_context(context_for({'role':'user','content':'first'})))
                await started.wait()
                pending=asyncio.create_task(second._process_context(context_for({'role':'user','content':'followup'})))
                await asyncio.sleep(.01)
                release.set()
                await asyncio.gather(task,pending)
            assert calls==[first]
            assert not vp._TURN_LOCK.locked()
            assert vp._waiting_turns==0
            assert 'cooling down' in second.push_error.await_args.kwargs['error_msg']
        finally:vp._blocked_until=0.0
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
    ("LITELLM_FAIL_FAST","maybe"),
    ("LLM_BUSY_WAIT_SECONDS","0"),
    ("LLM_BUSY_WAIT_SECONDS","16"),
    ("LLM_TURN_TIMEOUT_SECONDS","2"),
    ("LLM_TURN_TIMEOUT_SECONDS","61"),
])
def test_invalid_env_guard_values(key,value):
    base={"LITELLM_API_KEY":"fictional","TTS_INSTRUCTIONS":"A narrator",key:value}
    with patch.dict("os.environ",base,clear=True):
        with pytest.raises(ValueError,match=key):
            Settings.from_env()


def test_configured_context_and_reply_limits():
    with patch.dict("os.environ",{"LITELLM_API_KEY":"fictional","TTS_INSTRUCTIONS":"A narrator"},clear=True):
        cfg=Settings.from_env()
    assert cfg.llm_model=="flash-lite"
    assert cfg.llm_context_tokens==8192
    assert cfg.llm_reply_tokens==512
    assert cfg.llm_429_cooldown_seconds==60
    assert cfg.llm_busy_wait_seconds == 15
    assert cfg.llm_turn_timeout_seconds == 60
    assert cfg.litellm_fail_fast is False


@pytest.mark.parametrize(("model", "url", "error"), [
    ("local-orchestration", "http://127.0.0.1:8000/v1", None),
    ("flash-lite", "http://127.0.0.1:8000/v1", "LITELLM_MODEL=local-orchestration"),
    ("local-orchestration", "http://192.168.50.20:8000/v1", "literal loopback"),
])
def test_litellm_fail_fast_requires_the_private_loopback_route(model, url, error):
    env = {"LITELLM_API_KEY": "fictional", "TTS_INSTRUCTIONS": "A narrator",
           "LITELLM_MODEL": model, "LITELLM_BASE_URL": url, "LITELLM_FAIL_FAST": "1"}
    with patch.dict("os.environ", env, clear=True):
        if error:
            with pytest.raises(ValueError, match=error):
                Settings.from_env()
        else:
            assert Settings.from_env().litellm_fail_fast is True
