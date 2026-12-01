# Pipecat LAN on Ubuntu-Max — Forward TODO

## Provisional branding decision — 2026-10-25

- [x] Owner selected **Elenxis Parlumen** as the **provisional** product name (philosophical root: Socratic *elenxis*).
- [x] Record the [final trade-mark, domain and implementation approval checklist](../BRAND-CLEARANCE.md).
- [ ] **Brand implementation hold:** do not rename or alter files, repositories, Docker/container/service names, the deployed Pipecat UI, domains, ports or other systems without a new explicit owner approval.
- [ ] Complete formal Australian/international trade-mark and registrar-level domain clearance before public adoption.
- [ ] Continue normal Pipecat engineering under existing technical names; this choice makes **no** inference, deployment or branding-change authorisation.


**Updated:** 2026-10-25 (AEDT)
**Goal:** a proven, locally hosted single-speaker voice reference architecture, followed by switchable STT engines, a secured LAN WebUI, diarization and Unreal integrations.
**Execution policy:** no ACPX, no paid inference, cloud providers may be selected only by the locally hosted LiteLLM gateway, no unsolicited GitHub pushes or merges, and no changes to unrelated containers. A checked item means **verified**, not just code written.

## Latest execution update (2026-10-25 AEDT)

The 2026-10-25 user instruction supersedes earlier source-only/billing holds: paid inference through the unchanged local LiteLLM gateway is approved, using generic model group `tiny`. A bounded synthetic Qwen3 → Faster-Whisper → LiteLLM → Qwen3 spoken-WAV round-trip **passed**; evidence and timings are in [P1-VOICE-ROUNDTRIP-2026-10-25.md](P1-VOICE-ROUNDTRIP-2026-10-25.md).

P2 is **partially verified**: the isolated runner is bound to LAN IP `10.0.0.30:8186`; `/client/` returns 200 on the host; a synthetic WebRTC client completed two voice exchanges, interruption, disconnect, and reconnect. A Windows-side TCP probe failed, and firewall rules require root to inspect/change. Physical browser microphone/speaker testing remains outstanding. Tailscale Serve is approved by the user but disabled at the tailnet level; no Serve route exists. No shared service was changed.

## Status dashboard (live verified 2026-10-25)

| Component | Port | Status | Evidence / caveat |
|---|---:|---|---|
| Pipecat 1.14.0 staged source | 8186 proposed | [x] Source + loopback WebUI smoke | Prototype at `~/dev/pipecat-lan-private`; port 8186 **not presently serving** |
| Faster-Whisper STT | 9002 | [x] Health HTTP 200 | Initial reference STT; transcription inference still untested in this prototype |
| LiteLLM LAN gateway | 8000 | [x] Health checked earlier | Must verify the selected route is **exclusively on-device** before calls |
| audio.cpp Nemotron 3.5 ASR Q8 | 18080 | [x] READY | Hub advertises `nemotron-asr`; no actual transcription validated yet |
| audio.cpp Qwen3 VoiceDesign TTS | 18081 | [x] READY | Hub advertises `qwen3-vd`; exact speech request/PCM-WAV format unverified |
| Hub multipart transcription patch | not deployed | [x] Isolated Go candidate + tests | `~/dev/audio-cpp-hub-transcriptions-private` @ `0dcf262`; canonical hub unchanged |
| LeapTalk | 7860 | [x] Stopped by owner | No intention to restart for Pipecat |
| Old ROCm voice agent | 7861 / 8766 | [x] Stopped by owner | **Other agent owns** migration to 17861 / 18766 |
| Cactus Whistle STT | TBD | [ ] Stretch | Research only; no weights or new service yet |
| Browser-accessible secured LAN Pipecat | 8186 proposed | [ ] Not deployed | HTTPS, authentication, WebRTC/ICE and real microphone testing outstanding |

**Source baselines:** Pipecat prototype current commit before this TODO revision `dd6e8e9`; canonical audio.cpp-hub `8b5dcab`; isolated multipart candidate `0dcf262`. After saving, use `git log -1` for the new TODO commit.
**Baseline tests:** 13/13 Python offline tests, complete audio.cpp-hub patch Go test suite passing, `pip check` clean; SmallWebRTC `/client/` returned 200 on temporary loopback server and was stopped.
**Capacity observation:** root filesystem ~44 GB free at 91% used; cap logs/downloads and avoid duplicate models.

## P0 — Verified source/API contracts; auth approval still outstanding (2026-10-25)

**Audit:** [P0-AUDIT-2026-10-25.md](P0-AUDIT-2026-10-25.md) contains source evidence, exact routing constraints, offline results, blockers and no-go explanation. Re-run `.venv/bin/python p0_preflight.py` before any authorised inference.

