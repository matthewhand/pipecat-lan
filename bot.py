"""LAN Pipecat voice agent; the local LiteLLM gateway owns provider routing."""
from dotenv import load_dotenv
load_dotenv(override=False)

# Keep transcripts and prompts out of persistent runner logs by default.
import os
import sys
from loguru import logger
logger.remove()
logger.add(sys.stderr, level=os.getenv("PIPECAT_LOG_LEVEL", "INFO"))

from config import Settings
from hub_tts import HubWavTTSService
from voice_policy import GuardedVoiceLLMService
from voice_telemetry import VoiceTimingLogger

from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker, ProcessorUnusablePolicy
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair, LLMUserAggregatorParams,
)
from pipecat.runner.types import RunnerArguments
from pipecat.services.openai.stt import OpenAISTTService
from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
from pipecat.workers.runner import WorkerRunner

async def bot(runner_args: RunnerArguments):
    # The runner may add diagnostic sinks after module import; reapply the
    # privacy-safe default before each voice session starts.
    logger.remove()
    logger.add(sys.stderr, level=os.getenv("PIPECAT_LOG_LEVEL", "INFO"))
    cfg = Settings.from_env()
    logger.info("voice_session vad=silero stt_alias={} llm_group={} tts_model={}",
                cfg.stt_model, cfg.llm_model, cfg.tts_model)
    transport = SmallWebRTCTransport(
        webrtc_connection=runner_args.webrtc_connection,
        params=TransportParams(audio_in_enabled=True, audio_out_enabled=True),
    )
    stt = OpenAISTTService(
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
        settings=GuardedVoiceLLMService.Settings(
            model=cfg.llm_model,
            system_instruction=(
                "You are a concise voice assistant. Reply briefly in natural spoken "
                "language, without verbose formatting. You may use cloud models "
                "only through the locally hosted LiteLLM routing gateway."
            ),
            max_completion_tokens=cfg.llm_reply_tokens,
        ),
    )
    tts = HubWavTTSService(
        base_url=cfg.hub_url, model=cfg.tts_model,
        voice=cfg.tts_voice, instructions=cfg.tts_instructions,
    )
    user, assistant = LLMContextAggregatorPair(
        LLMContext(),
        user_params=LLMUserAggregatorParams(vad_analyzer=SileroVADAnalyzer()),
    )
    pipeline = Pipeline([
        transport.input(), stt, user, llm, tts, VoiceTimingLogger(),
        transport.output(), assistant
    ])
    worker = PipelineWorker(
        pipeline,
        name="lan-voice-prototype",
        params=PipelineParams(audio_out_sample_rate=24000, enable_metrics=True, enable_usage_metrics=False),
        processor_unusable_policy=ProcessorUnusablePolicy.END,
    )
    runner = WorkerRunner(handle_sigint=runner_args.handle_sigint)
    await runner.add_workers(worker)

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(transport, client):
        await runner.cancel()

    await runner.run()

if __name__ == "__main__":
    from pipecat.runner.run import main
    main()
