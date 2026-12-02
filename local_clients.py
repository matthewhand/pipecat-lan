"""Bounded direct-local SDK clients; no environment proxy, redirect or retry."""
from openai import DefaultAsyncHttpxClient
from pipecat.frames.frames import ErrorFrame
from pipecat.services.openai.stt import OpenAISTTService

from config import loopback_api_url


def local_http_client():
    return DefaultAsyncHttpxClient(trust_env=False, follow_redirects=False, timeout=30.0)


class LocalOpenAISTTService(OpenAISTTService):
    def __init__(self, *, base_url, api_key="local-stt-only", **kwargs):
        loopback_api_url(base_url, "STT_BASE_URL")
        super().__init__(api_key=api_key, base_url=base_url,
                         http_client=local_http_client(), **kwargs)
        self._client = self._client.with_options(max_retries=0, timeout=30.0,
                                                organization="", project="")

    async def run_stt(self, audio):
        async for frame in super().run_stt(audio):
            if isinstance(frame, ErrorFrame):
                yield ErrorFrame(error="Local transcription is unavailable")
            else:
                yield frame

    async def cleanup(self):
        try:
            await super().cleanup()
        finally:
            await self._client.close()