- [x] **Owner routing clarification, 2026-10-25:** Pipecat uses a local LiteLLM HTTP gateway, but LiteLLM may forward to **cloud** providers. The former `bonsai-local`-only allowlist is superseded; model/provider choice belongs to LiteLLM.
- [x] Pipecat defaults to generic model-group **`tiny`** and permits valid configurable role slugs from `LITELLM_MODEL`; no underlying model or provider is hard-coded.
- [x] Read-only LiteLLM audit: live `tiny` includes multiple Groq/NVIDIA/Gemini/OpenRouter/Cloudflare members and a `tiny-fallback` group; membership and billing can change independently of Pipecat.
- [ ] **BILLING HOLD:** Independently verify whether all `tiny` and `tiny-fallback` routes are zero-cost for this account; no paid fallback or actual model call authorised during this source-only task.
- [x] Earlier `bonsai-local`-only routing verification is retained in P0-AUDIT as **historical evidence**, not current Pipecat policy.
- [ ] **AUTH HOLD:** verify inbound LiteLLM chat authentication, not merely anonymous GET: no `general_settings.master_key` or live `LITELLM_MASTER_KEY` observed; gateway listens on `0.0.0.0:8000`; `LITELLM_MASTER_KEY_PENDING` is not equivalent. Never fabricate or extract real credentials.
- [x] Read-only Faster-Whisper API contract verified from live OpenAPI and `~/faster-whisper/server.py`: multipart `file`, default model `whisper-1`, optional `language`, JSON `text`; Pipecat's exact default fields covered by mocked test.
- [x] Read-only Qwen3 VoiceDesign `/v1/audio/speech` static contract: `instructions`→engine `instruction`, WAV PCM16 response, optional voice omitted; isolated adapter and sample-rate lifecycle corrected.
- [x] Isolated mocks test malformed/oversized WAV, stereo conversion, 48-to-24 kHz sample conversion, invalid text, HTTP errors, redirects disabled and VoiceDesign instruction required.
- [x] Preserved source SHAs, checked `pip check`, offline regressions, current services, and 44 GiB remaining root space. **35/35 tests pass.** No inference or deployed service changed.
- [ ] Check auth, actual `tiny` pool/fallback pricing and optional DB-stored route overrides; create protected 0600 `.env` with an *authorised* local LiteLLM client credential or explicitly approved loopback test arrangement; do not copy a provider secret.
- [ ] Approve one bounded real STT, LLM, and TTS inference test separately. This source-only P0 request does not authorise it.
- [ ] Before LAN exposure, cap FastAPI Faster-Whisper uploads (current `await file.read()` has no handler size limit); review CORS/browser access, model-management endpoints, identity and WebRTC/HTTPS protection.

**P0 outcome:** Generic `tiny` API and source compatibility GO; first P1 model inference test **NO-GO pending chat authentication, zero-cost fallback verification and explicit bounded test approval**. The auditable P0 script runs only GET requests and does not request inference.

## P0.5 — Bounded voice routing and anti-429 safeguards (2026-10-25)

**Full evidence:** [P0.5-AUDIT-2026-10-25.md](P0.5-AUDIT-2026-10-25.md). This milestone is **source-only GO; P1 live inference still NO-GO**.

- [x] Keep dynamic generic LiteLLM group **`tiny`**; no underlying provider pinned. Defaults are configurable in `.env.example`.
- [x] Bound total voice context to **8192** conservative UTF-8-byte token equivalents, *including* **512** maximum output tokens, an extra 512-token safety reserve, system instructions, message frames and history. Prune old complete turns, retain most recent user message, reject oversized new turns.
- [x] Configure Pipecat 1.14.0 OpenAI LLM service with **streaming where supported** and `max_completion_tokens=512`. Do not promise latency before a live benchmark.
- [x] Require **one active LLM generation per Python process**; reject simultaneous requests without queueing. No distributed concurrency protection or full STT/TTS session lock yet.
- [x] Disable SDK and Pipecat timeout retries; a visible HTTP 429 triggers bounded cooldown and a recoverable fail-closed error without a second client request. **LiteLLM's own upstream retries/fallbacks remain unchanged.**
- [x] Offline regressions pass **67/67**, Python compile checks and `pip check` pass; no live inference, downloads, production writes, ACPX or diarization changes.
- [x] Read-only `tiny` route inventory: **7 primary** + **6 fallback** deployments; dynamic Cloudflare, Gemini, Groq, NVIDIA and OpenRouter members.
- [ ] **COST HOLD:** Prove effective account-level zero-cost guarantees for *all* reachable `tiny` routes/fallbacks before inference. LiteLLM cost metadata and `:free` suffixes are not enough; Cloudflare can charge for overage on paid Workers accounts.
- [ ] **AUTH HOLD:** Determine actual LiteLLM chat POST authentication and approve narrow 0600 client config or supervised loopback-only test. No production access control changes.
- [ ] Obtain explicit approval for exactly one bounded synthetic STT → LLM → TTS test after all gates pass.

