"""Transcript-free timing logs for the voice pipeline."""
from loguru import logger
from pipecat.frames.frames import MetricsFrame
from pipecat.metrics.metrics import (
    ProcessingMetricsData, TTFAMetricsData, TTFATMetricsData, TTFBMetricsData,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor


class VoiceTimingLogger(FrameProcessor):
    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, MetricsFrame) and direction == FrameDirection.DOWNSTREAM:
            for item in frame.data:
                # Ignore startup baseline values. Buffered TTS logs synthesis
                # elapsed time separately; queued playback is not a turn timer.
                if item.model is None:
                    continue
                if item.processor.startswith("HubWavTTSService") and isinstance(item, (TTFBMetricsData, TTFAMetricsData)):
                    continue
                if isinstance(item, (TTFBMetricsData, ProcessingMetricsData)):
                    seconds = item.value
                elif isinstance(item, TTFAMetricsData):
                    seconds = item.ttfa
                elif isinstance(item, TTFATMetricsData):
                    seconds = item.ttfat
                else:
                    continue
                logger.info("voice_metric processor={} model={} metric={} seconds={:.3f}",
                            item.processor, item.model, type(item).__name__, seconds)
        await self.push_frame(frame, direction)
