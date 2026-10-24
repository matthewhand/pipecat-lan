# Current Pipecat status — 2026-10-25

This supersedes stale “not serving”, “source-only”, “no inference” and failed-LAN-check statements in historical TODO.md.

- Pipecat 1.14.0 runs in Docker Compose on 10.0.0.30:8186; active files: compose.yaml and compose.ubuntu-max.yaml. Container is healthy, restart policy unless-stopped, Docker enabled.
- Ubuntu-Max overlay uses host networking, not port mapping. It preserves host-loopback model access and routable WebRTC ICE.
- /status and /client/ return 200 locally and from Ubuntu-GTX 10.0.0.36.
- Synthetic WebRTC before migration completed two turns. Compose retest connected and returned audio, but the two-bout verifier detected one; strict two-turn Compose acceptance is pending.
- Stages: Silero VAD; Faster-Whisper small via whisper-1; LiteLLM tiny with dynamic provider routing; local Qwen3 VoiceDesign qwen3-vd TTS.
- Tailscale Serve remains disabled pending owner sign-in; no HTTPS route exists.
- Separate Reachy runner on 8187 was untouched; logs show peer failure and data-channel timeout, no completed response.
- Details and rollback commands: OPS-2026-10-25.md. The systemd fallback is installed but disabled.
