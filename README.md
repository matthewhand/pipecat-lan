# Pipecat LAN voice prototype (isolated staging)

Status: source-only candidate; not a production service. No cloud dependency required.
No ACPX, no remote model calls, no existing service restarts.
Tested against Pipecat v1.14.0 source API. Runner uses SmallWebRTC prebuilt browser UI.

## Data path

Browser <-> SmallWebRTC Pipecat
 -> local Faster-Whisper :9002 (/v1/audio/transcriptions)
 -> local LiteLLM :8000 (/v1/chat/completions, route MUST be locally allowlisted)
 -> local audio.cpp-hub :18080 (/v1/audio/speech; WAV adapter)
 -> Browser.

## Host-only development setup

python3 -m venv .venv
.venv/bin/pip install --no-cache-dir -r requirements.txt
cp .env.example .env
chmod 600 .env
# Put verified local-only LITELLM_MODEL and local LITELLM_API_KEY in .env.
.venv/bin/python doctor.py  # GET only, no inference
.venv/bin/pytest -q

# For a deliberately gated loopback experiment, not a service installation:
.venv/bin/python bot.py -t webrtc --host 127.0.0.1 --port 8186
# Expected built-in browser UI: http://127.0.0.1:8186/client/

LAN web/mic access requires separate secure HTTPS termination, identity controls
and WebRTC connection planning. Do not expose 8186 on 0.0.0.0 without these gates.

## Known limits

- No end-to-end speech/inference test authorised: exact LiteLLM local route,
  model capability and TTS voice format still need independent verification.
- WAV hub adapter deliberately rejects non-WAV and oversized responses.
- Pipecat OpenAISTTService is utterance-based; Whistle stream STT is optional future.
- No ElevenLabs configured; no cloud fallback.
- Hub multipart transcription source patch is separate, not applied to running hub.
- Existing 7860 (LeapTalk) and 7861 (ROCm voice agent) are untouched.