**P0.5 outcome:** code controls validated offline. **P1 NO-GO** until billing, auth, and independently approved inference execution gates are cleared.

## P1 — Prove one synthetic single-speaker end-to-end reference turn

- [ ] Prepare a tiny, rights-clear synthetic/recorded 16 kHz mono WAV fixture; do not use private household recordings as test data.
- [ ] After the execution gate, send **one bounded local-only** STT request to Faster-Whisper `:9002`; verify nonempty accurate transcription.
- [ ] Send its text through locally hosted LiteLLM `:8000` as `tiny`; verify actual backend identity, cost/rate-limit guards and reply size.
- [ ] Send bounded response text to Qwen3 TTS `:18081` using the verified request shape; inspect WAV header/audio frames, sample rate and durations.
- [ ] Exercise the isolated PCM conversion/resampler; reject malformed/non-WAV/oversized TTS responses.
- [ ] Record per-stage latency (STT end-to-text, LLM first token/full reply, TTS first playable audio/full clip) and total speech-turn latency. Never log raw audio, tokens or prompts beyond fictional fixtures.
- [ ] Enforce one active test conversation, timeouts, memory/CPU limits and a clear manual stop/rollback.
- [ ] Run negative tests for unavailable local services; **fail closed at Pipecat** without bypassing the gateway. Approved cloud backends are selected by LiteLLM only.

**P1 done when:** one real audio → transcript → local LLM → spoken WAV/PCM exchange completes with reproducible timing; any cloud LLM call must travel through LiteLLM and meet zero-cost approval gates.

## P2 — Working Pipecat reference pipeline (local loopback)

- [ ] Wire real Pipecat 1.14.0 SmallWebRTC transport, Silero VAD, `OpenAISTTService` (Faster-Whisper), `OpenAILLMService` (local LiteLLM), and Qwen3 `HubWavTTSService`.
- [ ] Verify imports and service API lifecycle against the pinned installed Pipecat (prior `--help` and browser smoke passed; real audio has not).
- [ ] Start only at `127.0.0.1:8186`; verify the built-in `/client/` UI, microphone capture and speaker playback in a trusted localhost test.
- [ ] Validate conversation context, silence/VAD segmentation, interruptions (barge-in), cancellation and reconnect without orphan model requests.
- [ ] Test two consecutive turns; report first-audio latency and end-to-end latency.
- [ ] Add concise health/readiness, bounded error messages and logging with privacy controls.

**P2 done when:** a repeatable two-turn localhost speech conversation succeeds using no hosted services.

## P3 — Secure LAN WebUI + repeatable container deployment

- [ ] Prepare isolated Docker Compose with pinned image/dependencies, restricted bind mounts, non-root where feasible, memory/CPU/PID/log limits, no new model downloads at startup and an explicit rollback.
- [ ] Decide authorised HTTPS origin/reverse proxy; browser LAN microphones need a secure context (HTTP alone from another device is insufficient in normal browsers).
- [ ] Confirm WebRTC ICE candidates/UDP and NAT/LAN firewall requirements; do not accidentally expose management interfaces or model secrets to browsers.
- [ ] Add simple touch-friendly UI: Connect, microphone mute, push-to-talk/voice activity, transcript, assistant output, connection state and latency.
- [ ] Add LAN authentication/access control, origin restrictions, rate/concurrency limits, session cleanup and safe log redaction. Keep audio.cpp-hub `/api/*` management endpoints server-side only.
- [ ] Approve and deploy **only the Pipecat demo** on the chosen isolated port (8186 until reviewed); leave 7860/7861 and diarization work alone.
- [ ] Verify from a second authorised LAN device, including mobile, over HTTPS; then document startup, shutdown and recovery.

**P3 done when:** authenticated HTTPS LAN WebUI works on mobile/desktop with microphone, speaker, transcript, interruption and automatic cleanup, with no regression to existing services.

## P4 — Native audio.cpp Nemotron STT (parallel integration, do not block P1)

- [x] Unload Breeze on primary hub :18080; retain GGUF and protected rollback.
- [x] Stage and verify Nemotron 3.5 Streaming 0.6B Q8, SHA-256 `c58b62c1bdd6c5d7b14b08126c5bd16c1289fee6e0d6ac0761dbd3aa6d714935`.
- [x] Start `nemotron-asr` and verify READY on :18080; keep Qwen3 TTS on :18081 READY.
- [ ] Execute one bounded, rights-clear local Nemotron transcription to verify *actual* recognition and measure latency; READY is not enough.
- [ ] Independently security-review the isolated hub multipart patch, including 32 MiB upload cap, duplicate/missing fields, spooling cleanup, traversal/SSRF defence, response propagation and timeout behaviour.
- [ ] Add fictional end-to-end Go tests that validate multipart forwarding and failed upstream, without running ASR.
- [ ] Only after a separate approval, deploy the audited hub patch with backed-up production binary/config, immediate rollback and no changes to the other TTS hub.
- [ ] Use the patched `POST /v1/audio/transcriptions` interface to switch Pipecat STT by configuration from Faster-Whisper to Nemotron.
- [ ] Compare WER, CPU/GPU usage, memory and P50/P95 latency on the same rights-clear WAV fixtures; retain Faster-Whisper as selectable fallback **only if explicitly configured**.

