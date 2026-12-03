# Raw-PCM ingress header authentication (source only, default off)

Status: **source implementation with offline fixtures; nothing activated.**
The default `-t websocket` endpoint remains unauthenticated on the trusted LAN
as before. No Compose profile, binding, port, firewall rule, certificate,
running container or credential is changed by this work.

## Contract shared with Pi Needle

Select the opt-in profile with `PIPECAT_RAW_WS_AUTH=1` when launching the
repository's `python bot.py -t websocket` entry point. The stock Pipecat runner
does not install this gate. The supported WebSocket handshake and HTTP probes
require one `Authorization: Bearer <credential>` header:

- exactly one `Authorization` header, at most 512 bytes, scheme `Bearer`
  case-insensitive, followed by exactly 64 lowercase hexadecimal characters;
- no credential in a query string or URL path, so `/ws-client/<token>` and
  `/ws-client?token=…` are always denied;
- comparison with `hmac.compare_digest`; missing, duplicate, malformed,
  oversized and wrong values receive a fixed generic denial with no echo;
- the header is stripped before the pinned runner sees the request, so the
  owner credential is never treated as the runner's one-use session token.
  `--ws-auth token` / `PIPECAT_WEBSOCKET_AUTH=token` is rejected at startup;
  `/start` is not an unauthenticated credential bootstrap.

Authorization happens in a pure ASGI gate installed outside FastAPI, before
WebSocket acceptance, pipeline creation, media deserialization or any provider
call. The allowlist is WebSocket `/ws-client` and HTTP `GET` on `/status` and
`/readiness`, all without query strings. Existing unauthenticated health probes
are not compatible with this opt-in profile. Every other
route, including `/start`, `/api/offer`, `/client/`, `/v1/voice/pipelines`,
Daily, telephony, file upload/download and all other WebSockets, is denied.

## Credential material

`PIPECAT_RAW_WS_GATE_FILE` must name an absolute, non-symlink regular file,
owned by the service UID, mode `0600`, containing exactly 64 lowercase hex
characters with at most one final newline. The owner generates and holds it
outside Git; no value is committed, logged, returned or placed in a fixture.
`docs/receipts/raw_ws_auth_20261203.json` records only hashes of source files.

With the flag on, a missing, unreadable, wrongly owned, wrongly permissioned
or malformed file is a startup error. There is no fallback to open access.
The gate cannot be combined with `PIPECAT_MING_LIVE=1`; Ming keeps its
WebRTC-only allowlist unchanged and never accepts raw WebSockets.

Rotation: generate a new file value, update the owner-managed secret mount and
restart the service. Revocation: replace or remove the file while the flag is
on — the service fails closed on the next start rather than reverting to
unauthenticated access. A leaked value is rotated, not repaired in code.

## Transport boundary

The credential is only meaningful behind owner-managed TLS. Deployment must
provide a trusted WSS reverse proxy with certificate and hostname verification
by the client, and restrict direct access to the backend listener. This
repository does not terminate TLS, bind a new port or claim that such an
ingress exists. Source configuration alone does not establish an authenticated
or encrypted route.

Protocol 1 framing, sample rates, size limits, `hello`/`ready` admission,
`ping`/`pong`, `bye`, interruption and reconnect behaviour are unchanged.
This profile does not close #23: physical microphone/speaker acceptance and
LAN binding/cutover remain owner-gated.

## Offline verification

`tests/test_raw_ws_auth.py` uses a fake 64-hex credential and fake ASGI scopes.
It covers fail-closed settings, duplicate/malformed/oversized headers, URL and
path credentials, denial before an inner app runs, header stripping, the
unchanged protocol-1 handshake, the HTTP allowlist, runner argument validation,
one-time installation, and the actual pinned runner route ordering. The runner
integration subprocess patches `uvicorn.run`; it starts no service, opens no
socket, makes no model call and uses no real credential.

See the [source receipt](receipts/raw_ws_auth_20261203.json) for exact commands
and results. Residual owner activation items are recorded there, not here.
