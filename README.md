# Pipecat LAN voice prototype (isolated staging)

Status: source-only candidate; not a production service. No cloud dependency required.
No ACPX, no remote model calls, no existing service restarts.
Tested against Pipecat v1.14.0 source API. Runner uses SmallWebRTC prebuilt browser UI.

## Data path

Browser <-> SmallWebRTC Pipecat
 -> local Faster-Whisper :9002 (/v1/audio/transcriptions)
 -> local LiteLLM :8000 (/v1/chat/completions, route MUST be locally allowlisted)
 -> local audio.cpp-hub Qwen3 :18081 (/v1/audio/speech; WAV adapter)
 -> Browser.

## Host-only development setup

python3 -m virtualenv .venv  # python3-venv is not installed on Ubuntu-Max
.venv/bin/pip install --no-cache-dir -r requirements.txt
cp .env.example .env
chmod 600 .env
# Only bonsai-local is allowlisted. Chat auth is not verified: consult P0-AUDIT-2026-10-25.md.
# Do NOT invent/copy a production credential; separate approval is required before P1 inference.
.venv/bin/python p0_preflight.py  # GET-only with zero-cloud route assertions
.venv/bin/python doctor.py  # GET only, no inference
.venv/bin/pytest -q

# For a deliberately gated loopback experiment, not a service installation:
.venv/bin/python bot.py -t webrtc --host 127.0.0.1 --port 8186
# Expected built-in browser UI: http://127.0.0.1:8186/client/

LAN web/mic access requires separate secure HTTPS termination, identity controls
and WebRTC connection planning. Do not expose 8186 on 0.0.0.0 without these gates.

## Known limits

- The selected LiteLLM route is bonsai-local, audited to 127.0.0.1:1234 with no route fallback;
  inbound LiteLLM chat authentication is still unverified and real inference needs separate approval.
- TTS VoiceDesign input/output format is source-verified but not confirmed by live synthesis.
- WAV hub adapter deliberately rejects non-WAV and oversized responses.
- Pipecat OpenAISTTService is utterance-based; Whistle stream STT is optional future.
- No ElevenLabs configured; no cloud fallback.
- Hub multipart transcription source patch is separate, not applied to running hub.
- Owner stopped former 7860 (LeapTalk) and 7861 (ROCm Voice Agent) services; neither has been repurposed.
- Primary audio.cpp-hub :18080 now hosts Nemotron 3.5 ASR Q8, instance name nemotron-asr.
- Pipecat still targets the standalone Faster-Whisper :9002 for STT until the multipart hub patch or a native adapter is deployed.
- Qwen3 VoiceDesign :18081 remains the prototype TTS endpoint; actual Qwen3 WAV inference format is not yet verified.
