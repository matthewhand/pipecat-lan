# LAN auth design — opt-in shared token (design only, nothing enabled)

Status: **design only; nothing enabled live.** This document records a proposed
design for owner review. No authentication code is added, no environment flag is
set, and the running `pipecat-lan` service on `10.0.0.30:8186` is unchanged.

## Purpose

One shared token per LAN deployment, used only when the owner explicitly opts
in. It protects WebRTC signalling (`/api/offer`, `/start`) and the raw-WS
client endpoint (`/ws-client`) from unsolicited LAN clients. It is not a
multi-user identity system and does not replace TLS.

## Default and opt-in

- `PIPECAT_LAN_AUTH=0` — **default off**: current unauthenticated trusted-LAN
  behaviour, no token required, no code path enabled.
- `PIPECAT_LAN_AUTH=1` — opt-in only after owner approval; then
  `PIPECAT_LAN_TOKEN` must be supplied from the environment. Missing or empty
  token with auth on fails closed at startup (service does not serve clients).
- The token is generated and held by the owner **outside** this repo; it is
  **never committed**, logged, echoed in errors, or included in fixtures.

## Enforcement (design)

- Compare the presented token with `hmac.compare_digest` (constant time).
- Accept the token only in an `Authorization: Bearer <token>` header; never in
  a URL query string, because URLs leak into logs and browser history.
- On failure return 401 with a fixed JSON error body; never include the token,
  a transcript, model output, or provider details in the response or logs.
- No cookies and no inherited proxy credentials; reuse the existing
  `trust_env=False` posture for dependency calls.

## Transport and scope

- The token is meaningful only over a trusted LAN or an owner-managed HTTPS
  reverse proxy. This repo does not terminate TLS or bind new ports.
- The single container and its `10.0.0.30:8186` smallwebrtc binding stay as-is.
  No LAN binding, firewall or cutover change is part of this design.

## Rotation, revocation and recovery

- Rotate by generating a new owner-side token, updating the environment, and
  restarting the single service. No repository change is required.
- Revoke by removing the token and returning to `PIPECAT_LAN_AUTH=0`; the
  service resumes the existing trusted-LAN behaviour.
- A lost or leaked token is rotated, not repaired in code.

## Activation gates (owner-only)

Nothing here is enabled until all of the following are satisfied by the owner:

1. Written approval of the shared-token scheme and its distribution method.
2. Completion of the physical real-mic canary (tracked separately).
3. An explicit decision on LAN binding/cutover (tracked separately).
4. Confirmation that token handling complies with the site's secret policy.

Out of scope: physical microphone acceptance, LAN binding/cutover, and any
credential values in this repository.
