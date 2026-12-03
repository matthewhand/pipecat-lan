"""Read-only catalog of the configured voice pipeline."""
import re

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from config import Settings, flag


def install_voice_pipelines(app: FastAPI) -> None:
    # The owner-gated browser profile does not expose client discovery.
    if flag("PIPECAT_MING_LIVE", False):
        return

    @app.get("/v1/voice/pipelines")
    async def voice_pipelines():
        headers = {"Cache-Control": "no-store"}
        try:
            settings = Settings.from_env()
        except ValueError:
            return JSONResponse(
                {"detail": "Voice pipeline configuration is unavailable"},
                status_code=503,
                headers=headers,
            )
        aliases = {"stt": settings.stt_model, "llm": settings.llm_model, "tts": settings.tts_model}
        if not all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}", value)
                   and "://" not in value for value in aliases.values()):
            return JSONResponse(
                {"detail": "Voice pipeline aliases are unavailable"},
                status_code=503,
                headers=headers,
            )
        return JSONResponse(
            {"version": 1, "active": "default", "pipelines": [{"id": "default", **aliases}]},
            headers=headers,
        )
