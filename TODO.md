# Forward TODO — Ubuntu-Max Pipecat LAN stack

## Completed on 2026-10-25
- [x] Live inventory: ports 7860 LeapTalk and 7861 ROCm voice-agent; neither modified
- [x] Pinned, isolated Pipecat 1.14.0 venv and browser runner loopback smoke
- [x] Existing LiteLLM, Faster-Whisper, audio.cpp-hub GET readiness checks (HTTP 200)
- [x] Safe WAV TTS adapter, STT and LLM configuration, no cloud fallbacks
- [x] Python offline tests 13/13 and pip check, no inference
- [x] Separate Go audio.cpp-hub multipart patch, 32 MiB upload cap, full offline Go tests pass
- [x] Cactus Whistle stretch research (not installed)

## P0 — Pre-live security / correctness
- [ ] Resolve exact LiteLLM model route to a locally hosted backend; verify auth and no paid failover by config audit.
- [ ] Verify backend schema and TTS voice requirements without inference; choose Breeze or Qwen3.
- [ ] Review vulnerability surface: hub CORS "*" and /api management endpoints; isolate browser UI from these.
- [ ] Configure minimal privileges, outbound firewall policy, HTTPS origin and WebRTC UDP reachability.
- [ ] Perform independent source/security review, check lock/provenance, collect rollback and disk reserve.
- [ ] Confirm protected concurrent jobs and choose explicit operator approval for controlled live testing.

## P1 — Bounded end-to-end local validation
- [ ] Configure protected local-only .env (never commit or print secret); select a verified LiteLLM LAN backend.
- [ ] Authorize a single bounded synthetic STT request with local Faster-Whisper and a bounded TTS request to hub.
- [ ] Validate WAV return, sample rate, VAD, first speech, chat completion, interruption latency.
- [ ] Test browser microphone over trusted HTTPS with identity-aware access and fail-closed binding.
- [ ] Start only an isolated, resource-capped demo with rollback and stop procedure; verify from second LAN device.

## P1b — Primary hub ASR model loaded (2026-10-25)
- [x] Unloaded `breeze` and retained original GGUF + protected rollback metadata.
- [x] Installed official Nemotron 3.5 ASR Streaming 0.6B Q8 model; SHA-256 verified.
- [x] `nemotron-asr` on :18080 READY, `qwen3-vd` TTS :18081 remains READY.
- [ ] Actual short rights-clear transcription inference and correctness/latency test.
- [ ] Deploy audited multipart proxy patch or add narrowly scoped native ASR adapter before routing Pipecat STT through :18080.

## P2 — Hub ASR proxy integration
- [ ] Full independent static security review of commit in isolated clone.
- [ ] Build/download nothing in canonical repo until separately approved.
- [ ] Register a real audio.cpp-compatible ASR backend or design explicit allowlisted external STT bridge.
- [ ] Add fictional negative integration tests: multipart forwarding, invalid names, 32MiB cap, lost upstream.
- [ ] Benchmark against existing Faster-Whisper before production merge.

## P3 — Cactus Whistle (stretch)
- [ ] Pin needle source and whistle.cact model SHA-256/licence.
- [ ] Build isolated, CPU-capped STT microservice (16kHz WAV, 1 active request, timed size cap).
- [ ] Prove zero network fetch at inference; API POST /v1/audio/transcriptions + /health.
- [ ] Measure WER/latency on rights-clear English/Australian speech, compare to Faster-Whisper.
- [ ] Add as a selectable endpoint, not automatic cloud failover.

## P3b — Multi-speaker diarization (deferred)
- [ ] Deferred diarization: reuse preserved ROCm Voice-Agent, test two+ speakers and overlapping turns AFTER a single-speaker reference architecture works; distinguish speaker diarization vs multi-channel capture.

## P4 — Unreal demos
- [ ] Official Pipecat Unreal demo: Unreal 5.8, C++ client, WebSocket local bot, functional world control.
- [ ] Unreal Room: Windows ray tracing host, three audio channels, character hearing and scheduler,
      replace Deepgram/Cartesia/Jev/Daily cloud assumptions with local equivalents.
- [ ] No Unreal build or asset download before separate resource/licensing/authorization gate.

## Rollback / boundaries
- Prototype path: ~/dev/pipecat-lan-private; remove only after separately approved (not running as a service).
- Hub source-only clone: ~/dev/audio-cpp-hub-transcriptions-private; canonical remains ~/audio.cpp-hub.
- Neither production containers nor listener ports 7860, 7861, 18080, 18081, 8000, 9002 changed.
- No ACPX, hosted AI, credentials extracted, paid inference, GitHub pushes, PRs or merges.
