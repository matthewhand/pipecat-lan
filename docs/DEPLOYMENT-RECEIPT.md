# Pipecat deployment receipt

Recorded evidence: 2026-10-26. Consolidated from local records only;
no live probes, model calls, credentials or speech content are used.
Physical acceptance remains a separate exercise.

This is a historical snapshot. For newer source verification see the
[3 December owner-gate receipt](receipts/ming-owner-gate-20261203.json):
526 offline Python tests and 4 Node browser lifecycle cases, source
verification only. It records no deployment and no physical spoken turn.

## Source identity
- State: drift
- Compared fields: source_commit, image_id, loaded_source_matches
- Differences: source_commit

## Effective local model aliases
- State: match
- stt: whisper-1
- llm: tiny
- tts: qwen3-vd

## Liveness versus backend readiness
- Liveness: healthy
- Readiness: unknown (llm_backend_metadata)
- Reason: effective_route_unverified
- Speech-ready claim: false

Evidence boundary: backend metadata reachability cannot verify the effective
gateway route, fallback policy or speech readiness.

## Recorded evidence and interpretation

- Image identity and loaded-source check: [build receipt](archive/reports/build-20261026.json)
  (`sha256:02891913fdfcd4e2bc07c348062b3b54c6e516a07d37cfa059ae5c284db3165c`,
  `loaded_source_matches: true`, health `healthy`).
- Alias set: `config.py` defaults and `TODO-CURRENT-STATUS.md` (2026-10-26):
  Faster-Whisper `whisper-1`, LiteLLM group `tiny`, Qwen3 VoiceDesign `qwen3-vd`.
- Liveness and readiness separation: `readiness.py` and PR #3. `/status` stays a
  liveness/transport-discovery contract; `/readiness` returns metadata reachability
  only and never asserts a routed or speech-ready backend.
- The source identity is marked `drift` because the recorded image evidence predates
  the current source commit (`5cad79f`). The image digest above must not be presented
  as evidence for code committed after the 2026-10-26 capture.
- Alias names matching expected values does not prove the effective provider route.
  Recorded provider traces show LiteLLM selecting remote groups; on-device routing
  remains unverified. No new probe or call was made to check it here.
- Explicit drift, partial and unknown states are fixture-tested in
  `tests/test_deployment_receipt.py`; generation helpers live in
  `tools/deployment_receipt.py`. No service, container or running route was changed.
