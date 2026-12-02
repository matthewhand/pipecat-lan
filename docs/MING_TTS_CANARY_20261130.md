# Ming speech synthesis canary

The manual profile in `compose.ming-tts.candidate.yaml` sends synthetic-testable WAV requests to the native audio.cpp-hub alias `ming3-tts`. The proposed voice path is WebRTC → Nemotron transcription → LiteLLM group `local` → Ming speech synthesis. The profile uses an existing local image and is separate from the default Compose service.

## Network and launch scope

The canary binds its HTTP listener to `127.0.0.1:18126`. Docker host networking gives the process access to other host-reachable sockets, including the existing Pipecat service. Loopback binding limits where the HTTP listener accepts connections. It provides no outbound isolation.

Rendering the file requires a nonempty `PIPECAT_MING_CANARY_LLM_API_KEY`. A synthetic value is sufficient for a configuration check. A real session requires separate approval, a scoped client credential and verification of the gateway group and every fallback. The alias `local` alone establishes neither the provider nor its cost. Before a live test, verify the local image and model identities, available capacity, absence of competing clients, and the intended network access.

## What the offline fixtures cover

The client requests WAV, validates bounded PCM16 and converts the result to 24 kHz mono. The adapter buffers the entire response before playback. The existing timeout is 60 seconds and the response limit is 12 MiB. Synthetic fixtures exercise request construction, PCM output, error handling and closure of the client HTTP response when cancelled.

Live Ming synthesis, playback quality, repeatable turns after reconnect, audible barge-in and cancellation inside the native worker remain unverified. The production profile does not reference this file. For source review, leave the manual service stopped.

The [30 November receipt](verification/ming_tts_canary_20261130.json) identifies the original files and their SHA-256 hashes at private PR head `1a154bf4`. It records 315 tests against its original base. Later revisions expanded the Compose and cancellation checks. The model identity fixture records saved metadata and its size.
