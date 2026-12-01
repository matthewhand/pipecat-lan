# Working on Pipecat LAN

- The runtime is Python 3.12 with Pipecat 1.14.0. `Dockerfile` installs `requirements.lock.txt`; use the same lock for local regression tests. Keep the lock and the Dockerfile runtime `COPY` list current when dependencies or runtime modules change.
- `compose.yaml` and `compose.ubuntu-max.yaml` define the single Ubuntu-Max WebRTC service. The override selects `nemotron-asr`, `flash-lite` (via local LiteLLM), and `qwen3-vd`. A local gateway does not guarantee local or free inference. `compose.tiny-canary.yaml` is a separate experiment that builds its own image from this checkout.
- Raw PCM WebSocket is an alternate runner mode. Its admission handshake is cooperative, not authentication or an audio gate. [LAN-AUTH-DESIGN.md](docs/LAN-AUTH-DESIGN.md) is a proposal, not implemented authentication.

## Verify without touching the service

```sh
python3.12 -m venv .venv  # or python3.12 -m virtualenv .venv if venv is unavailable
.venv/bin/python -m pip install -r requirements.lock.txt
.venv/bin/python -m pytest -q tests
```

Tests use offline fixtures; no `.env` or credentials are required. To validate the Compose structure, run `docker compose -f compose.yaml -f compose.ubuntu-max.yaml config --quiet` with an empty `.env` in a disposable worktree. To build the image without starting the service, run `docker build .` there; the build downloads dependencies. Do not treat a config render, health probe, or synthetic audio as proof of a live spoken turn.

## Change boundaries

- Use a separate worktree for changes to a shared checkout. Rebase on current `origin/main`, run the offline suite, and squash-merge via PR. Remove only your own temporary worktree and verified merged branches.
- Leave [#23](https://github.com/matthewhand/pipecat-lan-private/issues/23) open for the owner; comment status only. No mic, live hardware, robot/rover motion, LAN cutover, credential/auth activation, or spend-affecting changes without owner approval. Never commit credentials.
- For latency work, compare like-for-like synthetic fixtures using [LOCAL-MODEL-PROFILE.md](docs/LOCAL-MODEL-PROFILE.md). Its measured `flash-lite` samples missed the sub-second target; confirm gateway routing and cost before running inference.
