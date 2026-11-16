# Pipecat LAN voice prototype (isolated staging)

Status: running LAN prototype; unauthenticated and intended only for the trusted LAN. The live Ubuntu-Max service uses the LiteLLM `local` group on port 8000 with a 4,096-token context. Pipecat 1.14.0 uses the SmallWebRTC prebuilt browser UI and Docker Compose, with an Ubuntu-Max override.

## Data path

Browser <-> SmallWebRTC Pipecat
 -> local Faster-Whisper :9002 (/v1/audio/transcriptions)
 -> local LiteLLM :8000 (/v1/chat/completions, `local` on Ubuntu-Max;
    Gyro-S is preferred and Qwen3.8-27B is the fallback)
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

- Host-only defaults are `LITELLM_MODEL=tiny` and `LLM_CONTEXT_TOKENS=8192`. The live Ubuntu-Max Compose override selects `local` and `4096`.
- The context limit includes system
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

Use `main` in `/home/matthewh/dev/pipecat-lan-private` for the live deployment. Check the effective `LITELLM_MODEL` before recreating the service from a different checkout.

```sh
docker compose -p pipecat-lan-private -f compose.yaml -f compose.ubuntu-max.yaml up -d --no-build --pull never --no-deps --wait pipecat
docker compose -f compose.yaml -f compose.ubuntu-max.yaml ps
docker compose -f compose.yaml -f compose.ubuntu-max.yaml logs -f pipecat
```

The Ubuntu-Max override uses host networking, so there is no Docker `ports:` mapping; Pipecat binds directly to `10.0.0.30:8186`. Host mode preserves loopback model-service access and LAN-routable WebRTC ICE. The generic base Compose file maps only the UI/API TCP port to loopback.

## Voice health

`/status` confirms that the WebRTC listener is ready. To verify speech after
an Ubuntu-Max reboot, replay a recording and listen for the returned WebRTC
audio. For the LLM, check these loopback endpoints on Ubuntu-Max.

```sh
curl -fsS http://127.0.0.1:19888/health # Gyro-S
curl -fsS http://127.0.0.1:19889/health # Qwen fallback through the shared relay
curl -fsS http://127.0.0.1:19890/health # Qwen worker
```

See `/home/matthewh/dev/litellm-local-restore-20261116/README.md` for Qwen
worker recovery and the separate ZONOS3 profile. To restore Pipecat's
previous `tiny` settings, run
`/home/matthewh/dev/pipecat-lan-private/rollback/local-cutover-20261113/restore-tiny.sh`.

## Live status (2026-10-26)

The buffered TTS lifecycle is fixed and the Compose voice path passed a sequential LAN test from Ubuntu-GTX: two spoken replies, disconnect/reconnect, then a third reply. First audible response after input was 2.7–5.9 seconds in this three-turn sample. All 72 offline tests pass, and runtime source hashes match the deployed container.

See [current status](TODO-CURRENT-STATUS.md), [final validation and model/timing evidence](VALIDATION-2026-10-26.md), and [operations](OPS-2026-10-25.md).

The endpoint is http://10.0.0.30:8186/client/, intentionally unauthenticated HTTP on the trusted LAN by owner request. Tailscale Serve is still disabled pending owner sign-in. Physical browser/phone microphone acceptance remains untested.

## Known limits

- The separate `tiny` canary may send recognized speech to a cloud backend. The Ubuntu-Max LAN profile uses the local model group.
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

The kiosk uses the Ubuntu-Max LAN profile. The MacBook's avatar can also use this bot as its voice
endpoint (`--voice http://<max>:8186/api/offer`), only while Carousel shows.
If the bot only accepts one session at a time, a kiosk session and a Mac
avatar session will contend.


## Tiny latency canary on Ubuntu-Max

The canary runs from this checkout as Compose project `pipecat-tiny-canary`.
Its loopback WebRTC endpoint is `127.0.0.1:8188`. Both variants share the
Whisper and Qwen3 TTS services. Canary defaults are a 2-second LLM queue
limit, a 12-second admitted LLM deadline and a 96-token reply cap. Queue
time is logged separately.

```sh
# Baseline through the existing LiteLLM tiny group (can incur provider charges).
docker compose -p pipecat-tiny-canary -f compose.tiny-canary.yaml up -d --wait pipecat

# Local candidate. Reuse the installed gateway image and existing local model.
docker image tag "$(docker inspect -f '{{.Image}}' litellm)" pipecat-tiny-gateway:local
PIPECAT_CANARY_LLM_URL=http://127.0.0.1:8196/v1 PIPECAT_CANARY_API_KEY=canary-local-only \
  docker compose -p pipecat-tiny-canary -f compose.tiny-canary.yaml --profile local-model up -d --wait

# Remove both canary containers after development.
docker compose -p pipecat-tiny-canary -f compose.tiny-canary.yaml --profile local-model down
```

The isolated gateway on `127.0.0.1:8196` maps `tiny` to the existing local
`qwen38-27b` backend with zero retries and no fallback. Supply PCM16 mono
fixtures to `scripts/webrtc_acceptance.py` with `--url http://127.0.0.1:8188`
and `--reconnect`. Keep the same fixtures and limits for both routes.

On 13 November 2026 (AEDT), the local route passed two sequential turns and
one after reconnect. First audio after input was 3.442, 5.401 and 3.161 seconds.
The first shared-route turn hit the 12-second LLM deadline before first token
with effectively zero Pipecat queue wait. This is a small synthetic sample.
