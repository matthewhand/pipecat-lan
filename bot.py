"""LAN voice agent with an explicit, gated direct-local Ming profile."""
import asyncio
import os
from dataclasses import replace
from config import Settings, flag
from owner_access import configure_live_logging, prepare_live_environment
prepare_live_environment()
from dotenv import load_dotenv
load_dotenv(override=False)

# Keep transcripts and prompts out of persistent runner logs by default.
import sys
from loguru import logger
if flag("PIPECAT_MING_LIVE", False):
    configure_live_logging()
else:
    logger.remove()
    logger.add(sys.stderr, level=os.getenv("PIPECAT_LOG_LEVEL", "INFO"))

from local_clients import LocalOpenAISTTService
from lan_transport import create_transport
from hub_tts import HubWavTTSService
from client_tools import (
    DEFAULT_SYSTEM_INSTRUCTION, client_tool_timeout_s, create_bridge_and_processor,
    session_llm_setup,
)
from vision_tool import VisionTool, make_litellm_vision_call
from voice_policy import GuardedVoiceLLMService, VoiceTurnRejected, bound_context
from voice_telemetry import VoiceTimingLogger
from recording_job import SessionRecording, recordings_origin

from pipecat.frames.frames import OutputTransportMessageUrgentFrame

from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker, ProcessorUnusablePolicy
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair, LLMUserAggregatorParams,
)
from pipecat.runner.types import RunnerArguments, SmallWebRTCRunnerArguments, WebSocketRunnerArguments
from pipecat.services.openai.stt import OpenAISTTService
from pipecat.workers.runner import WorkerRunner

def setup_voice_session(cfg: Settings, body, *, has_vision: bool):
    live = flag("PIPECAT_MING_LIVE", False)
    if live and (has_vision or (isinstance(body, dict) and body.get("tools"))):
        raise VoiceTurnRejected("Ming live voice does not enable vision or client tools")
    try:
        session = session_llm_setup(body, has_vision=has_vision)
    except UnicodeEncodeError as exc:
        raise VoiceTurnRejected("Client instructions must be valid UTF-8") from exc
    if live:
        if session.tools or session.allow_tools or session.client_tool_names:
            raise VoiceTurnRejected("Ming live voice does not enable tools")
        if session.system_instruction == DEFAULT_SYSTEM_INSTRUCTION:
            session = replace(session, system_instruction=(
                "You are a concise local voice assistant. Reply briefly in natural "
                "spoken language, without verbose formatting. No external tools are available."
            ))
    context = LLMContext(messages=[{"role": "user", "content": "a"}])
    if session.tools:
        context.set_tools(session.tools)
    bound_context(context, window=cfg.llm_context_tokens, reply=cfg.llm_reply_tokens,
                  system_instruction=session.system_instruction, allow_tools=session.allow_tools)
    return session


