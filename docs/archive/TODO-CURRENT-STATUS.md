# Current Pipecat status — 2026-10-26

This supersedes earlier source-only, no-inference, failed-LAN-check and pending two-turn statements in historical reports.

- Docker Compose manages Pipecat 1.14.0 at http://10.0.0.30:8186/client/ with compose.yaml plus compose.ubuntu-max.yaml.
- Container is healthy, uses host networking and restart: unless-stopped. Docker starts at boot. Systemd fallback is disabled.
- Buffered Qwen TTS lifecycle fixed; empty/truncated WAVs fail explicitly. Timings and model aliases are logged without transcripts.
- Final offline tests: 72 passed.
- Final Ubuntu-GTX LAN test passed: two sequential spoken replies plus a third after reconnect. First audio after input: 2.901 / 2.661 / 5.853 s.
- Stages: Silero VAD; Faster-Whisper small CPU via whisper-1; LiteLLM tiny with dynamic provider routing; local Qwen3 VoiceDesign qwen3-vd.
- Checked-out runtime source hashes match the running image.
- Local squash integration on main; no Git remote or GitHub PR exists here.
- Tailscale Serve is still disabled pending owner sign-in. Physical browser/phone microphone acceptance remains outstanding.
- Separate Reachy port 8187 was not changed by this fix.
- Evidence and rollback: VALIDATION-2026-10-26.md and archived reports/ (docs/archive/reports/).