**P4 done when:** audio.cpp's Nemotron serves a working compatible STT endpoint, beats or justifies replacing the reference baseline and can be selected without source edits.

## P5 — Cactus Whistle (CPU STT stretch)

- [ ] Verify upstream implementation, model format, licence, revision and artifact SHA-256; assess CPU/ABI support and source trust.
- [ ] Download only pinned approved ~17 MB Whistle weights to a separate storage location with space/rollback safeguards.
- [ ] Build an isolated CPU-capped service with `/health` and OpenAI-style `/v1/audio/transcriptions` for bounded 16 kHz mono audio.
- [ ] Require authenticated LAN/loopback access, limit duration/request size/concurrency, and prohibit fetches or cloud fallbacks at inference time.
- [ ] Benchmark Australian English, quiet/noisy audio, punctuation, word accuracy, latency and load versus Nemotron and Faster-Whisper.
- [ ] Add Whistle as a configurable STT choice only after it meets quality and latency gates.

**P5 done when:** a fully offline, resource-capped, switchable Whistle STT backend passes the same benchmark and access-control suite.

## P6 — Multi-speaker / diarization (external-agent dependency; deferred)

- [ ] Receive the *other agent's* verified endpoint handoff for `http://10.0.0.30:17861/connect` and WebSocket port `18766`. **These ports are proposals, not yet live or verified in this Pipecat plan.**
- [ ] Do not edit `nemotron-3-diarization` Compose, its environment, or its container while the other agent owns that recovery.
- [ ] Once P2 or P3 is proven, independently verify diarization API contracts and align speaker IDs / timestamps / stream formats.
- [ ] Test two speakers, sequential and overlapping turns using consented rights-clear recordings; distinguish diarization from separate microphone input channels.
- [ ] Add speaker-aware Pipecat turn context only after single-speaker accuracy/latency remains stable.
- [ ] Retain the basic single-speaker profile as a fast fallback.

**P6 done when:** distinct speakers are reliably labelled without breaking interruption, privacy or basic STT.

## P7 — Unreal integrations (after a stable P3)

- [ ] Pin Pipecat Unreal Demo, C++ client and UE 5.8 versions; map WebSocket client to the fully local Pipecat bot.
- [ ] Launch a basic Unreal scene driven by a validated single-speaker voice session; test connection loss and reconnection.
- [ ] Assess Unreal Room's Windows/RTX and licence requirements, multiple audio/character sessions, spatial audio, timing and local replacements for managed services.
- [ ] Add three-character interactions with independent speaker/voice assignment, then consider P6 diarization as appropriate.
- [ ] Keep GPU/CPU memory and cost budgets separate from existing Ubuntu-Max workloads; no speculative Unreal downloads or builds.

**P7 done when:** official demo and then Unreal Room work on a supported UE workstation while Ubuntu-Max hosts only the local backend services.

## Change gates, rollback and source ownership

- **Today/next:** P0 → P1 → P2 → P3 is the critical path. P4 can progress in source-only/test mode in parallel. P5/P6/P7 are deferred.
- **Do not use ACPX**; use direct authorised Terminal and local offline tests.
- **No paid inference**: cloud providers may be selected by the locally hosted LiteLLM gateway. Verify the current `tiny` pool and all fallbacks are within agreed zero-cost boundaries before inference.
- **Protect existing services:** LiteLLM, Faster-Whisper :9002, Nemotron ASR :18080, Qwen3 TTS :18081 and other workloads.
- **Separate agent owns diarization**: do not claim 17861/18766 operational until readback confirms it.
- **Keep canonical audio.cpp-hub checkout unmodified** pending audited patch approval. Only an isolated candidate exists.
- **Breeze rollback:** original GGUF and permission-restricted launch data at `~/dev/pipecat-lan-private/rollback/breeze-20261025.json`; do not restart unless swapping back is explicitly required.
- **Rollback Pipecat:** stop only its isolated process/container, revert its own Compose/config, and restore prior project commit. Never restart shared model gateways just to recover Pipecat.
- **Before any production change:** compare SHA, current service health, concurrent jobs, free disk, network exposure, backups and permission gates; abort on drift.
- **Current record:** `~/ubuntu-max.local/projects/pipecat-lan.md` contains host evidence; update it with observed results at every milestone.
