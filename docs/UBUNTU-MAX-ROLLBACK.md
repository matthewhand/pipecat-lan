# Ubuntu-Max WebRTC rollback checklist (source only)

This is an offline planning document for [#65](https://github.com/matthewhand/pipecat-lan-private/issues/65). It records how to identify the Pipecat-owned image and configuration, what a rollback of that state may touch, and what must never be touched as part of it. Nothing here authorizes stopping, restarting, redeploying or inspecting any running service. Every verification step below is source-only: read files, compare recorded identities, run offline tests. No Compose command against the live project, no `docker` inspection of the running container, no gateway probe and no model call belongs in this checklist.

## Ownership boundary

The Ubuntu-Max WebRTC deployment is one Compose service defined by exactly these Pipecat-owned files:

| Artifact | Source of truth | Notes |
| --- | --- | --- |
| Image `pipecat-lan:consolidated-20261128` | `compose.yaml` (`image:`), built from this repository's `Dockerfile`, `requirements.lock.txt` and the runtime module `COPY` list | The tag is a local build, not a registry pull. Do not assume it matches any commit after its capture date. |
| Service definition | `compose.yaml` (merge base) + `compose.ubuntu-max.yaml` (override: host networking, `10.0.0.30:8186`, voice routes) | The override selects `nemotron-asr`, `flash-lite` via the local LiteLLM gateway, and `qwen3-vd`. A loopback address does not prove a local or free backend. |
| Runtime configuration | `.env` in `/mnt/data/active-projects/pipecat-lan-private` | Ignored by Git (`rollback/` likewise) and never committed. Its recorded shape is `.env.example`; treat the live file as owner-managed state, not repository content. |
| Fallback launcher (disabled) | `deploy/pipecat-lan.service` | Retained for rollback only; systemd user unit is disabled while Compose manages the service. Enabling it is a deployment decision with its own approval. |

Everything else on Ubuntu-Max is **not** Pipecat-owned: the LiteLLM gateway (:8000), audio.cpp-hub STT/TTS aliases (:18083, :18081) and other model services, Faster-Whisper (:9002), and any other workload. A Pipecat rollback reverts only the first group. Never stop, restart, reconfigure or "recover" a shared gateway or model service just to undo a Pipecat change; if a shared service is unhealthy, that is a separate incident with its own owner decision.

## Distinguish reverting Pipecat state from touching shared gateways

Before any rollback action, classify the suspected cause:

1. **Pipecat-owned regression** (bad image tag, bad override values, broken `.env` value, bad source revision). The revert is local to this repository and its ignored runtime files. Shared services stay running and untouched.
2. **Shared gateway or model-service change** (LiteLLM route membership, a hub alias swap such as the historical Breeze → `nemotron-asr` move, a port or binding change). This is outside Pipecat rollback scope. Record it, notify the owner, and do not attempt recovery from this checkout: the canonical audio.cpp-hub deployment and LiteLLM configuration are owned elsewhere (see the change gates in [docs/archive/TODO.md](archive/TODO.md)).
3. **Ambiguous** (the service fails but ownership of the cause is unclear). Treat as no-go: leave the running state alone, gather read-only evidence, and escalate to the owner approval gate below instead of guessing.

Classify historical artifacts individually. The 25 October Breeze model swap changed a shared Hub and falls under rule 2. The November cutover script remains under rule 3 until its exact contents and effects are reviewed. A retag of the Pipecat image can fall under rule 1 once the immutable image ID and deployment record agree. A tag alone cannot identify the previous image. None of these examples authorizes a rollback.

## Source-only verification checklist

Run these before proposing any rollback target, and after selecting one. All steps read state or run offline tests; this checklist does not restart a service, open a model route or change deployed configuration.

- [ ] **Record the intended revert point from Git.** In `/mnt/data/active-projects/pipecat-lan-private`, note `git log -1 --format='%H %s'` on the commit currently believed to be good, and confirm it against the last recorded deployment (`0db1c2b`, see [README](../README.md#historical-live-status-2026-10-26)). Do not fetch, pull or rebase while assessing; reading history is read-only.
- [ ] **Verify the image pin in source.** Pair the recorded image ID or digest with the build revision and the hashes of the Compose inputs. If that receipt is missing, record the gap before selecting a rollback target. Read `image:` in `compose.yaml` at the selected revision and compare it with that receipt. The current source tag is `pipecat-lan:consolidated-20261128`. Confirm nothing else in tracked files retags or replaces that image (`grep -rn 'docker image tag\|docker pull' README.md compose*.yaml deploy/`).
- [ ] **Diff the override against its fixture-tested expectations.** `tests/test_deploy_config.py` pins the Ubuntu-Max voice routes and host/port defaults. If the rollback target predates a fix, expect deliberate diffs; record which pinned values would change (`LITELLM_MODEL`, `STT_*`, `TTS_*`, `PIPECAT_HOST/PORT`) instead of silently accepting them.
- [ ] **Compare configuration shape, not live values.** Diff `.env.example` against the rollback target's tracked defaults in `config.py`. The live `.env` is owner-managed and uncommitted: check that every key it would need still exists at the target revision (`git show <rev>:.env.example`, `git show <rev>:config.py`), without printing or copying secret values from the live file.
- [ ] **Check the runtime module list.** The `Dockerfile` `COPY` line and `requirements.lock.txt` must be consistent at the target revision (`tests/test_deploy_config.py::test_dockerfile_copies_every_runtime_module` covers the current one). A rollback to a commit missing a runtime module would produce an image that fails at import time; verify from source before any rebuild is even discussed.
- [ ] **Run the offline suite at the target revision in a separate worktree.** Per [AGENTS.md](../AGENTS.md): fresh `python3.12` venv, `pip install -r requirements.lock.txt`, `.venv/bin/python -m pytest -q tests`. Tests use offline fixtures; no `.env`, credentials or services are involved. Record the pass/fail counts with their date and revision.
- [ ] **Render the Compose structure without deploying.** In a disposable worktree at the target revision, with an empty `.env`: `docker compose -f compose.yaml -f compose.ubuntu-max.yaml config --quiet`. This validates merge syntax only. It is not proof of a healthy service, and it must run against the disposable copy, never the live project directory.
- [ ] **Record the rollback decision.** Write down: target revision, image tag, `.env` keys expected to change, offline test results, and the classification from the ownership boundary above. Keep it with the other evidence; record physical acceptance outcomes separately under [owner acceptance (#23)](https://github.com/matthewhand/pipecat-lan-private/issues/23).

A passing checklist proves only that the target state is internally consistent as source. It does not verify a live spoken turn, gateway routing or cost.

## Owner approval gate

Executing any part of a rollback — stopping the container, recreating it from a different image tag, restoring an old Compose file, editing `.env`, retagging images, enabling the systemd fallback, or rebuilding — requires explicit owner approval recorded before the action, with results recorded after it under [owner acceptance (#23)](https://github.com/matthewhand/pipecat-lan-private/issues/23).

- [ ] Owner approves the specific target: revision, image tag and configuration diff, as classified above.
- [ ] Approval explicitly limits scope to Pipecat-owned artifacts; shared gateways and model services are named as untouched.
- [ ] The approval covers one action at a time (no "and also restart the hub if needed").
- [ ] Post-action verification is source-only plus owner-performed acceptance; no checklist item above may be upgraded into a live probe without separate authorization.

If approval is missing or the cause classification is ambiguous, leave the service exactly as it is and report. An unrolled-back bad state with a recorded plan is recoverable; an unapproved rollback of shared infrastructure is not.
