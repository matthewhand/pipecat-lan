# Architecture

This service is a single Pipecat runner that turns microphone audio into a
spoken reply: speech recognition, a configurable LLM gateway, and speech
synthesis, over WebRTC for browsers or a raw-PCM WebSocket for thin clients.
This document is the module map — what runs where, what is operator tooling,
and what is experiment. For setup and operation see the
[README](../README.md); for the security posture see
[SECURITY.md](../SECURITY.md).

## Entrypoints

- `bot.py` — the only production entrypoint (`python bot.py -t webrtc` or
  `-t websocket`). It assembles config, services, transport, and processors;
  it contains almost no business logic itself.
- `clients/local/` — the browser page (`index.html`, `voice.js`, `voice.css`)
  served at `/local/` in WebRTC mode, plus the opt-in recording checkbox.
- `clients/raw_ws_client.py` — reference raw-PCM client for constrained
  hardware (e.g. Raspberry Pi). Standalone script, not shipped in the image.

## Runtime boundary (what the image contains)

The deployed set is exactly the `COPY` list in `Dockerfile` (mirrored by
`Dockerfile.ming-offline` for the offline-derived variant) plus
`clients/local/`. `tests/test_deploy_config.py` fails CI if the list drifts,
so the boundary below is enforced, not aspirational:

| Module | Role |
| --- | --- |
| `config.py` | Fail-closed settings: LAN-only URLs, model slugs, bounded env parsing |
| `lan_transport.py` | Transport selection (SmallWebRTC / FastAPI WebSocket) |
| `client_admission.py` | Cooperative single-lease admission for raw-WS clients |
| `raw_pcm_serializer.py` | Raw-PCM framing and message-size caps |
| `raw_ws_control.py` | Raw-WS `hello`/`ready`/`ping` control processor |
| `raw_ws_auth.py` | Opt-in header-authentication gate (off by default) |
| `local_clients.py` | Local STT client implementations |
| `hub_tts.py` | Hub TTS service client |
| `ming_phrase_stream.py` | Ming phrase-stream parser (owner-gated profile) |
| `client_tools.py` | Client tool schemas and bounded tool execution |
| `voice_policy.py` | Turn policy: guarded LLM service, cooldowns, context bounds |
| `voice_pipelines.py` | `/v1/voice/pipelines` catalog (aliases only, no credentials) |
| `voice_telemetry.py` | Turn timing log lines (no transcript content) |
| `vision_tool.py` | Vision tool call with decoded-payload cap |
| `owner_access.py` | Owner-gate settings, live log sanitization, env preparation |
| `readiness.py` | Readiness/install helpers for gateway, STT, and TTS routes |
| `healthcheck.py` | GET-only container health probes (shared by both Compose profiles) |
| `recording_job.py` | Opt-in consented session-recording handoff to a loopback hub |

## Operator CLIs (not in the image)

Run from a checkout with the locked venv; none of these run in production:

- `tools/doctor.py` — credential-free GET status checks for gateway/STT/TTS endpoints.
- `tools/p0_preflight.py` — model-role and gateway-configuration inspection report.
- `tools/local_latency_benchmark.py` — loopback latency measurement (historical
  timings in [LOCAL-MODEL-PROFILE.md](LOCAL-MODEL-PROFILE.md)).
- `tools/fast_stt_tts_benchmark.py` — offline replay of checked-in STT/TTS
  timings ([#125](https://github.com/matthewhand/pipecat-lan/issues/125)).
  It does not call services or measure the LLM stage.
- `tools/deployment_receipt.py` — deployment-receipt generation helpers
  (see [DEPLOYMENT-RECEIPT.md](DEPLOYMENT-RECEIPT.md)).
- `scripts/` — `local_voice_receipt.cjs` (byte-identical synthetic receipt
  regeneration), `webrtc_acceptance.py`, `windows1_canary.py`.

## Deployment variants

- `compose.yaml` — base service (image, hardening, healthcheck).
- `compose.ubuntu-max.yaml` — Ubuntu-Max override: local model aliases,
  host networking, LAN bind. The compose merge is the production shape;
  neither file alone is the whole configuration.
- `compose.tiny-canary.yaml` — separate latency-canary experiment with its
  own image build.
- `compose.ming-live.yaml`, `compose.ming-tts.candidate.yaml` — owner-gated
  Ming profile experiments (source preparation, not evidence of deployment).
- `Dockerfile.ming-offline` — offline-derived recipe over an
  operator-supplied, pre-verified base image.
- `integrations/ming/native/` — audio.cpp C++ patch and its receipts for the
  Ming candidate; third-party licence noted in `LICENSE.audio-cpp`.

Dated evidence lives under `docs/archive/` (including `docs/archive/reports/`
acceptance/build artifacts from 2026-10-26/11-01). Archive documents describe
their moment and are not current-state truth.

## Data path

```text
browser / thin client
  ├─ WebRTC:  SmallWebRTC transport ─► bot.py pipeline assembly
  └─ raw WS:  lan_transport ─► serializer ─► control/admission ─► pipeline
                                                        │
              microphone ─► STT (local/hub) ─► LLM gateway alias (config.py)
                                                        │
              reply text ─► TTS (hub / Ming phrase stream) ─► transport ─► speaker
```

Cross-cutting pieces sit beside the pipeline rather than inside turns:
`owner_access` sanitizes live-profile logs to metric lines only;
`recording_job` captures consented mono microphone audio and hands it to a
loopback hub only at teardown, never during a turn; `readiness` and
`healthcheck` are GET-only probes that never print credentials.

## Why a flat layout

The repository is one deployable script-package, not a library: modules sit
at the root so the Docker `COPY` list, the locked venv, and
`python bot.py` all resolve without packaging machinery. The layout is kept
honest by tests (deploy-config COPY parity, doc↔constant pinning, entrypoint
route probes) rather than by directory structure. Sizes stay small
(≤ ~360 lines per module); `bot.py` deliberately performs live-environment
preparation before config imports read process env — moving that code
changes startup semantics for the live profile, so it is documented here
instead of refactored casually.

## Invariants

- Voice-model concurrency in this process is 1, not configurable.
- Default profile is unauthenticated trusted-LAN (see SECURITY.md); header
  auth is opt-in and off in every Compose profile.
- A local gateway address never proves local/free inference.
- Offline fixtures prove contracts, not live spoken turns; physical
  acceptance remains the owner-gated issue #23.
