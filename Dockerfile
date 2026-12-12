FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.lock.txt ./requirements.lock.txt
RUN python -m pip install --no-cache-dir --requirement requirements.lock.txt

COPY bot.py client_tools.py client_admission.py config.py healthcheck.py hub_tts.py ming_phrase_stream.py owner_access.py local_clients.py vision_tool.py voice_policy.py voice_telemetry.py lan_transport.py raw_pcm_serializer.py raw_ws_control.py raw_ws_auth.py readiness.py voice_pipelines.py recording_job.py ./
COPY clients/local/ ./clients/local/
USER 1000:1000

ENTRYPOINT ["python", "bot.py"]
