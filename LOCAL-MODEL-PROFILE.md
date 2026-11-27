# Local model profile — ubuntu-max (issue #8)

Measured 2026-11-28 with `local_latency_benchmark.py` using loopback services and
synthetic fixture speech only. No user audio, microphone, credentials, LAN
binding or cloud inference was used.

## Choice

| Role | Model | Endpoint | Median first result | Accuracy |
| --- | --- | --- | ---: | --- |
| STT | `nemotron-asr` | `http://127.0.0.1:18083/v1` | 0.046 s | 4/4 synthetic phrase |
| LLM | `bonsai` (local `qwen3.8-27b-pi-adapted`) | `http://127.0.0.1:8000/v1` | see caveat | first token highly variable |
| TTS | `qwen3-vd` | `http://127.0.0.1:18081/v1` | 0.262 s | 4/4 valid WAV |

Rejected alternatives: `small` STT (1.217 s), `zonos3_mini` TTS (0.320 s),
`breeze` TTS (0.800 s), `moss-ttsd` TTS (3.220 s), and `zonos3` at 29573
(produced speech that the STT gate could not recognise).

## End-to-end short reply

Owner target: under 1 s from end of speech to first reply audio.

- STT: 0.047 s
- LLM first token: 3.139 s median (best observed in earlier runs: 0.504 s)
- TTS first audio: 0.269 s
- Total: 3.455 s median — **target not met** on this run.

The STT and TTS choices are the fastest accurate local options measured. The
local LLM endpoint is the bottleneck and is unstable under concurrent load
(other local agents share it; one run reported `Model is unloaded.`). Meeting
the <1 s target needs a dedicated, consistently loaded low-latency local LLM
endpoint or an owner-approved relaxation of the target. This is not fixed by
changing STT or TTS models.

## Owner-gated items (not performed)

Physical real-mic canary, any LAN binding/cutover, and LAN credentials/auth
design remain with the owner. This profile changes source defaults only; the
running services were not restarted or repointed here.
