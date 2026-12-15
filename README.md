# Pipecat LAN voice service

[![CI](https://github.com/matthewhand/pipecat-lan/actions/workflows/ci.yml/badge.svg)](https://github.com/matthewhand/pipecat-lan/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Talk to a voice assistant from a browser over WebRTC or from a thin client over a raw PCM WebSocket. Pipecat connects speech recognition, a configurable LLM endpoint and speech synthesis. The local browser page serves its own interface and requests microphone access when you select **Connect**. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the module map and boundaries.

The legacy Ubuntu-Max profile runs on a trusted LAN without authentication. The [last recorded deployment](https://github.com/matthewhand/pipecat-lan/issues/23#issuecomment-7245165429) used `0db1c2b`. The [physical microphone and LAN acceptance issue](https://github.com/matthewhand/pipecat-lan/issues/23) remains open. The earlier [Ming speech synthesis candidate](docs/MING_TTS_CANARY_20261130.md) has retained offline coverage.

## Ming owner-gated local profile

The [Ming live-profile source and operator checklist](docs/MING_LIVE_20261203.md) add opt-in phrase streaming through audio.cpp-hub and native Ming, an owner ingress gate, direct local LLM/STT clients, and an offline-derived image recipe. Ming supplies speech synthesis; Pipecat owns the browser conversation. These files are source preparation, not evidence of a deployed service or a successful physical spoken turn. The legacy profile remains unchanged.

## Windows1 Reachy canary

The [Windows1 loopback canary guide](docs/WINDOWS1-REACHY-CANARY.md) covers the offline preflight, separate Windows runtime checks and rollback.

## Browser preview

The same `/local/` page adapts to your device. **Orbit** puts a large microphone button in the centre on phones and touch-first kiosks. **Studio** uses two columns on screens at least 52rem wide with a fine pointer and hover support. Resizing keeps the current call, recording choice and playback controls intact. The waveform is decorative. **Ready to talk** appears only once the assistant confirms the session.

The screenshot below shows the earlier layout.

![Pipecat LAN local voice page showing Ready to talk and a Disconnect button](docs/media/local-voice-ready.png)

Historical `synthetic_fake_microphone` screenshot: Chromium reached **Ready to talk** on `/local/` in an isolated loopback session. The separate [reproducible synthetic receipt](docs/receipts/local-voice-first-run.json) exercises the page JavaScript with mocked browser APIs in Node. It checks the status transitions, offer target, matching ready acknowledgement, reply-track handling, autoplay recovery and teardown. It does not replay Chromium or verify audio packets, audible playback or a spoken turn. Physical microphone, speaker and spoken-reply acceptance remain open ([#23](https://github.com/matthewhand/pipecat-lan/issues/23), [#53](https://github.com/matthewhand/pipecat-lan/issues/53)).

With Node.js on `PATH` and the [Python test environment](#first-run-on-the-development-host) set up, run this from the repository root to compare the generated receipt byte for byte without overwriting the committed file:

```sh
.venv/bin/python -m pytest -q -rs tests/test_local_voice_page.py::test_browser_cancellation_and_playback_contracts
```

A skip means the receipt was not verified. A pass verifies only the mocked fixture, not live voice acceptance. Regenerate only after an intentional change to the fixture or another source tracked by the receipt: `node scripts/local_voice_receipt.cjs > docs/receipts/local-voice-first-run.json`. Review the diff and rerun the check before committing.

For permission, autoplay, and reconnect checks, use the [privacy-safe browser recovery guide](docs/BROWSER-RECOVERY-EVIDENCE.md).

[Earlier Firefox recording of the upstream Playground connecting and disconnecting](docs/media/playground-session.gif). The Playground is available separately at `/client/`.

## Data path

```text
Browser (SmallWebRTC, port 8186) or thin client (raw-PCM WebSocket, separate port)
  → Nemotron ASR on audio.cpp-hub (port 18083, /v1/audio/transcriptions)
  → LiteLLM (port 8000, /v1/chat/completions, flash-lite in the Ubuntu-Max profile)
  → Qwen3 TTS on audio.cpp-hub (port 18081, /v1/audio/speech)
  → reply audio to the connected client
```

## First run on the development host

Run the offline suite from a fresh checkout with Python 3.12. Installing the pinned dependencies requires a package source. The tests use fixtures and run without a microphone, model servers or gateway credentials.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock.txt
.venv/bin/python -m pytest -q tests
```

On a host without the standard `venv` module or `ensurepip`, use `python3.12 -m virtualenv .venv` for the first command if `virtualenv` is installed.

The offline browser fixture also requires Node.js. From the repository root, check that `node` is available and run the fixture directly:

```sh
node --version
node --test tests/local_voice_client.cjs
```

If `node` is not on `PATH`, pytest skips the browser lifecycle and receipt check; a skip means those checks did not run. The direct Node command runs the mocked lifecycle tests only; pytest also compares the generated receipt with the committed copy. These checks are not evidence of live voice acceptance.

### Connect a browser on loopback

The browser sends microphone audio over SmallWebRTC. These are the default backends selected by the host example. They must already be available to complete a spoken turn.

| Stage | Model or routing group | API root |
| --- | --- | --- |
| Transcribe speech | `nemotron-asr` | `http://127.0.0.1:18083/v1` |
| Generate a reply | `flash-lite` via LiteLLM | `http://127.0.0.1:8000/v1` |
| Speak the reply | `qwen3-vd` via the WAV adapter | `http://127.0.0.1:18081/v1` |

Create a private configuration in the checkout. This preserves an existing `.env`.

```sh
(umask 077 && cp -n .env.example .env)
```

For a voice session, set `LITELLM_API_KEY` in `.env` to an approved gateway client credential and keep `TTS_INSTRUCTIONS` nonempty for Qwen3 VoiceDesign. Exported shell variables take precedence over `.env`. Check the selected LiteLLM group's routing and billing before speaking. A loopback gateway can forward transcribed speech to a cloud provider.

An existing Faster-Whisper setup can keep `STT_MODEL=whisper-1` and set `STT_BASE_URL` to its own API root.

For an approved local session, use a spare loopback port. Open [the local voice page](http://127.0.0.1:18186/local/) in a browser on the same host. It loads its assets from this runner and requests audio only after **Connect**. Allow microphone access, wait for **Ready to talk**, then speak. If the browser pauses reply audio, choose **Play reply audio**. **Disconnect** releases the microphone. The upstream Playground remains available at `/client/`. Stop the development runner with Ctrl+C.

```sh
.venv/bin/python bot.py -t webrtc --host 127.0.0.1 --port 18186
```

The Ubuntu-Max Compose service has its own bind address and port. LAN browser microphone access requires a secure browser origin, an access policy and working WebRTC connectivity. For the owner’s [physical acceptance record (#23)](https://github.com/matthewhand/pipecat-lan/issues/23), note the source revision and image, browser and device, whether a spoken input produced an audible reply on the physical speaker, and whether reconnect recovered. Record the LAN access and rollback decision separately.

### Optional microphone transcription

When the operator configures `PIPECAT_RECORDINGS_HUB_URL` as a loopback HTTP
origin with an explicit port, `/local/` offers a per-connection checkbox.
Select it before Connect to capture the first ten minutes of mono microphone
audio. Assistant replies are excluded. Capture stops at the limit. The
session sends the buffered audio to the hub for transcription when it ends.
The choice resets on disconnect or failure. Hub submission is best effort and
the page does not display a transcript.

Leave the setting unset until the receiver and its retention policy are verified.
The receiver must accept a multipart `POST /api/recordings` with `file` (a mono
16 kHz PCM16 WAV), `source=pipecat` and `mode=transcribe-speakers`. HTTP 202
acknowledges the job. It does not confirm transcription or deletion. A working
speech endpoint alone gives no assurance that this receiver is installed.
The [handoff tests](tests/test_recording_job.py) use a simulated receiver.

### Operator diagnostics

- `.venv/bin/python tools/doctor.py` performs credential-free metadata GETs for the gateway, STT and TTS endpoints and an auxiliary ASR hub (`ASR_HUB_BASE_URL`, default port 18080). An unavailable auxiliary hub also gives a nonzero exit.
- `.venv/bin/python tools/fast_stt_tts_benchmark.py tests/fixtures/fast_stt_tts_budget.json` replays checked-in STT and TTS timings and exits 0 when the fastest fully accurate pair stays inside the fast-local budgets (0.100 s STT, 0.400 s TTS). It does not contact a service or measure the LLM stage. Live loopback measurement remains `tools/local_latency_benchmark.py` and still needs the routing and cost decision in [#55](https://github.com/matthewhand/pipecat-lan/issues/55).
- `.venv/bin/python tools/p0_preflight.py` checks the selected models and inspects the operator's local LiteLLM configuration at `~/open-litellm-private/litellm-config.local.yaml`. The offline route review follows aliases and combines explicit, wildcard, default, context-window and content-policy fallbacks. It lists possible destinations. A zero member count means the static file lacks a definition. A missing or invalid token limit on any possible route leaves the overall limit unknown, even if another member has an explicit zero. Runtime database overrides, provider selection, billing and microphone acceptance require separate evidence.

## P0.5 voice safety (source-only)

- Source defaults are `LITELLM_MODEL=flash-lite` and `LLM_CONTEXT_TOKENS=8192`. The Ubuntu-Max Compose override defaults to `flash-lite` and a 4,096-token window.
- The context limit includes system
  instructions, serialized tool definitions, whole text turns, reply reservation,
  and safety headroom. The bound uses UTF-8 byte counts, **not** a model-specific
  tokenizer. Session setup rejects instructions and tools that leave no room
  for a user message; advertise only the tools needed for the session.
- `LLM_MAX_REPLY_TOKENS=512` sets Pipecat's `max_completion_tokens`, with
  `stream=True` where supported. A single per-process LLM generation is allowed.
- The OpenAI SDK makes **zero** automatic retries. For a private canary, set
  `LITELLM_FAIL_FAST=1` with `LITELLM_MODEL=local-orchestration` and a literal
  loopback LiteLLM URL after verifying the alias routes only to a local model.
  This source option defaults to `0`. It sends zero router retries and disables
  fallbacks for each voice chat-completion request.
- When a route reaches capacity, LiteLLM can return HTTP 429 with
  "No deployments available for selected model." Pipecat reports a nonfatal
  application error and keeps the session open. The per-process cooldown uses
  a positive numeric `Retry-After` bounded to 1–120 seconds. With a missing or
  invalid header it uses `LLM_429_COOLDOWN_SECONDS` (30–300, default 60).
  Turns during cooldown skip the model request, even across a reconnect.
- See [P0.5 audit](docs/archive/P0.5-AUDIT-2026-10-25.md). The owner subsequently approved paid inference through tiny; the group can route recognized speech to cloud providers.

## Docker Compose on Ubuntu-Max

Use `main` in this checkout for the live deployment. Check the effective `LITELLM_MODEL` before recreating the service from a different checkout.

```sh
docker compose -p pipecat-lan-private -f compose.yaml -f compose.ubuntu-max.yaml up -d --no-build --pull never --no-deps --wait pipecat
docker compose -f compose.yaml -f compose.ubuntu-max.yaml ps
docker compose -f compose.yaml -f compose.ubuntu-max.yaml logs -f pipecat
```

The Ubuntu-Max override uses host networking, so there is no Docker `ports:` mapping; Pipecat binds directly to `10.0.0.30:8186`. Host mode preserves loopback model-service access and LAN-routable WebRTC ICE. Use `compose.yaml` as a merge base, not a standalone deployment: its bridge-networked service cannot reach the host’s loopback model services.

## Voice health

`/status` confirms that the WebRTC listener is ready. To verify speech after
an Ubuntu-Max reboot, replay a recording and listen for the returned WebRTC
audio. For the LLM, check these loopback endpoints on Ubuntu-Max.

```sh
curl -fsS http://127.0.0.1:19888/health # Gyro-S
curl -fsS http://127.0.0.1:19889/health # Qwen fallback through the shared relay
curl -fsS http://127.0.0.1:19890/health # Qwen worker
```

See the operator's local LiteLLM restore notes (kept outside this
repository) for Qwen worker recovery and the separate ZONOS3 profile. To restore Pipecat's
previous `tiny` settings, run
`rollback/local-cutover-20261113/restore-tiny.sh` from the checkout root (operator-local tooling, not tracked).

Before reverting any of it, use the [source-only Ubuntu-Max WebRTC rollback
checklist](docs/UBUNTU-MAX-ROLLBACK.md): it separates Pipecat-owned image and
configuration from shared gateways and requires an explicit owner approval gate.

## Historical live status (2026-10-26)

The buffered TTS lifecycle was fixed and the Compose voice path passed a sequential LAN test from Ubuntu-GTX: two spoken replies, disconnect/reconnect, then a third reply. First audible response after input was 2.7–5.9 seconds in this three-turn sample. These results and the matching runtime source hashes describe the 2026-10-26 container only. The [last recorded deployment](https://github.com/matthewhand/pipecat-lan/issues/23#issuecomment-7245165429) is still `0db1c2b`.

The [3 December 2026 source receipt](docs/receipts/ming-owner-gate-20261203.json) records a historical offline snapshot: **526 passed / 0 failed / 0 skipped** Python tests and **4 Node browser lifecycle cases**. These counts describe the source tested at the time and are not evidence of physical voice acceptance. To verify the current checkout, run the [offline suite](#first-run-on-the-development-host).

See the [historical status snapshot](docs/archive/TODO-CURRENT-STATUS.md), [validation and model/timing evidence](docs/archive/VALIDATION-2026-10-26.md), and [operations baseline](docs/archive/OPS-2026-10-25.md). For source layout and verification, see [the contributor guide](AGENTS.md).

The supported first-run browser entry point is [`/local/`](http://127.0.0.1:18186/local/) on the development runner. The Ubuntu-Max LAN service binds `10.0.0.30:8186`; its legacy upstream Playground remains at `/client/`, intentionally unauthenticated HTTP on the trusted LAN by owner request. Tailscale Serve is still disabled pending owner sign-in. Physical browser/phone microphone acceptance remains untested.

## Opt-in ZONOS3 speech

For an isolated profile, set `TTS_MODEL=zonos3_mini`, `TTS_VOICE=american_demo`,
`TTS_INSTRUCTIONS=` and `TTS_HUB_BASE_URL=http://10.0.0.30:18086/v1`.
Use the existing strictly pinned Vulkan instance for that endpoint.

The deployed Mini worker caps each generation at 150 audio tokens. The Pipecat
adapter splits long ZONOS text at word or punctuation boundaries and assembles
resampled audio before playback. For WAVs near the observed cap, it discards the
suspect piece and retries smaller text pieces. The same reply timeout covers
the whole operation. If a piece fails or has no safe split, Pipecat reports a
speech error. It starts playback only after the complete buffered reply is ready.
Long replies can therefore take longer to start.

Stop the isolated profile to roll back. Its settings can also use the original
Qwen3 VoiceDesign model, hub URL and instructions.

## Known limits

- LiteLLM routing groups may send recognized speech to a cloud backend, even though Pipecat connects to a local gateway.
- Qwen3 VoiceDesign input/output format was confirmed by live WAV synthesis.
- WAV hub adapter deliberately rejects non-WAV and oversized responses.
- Pipecat OpenAISTTService is utterance-based; [Whistle streaming STT](docs/proposals/whistle-stt.md) is a future option.
- No ElevenLabs configured; LiteLLM may use configured cloud fallbacks (not automatically zero-cost).
- Multipart transcription via `/v1/audio/transcriptions` is separate from recording submission. Verify support against the installed Hub revision.
- Owner stopped former 7860 (LeapTalk) and 7861 (ROCm Voice Agent) services; neither has been repurposed.
- Primary audio.cpp-hub :18080 now hosts Nemotron 3.5 ASR Q8, instance name nemotron-asr.
- The `tiny` canary uses standalone Faster-Whisper on port 9002; the Ubuntu-Max source profile uses Nemotron ASR on port 18083.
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
avatar session will contend. The raw WebSocket transport now admits one voice
client at a time: a second `hello` gets a `busy` error naming the active client,
and a cooperating caller can reconnect with backoff. Re-`hello` from the admitted
client is idempotent. Synthetic fixture coverage is in
`tests/test_two_client_admission.py`; physical kiosk/browser acceptance is still
a separate exercise.

## Tiny latency canary on Ubuntu-Max

The canary runs from this checkout as Compose project `pipecat-tiny-canary`.
Its loopback WebRTC endpoint is `127.0.0.1:8188`. Both variants share the
Whisper and Qwen3 TTS services. Canary defaults are a 2-second LLM queue
limit, a 12-second admitted LLM deadline and a 96-token reply cap. Queue
time is logged separately.

```sh
# Build the canary from this checkout before starting either route.
docker compose -p pipecat-tiny-canary -f compose.tiny-canary.yaml build pipecat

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

## WebSocket raw-audio transport (thin clients, e.g. Pi Zero W)

A single-core Pi Zero W cannot run WebRTC, so `-t websocket` serves the same
voice pipeline (Silero VAD, Faster-Whisper STT, LiteLLM, Qwen3 TTS) over a plain
WebSocket with headerless PCM. The reference client reads `arecord` output
and can manage an `aplay` player for interruptible playback. Run it as a **separate process on its own port**; the `:8186`
WebRTC/Playground service is unchanged.

```sh
# Host venv (loopback services, LAN-reachable socket):
.venv/bin/python bot.py -t websocket --host 10.0.0.30 --port 8187

# Or from the existing image, with this checkout mounted read-only:
docker run -d --rm --name pipecat-ws --network host --init --user 1000:1000 \
  --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m --cap-drop ALL \
  --security-opt no-new-privileges:true --env-file .env \
  -v "$PWD":/app:ro pipecat-lan:consolidated-20261128 \
  -t websocket --host 10.0.0.30 --port 8187
```

Endpoint: `ws://<host>:<port>/ws-client` (plain `ws://`; the runner banner prints
`wss://` but serves no TLS). Like `:8186`, it is unauthenticated and meant only for
the trusted LAN. The runner's `--ws-auth token` option can require a one-time token
from `POST /start`. Every connection is its own voice session. A disconnect cancels
that session, and reconnecting starts a fresh one with empty conversation context.

### Message contract (protocol 1)

**Binary frames carry audio in both directions.** The audio is headerless signed
16-bit little-endian mono PCM (`s16le`). It has no WAV header, no framing and no
timestamps.

| Direction | Sample rate (env, default) | Notes |
| --- | --- | --- |
| client → server | `RAW_WS_INPUT_SAMPLE_RATE`, 16000 | Any chunk size up to 64 KiB. 20–100 ms (640–3200 bytes at 16 kHz) is typical. Stream continuously, including silence: server-side VAD decides when you stopped talking. A dangling odd byte is carried into the next frame. |
| server → client | `RAW_WS_OUTPUT_SAMPLE_RATE`, 16000 | TTS audio, resampled from the pipeline's 24 kHz and paced at roughly real time in 40 ms chunks. Write it straight to `aplay -f S16_LE -r <rate> -c 1 -t raw`. |

Allowed rates are 8000, 16000, 22050, 24000, 44100 and 48000.

**Text frames** carry one JSON object with a string `type`. Text frames are limited
to 1 MiB, and anything else is ignored.

Client → server:

| `type` | Fields | Server reply |
| --- | --- | --- |
| `hello` | `client` (session identity), optional `sample_rate` | `ready` with `session`, or `busy` error naming the active client |
| `ping` | optional `id` (any JSON value) | `pong` with the same `id` and `server_time`, or `lease_lost` if the admitted lease expired or was replaced |
| `bye` | none required | `bye`, releasing only this connection's admitted slot |
| `image` | `data` (base64 JPEG), optional `mime` (`image/jpeg` by default) | `image_ack` with `bytes` and `seq`, or `invalid_image`. Stores the latest frame for the `look` tool; uploading does not itself request inference. |
| anything else | | `{"type":"error","code":"unknown_type","for":"<type>",...}` |

`ready` describes the audio formats the server expects and sends:

```json
{"type":"ready","protocol":1,
 "input":{"encoding":"s16le","sample_rate":16000,"channels":1},
 "output":{"encoding":"s16le","sample_rate":16000,"channels":1}}
```

Server → client events, sent unprompted:

| `type` | Meaning |
| --- | --- |
| `user_started_speaking` / `user_stopped_speaking` | VAD and turn detection saw speech start or end, one event per change |
| `transcript` | `{"text": "...", "final": true}`, the recognised user utterance. Set `RAW_WS_SEND_TRANSCRIPTS=0` to stop sending it. |
| `bot_started_speaking` / `bot_stopped_speaking` | TTS playback started or finished, server-side |
| `interrupt` | Barge-in. Drop any reply audio you have buffered and not yet played. It is also sent when a new user turn starts. |

### Keepalive and flaky WiFi

- Uvicorn sends WebSocket protocol pings every 20 s and closes the connection if
  no pong arrives within 20 s. A half-open connection, such as one left behind by
  a WiFi drop, is therefore cancelled server-side within about 40 s. A clean close
  or a TCP reset cancels it immediately.
- Send JSON `ping` messages at the `ping_interval_s` advertised in `ready`
  (10 s if absent). They renew the calling connection's raw-WS admission lease
  (`PIPECAT_ADMISSION_TTL_S`, default 300 s); WebSocket
  protocol pings alone do not renew it. Reconnect with backoff and send `hello`
  again after a disconnect. The reference stdin client does this with `--reconnect`,
  also retrying after `busy` or `lease_lost`. The one-shot WAV client fails rather
  than sending audio before `ready`.
- Admission is a raw-WS control handshake for cooperating clients, not
  authentication or a server-side gate on binary audio. It does not apply to WebRTC.
- An opt-in, source-only [header authentication profile](docs/RAW-WS-AUTH.md)
  (#51) adds a header-only Bearer gate before WebSocket acceptance. It is off
  by default, is not enabled in any Compose profile, and does not change the
  unauthenticated trusted-LAN behaviour or activate a TLS route. See the
  [owner approval and rollback checklist](docs/RAW-WS-AUTH.md#owner-approval-and-rollback-checklist)
  before considering activation.
- The [raw-WS capacity decision table](docs/RAW-WS-CAPACITY.md) (#63) records the
  message-size caps and admission lease the service enforces today versus the rate
  limiting, concurrent-session and idle-cleanup decisions a future ingress must make.

### Reference client

`clients/raw_ws_client.py` requires Python 3.9+ and `websockets>=10.0`. On Raspberry Pi OS Bookworm, `sudo apt install python3-websockets` provides version 10.4. Bullseye packages version 8.1. On Bullseye, install `'websockets>=10.0'` in a Python 3.9+ virtual environment and run the client with that environment’s Python.

```sh
# Pi: LifeCam mic -> pipecat-lan -> BTS-06 over BlueALSA, reconnecting forever
arecord -q -D plughw:0,0 -f S16_LE -r 16000 -c 1 -t raw \
  | python3 clients/raw_ws_client.py ws://10.0.0.30:8187/ws-client --stdin --reconnect \
      --speaker-device bluealsa:DEV=00:5A:5A:A6:02:86,PROFILE=a2dp

# One-shot check from any LAN host (16-bit mono WAV at the input rate):
python3 clients/raw_ws_client.py ws://10.0.0.30:8187/ws-client --wav question.wav --out reply.wav --out-wav
```

On each connection, stdin audio is forwarded only after the server sends
`ready`. Managed speaker playback drops buffered PCM on interruption and
reconnect. With `--out -` or a file, PCM already sent to the output cannot
be recalled.

Events go to stderr as JSON lines. A one-shot run ends with a `client_summary`
line giving bytes sent and received, seconds of reply audio, transcripts and
`first_audio_latency_s`, measured from the end of your speech to the first reply
audio.

## Readiness

The Pipecat runner's `GET /status` response and Docker health check retain their existing liveness and transport discovery contracts. Clients evaluating the selected LLM route should query `GET /readiness` separately. Its `llm_backend_metadata` scope reports bounded metadata reachability for explicitly configured targets.

Set `PIPECAT_READINESS_LLM_URLS` to a JSON array of up to four unique literal loopback HTTP API roots with explicit ports, for example `["http://127.0.0.1:19001/v1"]`. The path can be empty, `/` or `/v1`. Missing or invalid configuration returns HTTP 503 `unknown` and opens no connection. Only the configured endpoints receive a `GET` to their `/models` route, with no proxy, redirects, cookies, credentials or model requests.

### Checking a direct model

For an independently verified direct server, set `LLM_DIRECT_LOCAL=1`, supply
one `PIPECAT_READINESS_LLM_URLS` root matching the voice client's
`LITELLM_BASE_URL` including `/v1`, and set `PIPECAT_READINESS_DIRECT_MODEL`
to the same ID as `LITELLM_MODEL`. Use a clean environment without gateway
credentials. Leave the pin unset for gateways. Loopback alone cannot identify
the process serving a port or determine its cost.

HTTP 200 `available` / `direct_model_listed` covers model metadata only.
A missing or duplicate selected ID fails the probe. The result cannot establish
inference, billing, speech quality or physical device acceptance. Existing
profiles without the explicit pin retain the previous 503 behaviour.

### Interpreting operator checks

First match the running image to its source revision. An older image can
answer `/status` while returning 404 for a newer route. Compare the deployed
speech targets with the [health check fixtures](tests/test_deploy_config.py)
before restarting anything. See the [rollback checklist](docs/UBUNTU-MAX-ROLLBACK.md)
for the boundary between this runner and its shared backends.

| Observation | What to do |
| --- | --- |
| `GET /status` responds | Check WebRTC transport support. On Ubuntu-Max the Compose health check also requires both speech services to answer their metadata requests. |
| `GET /v1/voice/pipelines` returns 200 | Match `active` to the pipeline `id`. Compare all three aliases with the intended profile. A 503 means configuration or aliases are unavailable. The Ming owner profile omits this route. |
| `GET /readiness` returns 200 `available` / `direct_model_listed` | The direct endpoint listed the pinned model. Check the voice turn and cost separately. |
| `GET /readiness` returns 503 `unknown` with `missing_targets` or `invalid_targets` | Check the configured metadata roots. No probe ran. |
| 503 `unavailable` / `backend_unavailable` | Check the affected dependency labels for refused connections, timeouts, invalid metadata or a missing or duplicate pinned model. |
| 503 `stale` / `refresh_in_progress` | Wait for the in-flight refresh. Old observations are deliberately omitted. |
| 503 `unknown` / `effective_route_unverified` | Metadata succeeded. Check the gateway route and cost decision in [#55](https://github.com/matthewhand/pipecat-lan/issues/55) before inference. Physical playback and reconnect require [#53](https://github.com/matthewhand/pipecat-lan/issues/53). |

The [catalog fixtures](tests/test_voice_pipelines.py) and [readiness fixtures](tests/test_readiness.py)
exercise these results offline. The [configuration review](docs/receipts/flash-lite-route-review.json)
found `flash-lite` mapped to Gemini 3.5 Flash Lite and no explicit alias, group or
wildcard fallback in the reviewed configuration. Runtime selection and billing
remain unverified. The owner decision is pending.

For unpinned profiles and gateway pools, individual dependencies can be reported `available` after valid metadata. A mixed pool is `unavailable` because its effective routing and fallback policy cannot be inferred from this list. Recovery refreshes individual observations from new metadata. Even an all-available list cannot verify which backend the selected LiteLLM group will use, so these profiles continue to return 503.

Each target has an isolated client, a two-second whole-probe deadline and a 64 KiB identity-encoded response limit. A process-local five-second cache and a single refresh allow concurrent polls without a request storm. A cold poll waits for that bounded batch. During a refresh of expired data, concurrent polls receive `stale` with no old dependency claims. Responses are marked `Cache-Control: no-store`.

This is a source-only contract. Runtime speech, recovered backends and the effective gateway route require separate verification.

### Voice pipeline discovery

`GET /v1/voice/pipelines` lists the configured voice pipeline and marks the active entry. Version 1 publishes the STT, LLM and TTS aliases. It makes no provider requests. Check `GET /status` separately for WebRTC support. The catalog describes configuration; a spoken turn is the end-to-end check. The owner-gated Ming browser profile does not expose discovery.

## Roadmap and handoff

Owner-gated items stay open; none of these entries claim a physical spoken turn. Each linked issue carries scope, acceptance criteria and execution boundaries.

- [ ] **Physical microphone + speaker acceptance for `/local/`** — [#53](https://github.com/matthewhand/pipecat-lan/issues/53), tied to the still-open [#23](https://github.com/matthewhand/pipecat-lan/issues/23). Record source commit/image, real browser and devices, spoken input → transcript, audible reply from the physical speaker, reconnect, and the LAN/rollback decision. Only the owner closes #23.
- [x] **Offline fast STT/TTS benchmark harness** — [#125](https://github.com/matthewhand/pipecat-lan/issues/125). Replays the published `nemotron-asr` and `qwen3-vd` timings from a fixture. It does not measure a live turn, playback, or the LLM route ([#55](https://github.com/matthewhand/pipecat-lan/issues/55)).
- [x] **Reproducible offline browser first-run receipt** — [#56](https://github.com/matthewhand/pipecat-lan/issues/56). The [synthetic receipt](docs/receipts/local-voice-first-run.json) exercises the page with mocked browser APIs in Node. It is separate from the historical Chromium fake-mic screenshot above. Neither verifies physical audio playback or a spoken turn.
- [x] **Refresh README status and add this roadmap** — [#54](https://github.com/matthewhand/pipecat-lan/issues/54). Docs-only: historical counts are dated, the preview caption is labelled synthetic, `/local/` vs `/client/` is clarified, and `docs/DEPLOYMENT-RECEIPT.md` points to the newer receipt.
- [ ] **Confirm LiteLLM group routing and cost before live inference** — [#55](https://github.com/matthewhand/pipecat-lan/issues/55). `docs/LOCAL-MODEL-PROFILE.md` measured `flash-lite` at 1.015–1.067 s (sub-second target missed); a loopback gateway can still route to paid providers. No model call or spend change before owner sign-off.
- [x] **Header authentication for raw-PCM ingress** — [#51](https://github.com/matthewhand/pipecat-lan/issues/51). Source and bounded offline fixtures only: header-only Bearer contract, fail-closed validation, rotation/revocation and redaction, narrow route allowlist, no URL secret, no `/start` bootstrap. Do not activate credentials or expose an authenticated route through deployment.
- [ ] **Ming owner-gated live profile** — [operator checklist](docs/MING_LIVE_20261203.md) and [source receipt](docs/receipts/ming-owner-gate-20261203.json). Source preparation only; runtime acceptance and hardware evidence are separate.

Boundaries for every open item: no live inference, physical microphone or speaker, credential activation, auth changes on a running service, spend-affecting changes, LAN cutover, or restart of shared services without explicit owner approval. Keep the native Ming runtime and native artifacts out of these tasks.
