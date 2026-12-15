# Local model profile — ubuntu-max (issue #8)

Measured 2026-11-28 with `tools/local_latency_benchmark.py` using loopback services and
synthetic fixture speech only. No user audio, microphone, credentials or LAN
binding was used; LLM calls targeted LiteLLM on loopback, which does not rule out remote routing. These are historical timings. The current benchmark validates full WAV audio and reports estimated pipeline latency; it does not measure playback or directly reproduce the prior TTS timing. To see the required synthetic WAV input without making model calls, run `python tools/local_latency_benchmark.py --help`. `tools/fast_stt_tts_benchmark.py` replays the published STT and TTS medians from `tests/fixtures/fast_stt_tts_budget.json` and does not call those services, measure playback, or include the LLM stage.

## Choice

| Role | Model | Endpoint | Median first result | Accuracy |
| --- | --- | --- | ---: | --- |
| STT | `nemotron-asr` | `http://127.0.0.1:18083/v1` | 0.046 s | 4/4 synthetic phrase |
| LLM | `flash-lite` (owner decision 2026-11-28) | `http://127.0.0.1:8000/v1` | 0.608–0.719 s first token | fastest available; configurable via env |
| TTS | `qwen3-vd` | `http://127.0.0.1:18081/v1` | 0.262 s | 4/4 valid WAV |

Rejected alternatives: `bonsai` LLM (3.408 s first token, 3.734 s total in the
same run), `small` STT (1.217 s), `zonos3_mini` TTS (0.320 s), `breeze` TTS
(0.800 s), `moss-ttsd` TTS (3.220 s), and `zonos3` at 29573 (produced speech
that the STT gate could not recognise).

## End-to-end short reply

Owner target: under 1 s from end of speech to first reply audio.

With `flash-lite` (two samples, 5 and 8 turns):

- STT: 0.049 s / 0.049 s
- LLM first token: 0.608 s / 0.719 s
- TTS first audio: 0.358 s / 0.299 s
- Total: **1.015 s / 1.067 s — target not met** (marginally over 1 s).

With `bonsai` in the same session: STT 0.048 s, LLM 3.408 s, TTS 0.278 s,
total 3.734 s. `flash-lite` is the best measured config and is kept, as
decided by the owner. STT and TTS are already the fastest accurate options;
the remaining gap is in first-token latency. The model stays configurable via
`LITELLM_MODEL` (code) and `PIPECAT_LLM_MODEL` (deploy override).

## Owner-gated items (not performed)

Physical real-mic canary, any LAN binding/cutover, and LAN credentials/auth
design remain with the owner. This profile changes source defaults only; the
running services were not restarted or repointed here.