async def bot(runner_args: RunnerArguments):
    # The runner may add diagnostic sinks after module import; reapply the
    # privacy-safe default before each voice session starts.
    if flag("PIPECAT_MING_LIVE", False):
        configure_live_logging()
    else:
        logger.remove()
        logger.add(sys.stderr, level=os.getenv("PIPECAT_LOG_LEVEL", "INFO"))
    cfg = Settings.from_env()
    logger.info("voice_session vad=silero stt_alias={} llm_group={} tts_model={}",
                cfg.stt_model, cfg.llm_model, cfg.tts_model)
    transport, control, enable_rtvi = create_transport(runner_args)
    has_vision = bool(control and getattr(control, "image_store", None) is not None)
    # Issue #19: a WebRTC client may bring its own persona and tools in the
    # session body; without them this is the legacy generic, tool-less prompt.
    try:
        if cfg.llm_direct_local and has_vision:
            raise VoiceTurnRejected("Direct-local voice does not enable vision tools")
        session = setup_voice_session(cfg, getattr(runner_args, "body", None), has_vision=has_vision)
    except VoiceTurnRejected as exc:
        logger.warning("voice_session configuration rejected: {}", exc)
        if isinstance(runner_args, SmallWebRTCRunnerArguments):
            await runner_args.webrtc_connection.disconnect()
        elif isinstance(runner_args, WebSocketRunnerArguments):
            await runner_args.websocket.close(code=1008, reason="Invalid voice session configuration")
        return
    system_instruction = session.system_instruction
    stt_class = LocalOpenAISTTService if cfg.llm_direct_local else OpenAISTTService
    stt = stt_class(
        api_key="local-stt-only", base_url=cfg.stt_url,
        settings=OpenAISTTService.Settings(model=cfg.stt_model),
    )
    llm = GuardedVoiceLLMService(
        api_key=cfg.llm_key, base_url=cfg.llm_url,
        context_tokens=cfg.llm_context_tokens,
        reply_tokens=cfg.llm_reply_tokens,
        cooldown_seconds=cfg.llm_429_cooldown_seconds,
        busy_wait_seconds=cfg.llm_busy_wait_seconds,
        turn_timeout_seconds=cfg.llm_turn_timeout_seconds,
        allow_tools=session.allow_tools,
        direct_local=cfg.llm_direct_local,
        litellm_fail_fast=cfg.litellm_fail_fast,
        settings=GuardedVoiceLLMService.Settings(
            model=cfg.llm_model,
            system_instruction=system_instruction,
            max_completion_tokens=cfg.llm_reply_tokens,
        ),
    )
    tools = session.tools
    if has_vision:
        vision_model = os.getenv("VISION_MODEL", "vision").strip() or "vision"
        vision_tool = VisionTool(
            control.image_store,
            vision_call=make_litellm_vision_call(base_url=cfg.llm_url, api_key=cfg.llm_key, model=vision_model),
            request_image=lambda: control.send({"type": "request_image"}),
        )
        llm.register_function("look", vision_tool.handle_look)
    rtvi_processor = None
    if session.client_tool_names and enable_rtvi is not False:
        # Forward each client tool call over RTVI and await the client's result.
        rtvi_processor, bridge = create_bridge_and_processor(
            lambda message: OutputTransportMessageUrgentFrame(message=message),
            timeout_s=client_tool_timeout_s(),
        )
        for name in session.client_tool_names:
            llm.register_function(name, bridge.handle, timeout_secs=client_tool_timeout_s() + 5)
        logger.info("voice_session client_tools={}", len(session.client_tool_names))
    tts = HubWavTTSService(
        base_url=cfg.hub_url, model=cfg.tts_model,
        voice=cfg.tts_voice, instructions=cfg.tts_instructions,
        ming_phrase_streaming=cfg.ming_phrase_streaming,
    )
    user, assistant = LLMContextAggregatorPair(
        LLMContext(tools=tools) if tools else LLMContext(),
        user_params=LLMUserAggregatorParams(vad_analyzer=SileroVADAnalyzer()),
    )
    body = getattr(runner_args, "body", None)
    recording_url = recordings_origin() if (
        isinstance(runner_args, SmallWebRTCRunnerArguments) and isinstance(body, dict)
        and body.get("record_transcript") is True
    ) else None
    recording = SessionRecording(recording_url) if recording_url else None
    pipeline = Pipeline([
        transport.input(), *([recording] if recording else []),
        stt, *([control] if control else []), user, llm, tts, VoiceTimingLogger(),
        transport.output(), assistant
    ])
    worker = PipelineWorker(
        pipeline,
        name="lan-voice-prototype",
        params=PipelineParams(audio_out_sample_rate=24000, enable_metrics=True, enable_usage_metrics=False),
        processor_unusable_policy=ProcessorUnusablePolicy.END,
        enable_rtvi=enable_rtvi,
        rtvi_processor=rtvi_processor,
        enable_tracing=False,
    )
    runner = WorkerRunner(handle_sigint=runner_args.handle_sigint)
    await runner.add_workers(worker)

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(transport, client):
        try:
            if recording:
                recording.finish()
        finally:
            await runner.cancel()

    try:
        await runner.run()
    finally:
        if recording:
            recording.finish()
            try:
                await asyncio.shield(recording.drain())
            except asyncio.CancelledError:
                logger.warning("session teardown interrupted while draining recording handoffs")
                raise

if __name__ == "__main__":
    from pathlib import Path
    from fastapi.staticfiles import StaticFiles
    if flag("PIPECAT_RAW_WS_AUTH", False):
        # Prevent the runner's override=True dotenv load from disabling an enabled gate.
        os.environ["PYTHON_DOTENV_DISABLED"] = "1"
        os.environ["OTEL_SDK_DISABLED"] = "true"
    from pipecat.runner import run as runner
    from owner_access import install_owner_gate
    from raw_ws_auth import install_raw_ws_auth
    app = runner.app
    from readiness import install_readiness
    from voice_pipelines import install_voice_pipelines

    install_readiness(app)
    install_voice_pipelines(app)

    @app.get("/local/recordings-config")
    async def recordings_config():
        return {"enabled": recordings_origin() is not None}

    app.mount("/local", StaticFiles(directory=Path(__file__).parent / "clients" / "local", html=True), name="local-voice")
    install_owner_gate(runner)
    install_raw_ws_auth(runner)
    runner.main()
