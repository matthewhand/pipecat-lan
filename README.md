# Pipecat LAN voice prototype (isolated staging)

Status: running LAN prototype; unauthenticated and intended only for the trusted LAN. Inference uses the local LiteLLM gateway, which can forward to cloud providers. The owner approved model group tiny. Pipecat 1.14.0 uses the SmallWebRTC prebuilt browser UI and Docker Compose, with an Ubuntu-Max override.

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
# Paid inference through tiny is owner-approved; the dynamic model group can route to cloud providers.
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
- See [P0.5 audit](P0.5-AUDIT-2026-10-25.md). The owner subsequently approved paid inference through tiny; the group can route recognized speech to cloud providers.
- Offline regression: `.venv/bin/python -m pytest -q tests`; read-only metadata:
  `.venv/bin/python p0_preflight.py`. Neither requests inference.

## Docker Compose on Ubuntu-Max

Run from the project directory:

```sh
docker compose -f compose.yaml -f compose.ubuntu-max.yaml up -d --build
docker compose -f compose.yaml -f compose.ubuntu-max.yaml ps
docker compose -f compose.yaml -f compose.ubuntu-max.yaml logs -f pipecat
```

The Ubuntu-Max override uses host networking, so there is no Docker `ports:` mapping; Pipecat binds directly to `10.0.0.30:8186`. Host mode preserves loopback model-service access and LAN-routable WebRTC ICE. The generic base Compose file maps only the UI/API TCP port to loopback.

## Live status (2026-10-26)

The buffered TTS lifecycle is fixed and the Compose voice path passed a sequential LAN test from Ubuntu-GTX: two spoken replies, disconnect/reconnect, then a third reply. First audible response after input was 2.7–5.9 seconds in this three-turn sample. All 72 offline tests pass, and runtime source hashes match the deployed container.

See [current status](TODO-CURRENT-STATUS.md), [final validation and model/timing evidence](VALIDATION-2026-10-26.md), and [operations](OPS-2026-10-25.md).

The endpoint is http://10.0.0.30:8186/client/, intentionally unauthenticated HTTP on the trusted LAN by owner request. Tailscale Serve is still disabled pending owner sign-in. Physical browser/phone microphone acceptance remains untested.

## Known limits

- The selected LiteLLM model is a **configurable generic group** (`tiny` by default).
  It is not pinned to Bonsai or any provider; `tiny` currently includes cloud backends
  and `tiny-fallback`. Provider cost/free-tier eligibility is **not verified**.
- LiteLLM inbound chat authentication is not configured; the local gateway accepts the prototype no-auth request. Paid inference through tiny was approved by the owner and verified in synthetic sessions. The tiny group may select cloud backends, so recognized speech is sent to the selected provider.
- Qwen3 VoiceDesign input/output format was confirmed by live WAV synthesis.
- WAV hub adapter deliberately rejects non-WAV and oversized responses.
- Pipecat OpenAISTTService is utterance-based; Whistle stream STT is optional future.
- No ElevenLabs configured; LiteLLM may use configured cloud fallbacks (not automatically zero-cost).
- Hub multipart transcription source patch is separate, not applied to running hub.
- Owner stopped former 7860 (LeapTalk) and 7861 (ROCm Voice Agent) services; neither has been repurposed.
- Primary audio.cpp-hub :18080 now hosts Nemotron 3.5 ASR Q8, instance name nemotron-asr.
- Pipecat still targets the standalone Faster-Whisper :9002 for STT until the multipart hub patch or a native adapter is deployed.
- Qwen3 VoiceDesign :18081 remains the TTS endpoint and returned playable WAV in synthetic voice tests.

## Kiosk integration (ubuntu-gtx + face presence)

The Playground client served by this bot (`/client/`) is the wall display on
ubuntu-gtx. Chrome there autostarts in `--kiosk` mode on this host's
`:8186/client/` with DevTools on `127.0.0.1:9222` (gtx only).

[face-presence-private](https://github.com/matthewhand/face-presence-private)
runs headless on gtx with the `x11-kiosk-prompt` profile:

- **Gate:** the webcam is only opened after 5 minutes of no X input on the
  kiosk (`x11` detector, `idle_seconds: 300`) or while a screensaver is
  active. It is held while a face is present (`hold_while_present`) and
  released when the face leaves.
- **Prompt, not auto-connect:** on a face it runs `kiosk-prompt show`, which
  injects a click-through "Hi! Tap Connect to talk" banner and a pulsing ring
  around this client's **Connect** button over DevTools. It never connects or
  opens the microphone; a person has to tap Connect. On face-gone it runs
  `kiosk-prompt hide`. A session that is already connected is left alone.
- **Auto-hide on Connect:** the injected overlay polls for the Connect
  button every 500 ms and removes itself once the button disappears (it turns
  into Disconnect when a session starts), so no hook in this bot is needed.
- **Optional auto-disconnect:** `KIOSK_DISCONNECT_AFTER_ABSENT_SECONDS` in
  gtx's `~/.config/face-presence/kiosk-prompt.env` (default 0 = off) clicks
  Disconnect after a long absence.
- **Presence to Home Assistant:** face presence publishes retained
  `face_presence/<host>/present` ON/OFF (binary_sensor, occupancy) over MQTT
  when its broker login is configured.

Nothing in this repo changes for the integration; the bot keeps the hosted
`tiny` LiteLLM group. The MacBook's avatar can also use this bot as its voice
endpoint (`--voice http://<max>:8186/api/offer`), only while Carousel shows.
If the bot only accepts one session at a time, a kiosk session and a Mac
avatar session will contend.

## Readiness

The Pipecat runner's `GET /status` response and Docker health check retain their existing liveness and transport discovery contracts. Clients evaluating the selected LLM route should query `GET /readiness` separately. Its `llm_backend_metadata` scope reports bounded metadata reachability for explicitly configured targets.

Set `PIPECAT_READINESS_LLM_URLS` to a JSON array of up to four unique literal loopback HTTP API roots with explicit ports, for example `["http://127.0.0.1:19001/v1"]`. The path can be empty, `/` or `/v1`. Missing or invalid configuration returns HTTP 503 `unknown` and opens no connection. Only the configured endpoints receive a `GET` to their `/models` route, with no proxy, redirects, cookies, credentials or model requests.

| Observation | HTTP | Status |
| --- | --- | --- |
| A configured target refuses, times out or returns invalid metadata | 503 | `unavailable` |
| Every configured target returns valid metadata | 503 | `unknown` / `effective_route_unverified` |
| A previous observation expired and another request is refreshing it | 503 | `stale` / `refresh_in_progress` |

Individual dependencies can be reported `available` after valid metadata. A mixed pool is `unavailable` because its effective routing and fallback policy cannot be inferred from this list. Recovery refreshes individual observations from new metadata. Even an all-available list cannot verify which backend the selected LiteLLM group will use, so this endpoint does not return a route-ready result.

Each target has an isolated client, a two-second whole-probe deadline and a 64 KiB identity-encoded response limit. A process-local five-second cache and a single refresh allow concurrent polls without a request storm. A cold poll waits for that bounded batch. During a refresh of expired data, concurrent polls receive `stale` with no old dependency claims. Responses are marked `Cache-Control: no-store`.

This is a source-only contract. Runtime speech, recovered backends and the effective gateway route require separate verification.
