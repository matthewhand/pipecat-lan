# Contributing

Thanks for your interest. This repository is maintained as a small,
fixture-tested LAN voice service; the fastest way to contribute well is to
mirror how it is already built and verified.

## Setup

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock.txt
.venv/bin/python -m pytest -q tests
```

- Runtime is Python 3.12 with Pipecat from `requirements.lock.txt`; the
  Dockerfile installs the same lock. Keep the lock, the Dockerfile `COPY`
  list, and `test_deploy_config.py` in agreement when dependencies or
  runtime modules change.
- The offline suite needs Node.js for the browser-contract tests; without
  it those cases skip (the skip is disclosed in the README).
- No `.env` or credentials are needed to run the tests. Never commit
  credentials (see [SECURITY.md](SECURITY.md)).

## Change workflow

1. Work in a separate git worktree on a topic branch based on current
   `main` — do not pile changes onto a shared checkout.
2. Keep changes focused; update `docs/`, `AGENTS.md`, `.env.example`, and
   tests in the same PR when behaviour or configuration changes.
3. Run the full offline suite (`.venv/bin/python -m pytest -q tests`)
   plus `node --test tests/local_voice_client.cjs` when touching
   `clients/local/`. CI runs the same commands; a green local suite is the
   bar for review.
4. Open the PR with the template (Summary, Problem, How it works, Measured
   impact, Test coverage, Risks, Build footprint) and squash-merge.
5. Physical microphone/speaker acceptance (#23) and any credential, auth
   activation, LAN cutover, or spend-affecting change need explicit owner
   approval — fixture-green is not live acceptance.

## Conventions worth knowing

- Synthetic/offline evidence is labelled as such; never present a fixture,
  health probe, or config render as proof of a live spoken turn.
- Historical records stay historical: dated audits and receipts under
  `docs/archive/` describe their moment and are not rewritten.
- New runtime modules must be added to both Dockerfiles' `COPY` lists in
  the same change (enforced by tests).
