# Pipecat validation — 2026-10-26 (AEDT)

## Delivered fix
The buffered Qwen WAV adapter now opens its Pipecat playback context only after valid audio is ready. Previously the context could expire after three seconds while synthesis was still running. Empty and truncated WAVs now raise explicit errors. Cancellation while waiting for synthesis closes the response and cannot create late audio.

Session logs identify Silero VAD, STT alias, LiteLLM group and TTS model. Timing logs record stage processing and WAV synthesis duration without transcripts or prompts. Buffered TTS uses synthesis/processing duration rather than a misleading queued-playback TTFB/TTFA.

## Verification
- Two new regressions first failed on the old code (premature context creation and silent empty WAV).
- Final offline suite: 72 passed. Includes delayed WAV lifecycle, cancellation, truncated WAV, existing HTTP/format/size guards and mocked LLM context/rate-limit policy.
- Host and container pip checks: no broken requirements. Compose config and Git whitespace checks pass.
- Final container image: sha256:02891913fdfcd4e2bc07c348062b3b54c6e516a07d37cfa059ae5c284db3165c.
- SHA-256 comparison confirms the running container loaded the checked-out runtime source. See the [build receipt](../../reports/build-20261026.json).
- Actual synthetic WebRTC from Ubuntu-GTX 10.0.0.36 to Ubuntu-Max 10.0.0.30:8186: two consecutive spoken replies, disconnect, reconnect, then a third spoken reply. Peer connected and data channel open in both sessions. Final result: passed in 43.196 s.
- First audible response after input finished: 2.901 s, 2.661 s, and 5.853 s. These are three samples, not production P50/P95.
- Final stage processing samples: STT 0.787–0.874 s; LLM 1.132–4.387 s; individual TTS segments 0.406–1.392 s.
- No pipeline ERROR, no-audio context error or traceback in the final container test logs. Expected audio-only transceiver/disconnect warnings remain.
- Synthetic file input was tested; physical microphone/speaker and phone browser acceptance remain untested.

## Models observed
- VAD: Silero.
- STT: Faster-Whisper API alias whisper-1; live health confirms small on CPU.
- LLM: LiteLLM tiny. During the final three-turn test window gateway success traces selected Gemini gemini-3.5-flash-lite twice and gemini-3.1-flash-lite once. Routing remains dynamic; these are not pinned.
- TTS: local audio.cpp-hub qwen3-vd (Qwen3 VoiceDesign).

## Reproduction and operations
Use compose.yaml plus compose.ubuntu-max.yaml. The override uses host networking and binds 10.0.0.30:8186; local model URLs remain host loopback.

Run the explicit opt-in scripts/webrtc_acceptance.py with --url, --fixtures (PCM16 mono synthetic WAVs), --reconnect and --report. No microphone capture, automatic model download or private recording is involved. Fixture WAVs remain outside Git.

Reports include sanitized client results, client package versions, model traces, stage timings and runtime hashes. The first Max report predates final telemetry cleanup; the final GTX report validates the deployed image above.

## Integration and cleanup
This checkout has no Git remote. The fix is integrated into local main with one squash commit; use git log -1 to identify it. The task branch and disposable GTX test environment are removed after preserving reports. The existing disabled systemd unit and named before-buffered-tts Docker image are retained as explicit rollback options, not active managers.

Rollback: stop Compose, retag pipecat-lan:before-buffered-tts-20261026 as pipecat-lan:local, then start Compose again. The fallback systemd unit also remains installed but disabled.

## Remaining external access
Tailscale Serve is still disabled for the tailnet; its admin link requires owner sign-in. LAN access works. HTTPS phone microphone acceptance cannot be claimed until that access step and a physical browser test are completed.
