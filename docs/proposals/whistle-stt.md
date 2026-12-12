# Optional Cactus Whistle STT service (NOT DEPLOYED)

Upstream: https://github.com/cactus-compute/needle
Weights: https://huggingface.co/Cactus-Compute/whistle (Apache-2.0)
Approx 16.9 MB CPU model. Keep separate from Pipecat and from audio.cpp-hub.

Next: pin engine source and model SHA-256, verify Python wheel licence/provenance and CPU ABI,
implement a bounded 16kHz mono WAV OpenAI-compatible /v1/audio/transcriptions
endpoint, add VAD and concurrency limits. Integrate in Pipecat through STT_BASE_URL
after human-audited quality/latency test. Never silently download weights on
first request; pre-provision a verified immutable model file in an isolated directory.
