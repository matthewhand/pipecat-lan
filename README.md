# Pipecat LAN voice prototype (isolated staging)

Status: source-only candidate; not a production service. Inference uses the
locally hosted LiteLLM gateway, which **may forward to cloud providers**.
No ACPX, paid inference calls, or existing service restarts during preparation.
Tested against Pipecat v1.14.0 source API. Runner uses SmallWebRTC prebuilt browser UI.

## Data path

Browser <-> SmallWebRTC Pipecat
 -> local Faster-Whisper :9002 (/v1/audio/transcriptions)
 -> local LiteLLM :8000 (/v1/chat/completions, default model group `tiny`;
    LiteLLM chooses the underlying cloud/local provider and fallback)
 -> local audio.cpp-hub Qwen3 :18081 (/v1/audio/speech; WAV adapter)
 -> Browser.

## Host-only development setup

python3 -m virtualenv .venv  # python3-venv is not installed on Ubuntu-Max
.venv/bin/pip install --no-cache-dir -r requirements.txt
cp .env.example .env
chmod 600 .env
# LITELLM_MODEL=tiny by default; choose any approved generic LiteLLM group via .env.
# Do NOT invent/copy a production credential; separate approval is required before P1 inference.
.venv/bin/python p0_preflight.py  # GET-only route inventory; warns on unverified billing
.venv/bin/python doctor.py  # GET only, no inference
.venv/bin/pytest -q

# For a deliberately gated loopback experiment, not a service installation:
.venv/bin/python bot.py -t webrtc --host 127.0.0.1 --port 8186
# Expected built-in browser UI: http://127.0.0.1:8186/client/

LAN web/mic access requires separate secure HTTPS termination, identity controls
and WebRTC connection planning. Do not expose 8186 on 0.0.0.0 without these gates.

## P0.5 voice safety (source-only)

- Default `LITELLM_MODEL=tiny`; Pipecat accesses only the local LiteLLM gateway.
- Conversation context is limited to `LLM_CONTEXT_TOKENS=8192`, including system
  instructions, whole text turns, reply reservation and conservative safety headroom.
  The bound uses UTF-8 byte counts, **not** a model-specific tokenizer; oversized
  latest user turns and unsupported tools/multimodal payloads fail closed.
- `LLM_MAX_REPLY_TOKENS=512` sets Pipecat's `max_completion_tokens`, with
  `stream=True` where supported. A single per-process LLM generation is allowed.
- The OpenAI SDK makes **zero** automatic retries; visible 429s open a per-process
  cooldown (default 60s). LiteLLM's independent router retries/fallbacks still
  need separate operational approval and cost assurances.
- See [P0.5 audit](P0.5-AUDIT-2026-10-25.md). First inference is **NO-GO** until
  all reachable `tiny`/fallback billing and gateway authentication gates clear.
- Offline regression: `.venv/bin/python -m pytest -q tests`; read-only metadata:
  `.venv/bin/python p0_preflight.py`. Neither requests inference.

## Live status (2026-10-25)

A bounded synthetic audio round-trip succeeds through Qwen3 VoiceDesign, Faster-Whisper, LiteLLM `tiny`, and back to playable mono PCM16 WAV. A live SmallWebRTC client also completed two consecutive synthetic voice turns, interruption, disconnect, and reconnect. Timings and results: [P1/P2 live verification](P1-VOICE-ROUNDTRIP-2026-10-25.md).

The Pipecat SmallWebRTC prototype is running on `10.0.0.30:8186`; its built-in `/client/` returns 200 from Ubuntu-Max. Synthetic WebRTC audio completed two turns. A Windows-side TCP check failed, so LAN reachability still needs a firewall/network check. This HTTP endpoint is unauthenticated; mobile browser microphones still need HTTPS. The ignored `.env` uses `local-no-auth` only because the local gateway accepts anonymous chat requests; do not expose the prototype outside loopback without an approved HTTPS/authenticated access path.

## Known limits

- The selected LiteLLM model is a **configurable generic group** (`tiny` by default).
  It is not pinned to Bonsai or any provider; `tiny` currently includes cloud backends
  and `tiny-fallback`. Provider cost/free-tier eligibility is **not verified**.
- LiteLLM inbound chat authentication remains unverified; actual inference needs
  separate approval. See the dated P0 audit and its policy clarification.
- TTS VoiceDesign input/output format is source-verified but not confirmed by live synthesis.
- WAV hub adapter deliberately rejects non-WAV and oversized responses.
- Pipecat OpenAISTTService is utterance-based; Whistle stream STT is optional future.
- No ElevenLabs configured; LiteLLM may use configured cloud fallbacks (not automatically zero-cost).
- Hub multipart transcription source patch is separate, not applied to running hub.
- Owner stopped former 7860 (LeapTalk) and 7861 (ROCm Voice Agent) services; neither has been repurposed.
- Primary audio.cpp-hub :18080 now hosts Nemotron 3.5 ASR Q8, instance name nemotron-asr.
- Pipecat still targets the standalone Faster-Whisper :9002 for STT until the multipart hub patch or a native adapter is deployed.
- Qwen3 VoiceDesign :18081 remains the prototype TTS endpoint; actual Qwen3 WAV inference format is not yet verified.
