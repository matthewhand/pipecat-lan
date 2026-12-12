# Raw-PCM ingress capacity decision table (source only)

Status: **offline decision table for [#63](https://github.com/matthewhand/pipecat-lan-private/issues/63);
no listener, no load test and no ingress change is made or authorized by this work.**
This document is a follow-up to the #58 authentication/rollback checklist work, not a
prerequisite for it: #58 decided the optional header-authentication contract, and this
table records what the service enforces today versus what a future ingress must still
decide. Everything below is read from source (`client_admission.py`,
`raw_pcm_serializer.py`, `lan_transport.py`, `raw_ws_control.py`, `vision_tool.py`);
running the offline suite is the only verification described here.

## Enforced by the service today

What the service enforces today, per raw-WS session:

| Limit | Value | Source |
| --- | --- | --- |
| Audio message size | 65536 bytes (64 KiB; 2 s of 16 kHz mono S16LE) | `raw_pcm_serializer.py`: `MAX_AUDIO_MESSAGE_BYTES = 64 * 1024` |
| Text message size | 1 MiB | `raw_pcm_serializer.py`: `MAX_TEXT_MESSAGE_BYTES = 1024 * 1024` |
| Image payload (`image` message) | 700 KiB decoded | `vision_tool.py`: `MAX_IMAGE_BYTES = 700 * 1024` |
| Admission lease TTL | 300 s by default, `PIPECAT_ADMISSION_TTL_S` | `client_admission.py`: `_default_ttl()` falls back to 300.0 |
| Ping interval advertised to clients | 10 s at the default TTL (`min(10.0, ttl / 3)`) | `client_admission.py`: `ping_interval_s`; sent in the `ready` reply by `raw_ws_control.py` |
| Concurrent raw-WS sessions | 1 admitted client per runner process | `lan_transport.py`: module-level `CLIENT_ADMISSION = ClientAdmission()`; a second `hello` gets `busy` |

Behaviour notes matching that table:

- **Handshake.** A client identifies itself with a `hello` message; `client_admission.py`
  admits the first client and returns `busy` (with the active client's identity) to any
  different client. Re-`hello` from the admitted client is idempotent. Admission is a
  cooperative handshake for cooperating clients, not authentication; the optional
  header-authentication profile in [docs/RAW-WS-AUTH.md](RAW-WS-AUTH.md) is default off
  and is not enabled by any Compose profile.
- **Concurrent session.** The single-admission gate above is the whole concurrent-session
  policy today: one active raw-WS client per process, everyone else retries later. It
  does not apply to WebRTC sessions.
- **Idle cleanup.** Only the admitted client's lease expires: `admit`/`touch` compare
  `PIPECAT_ADMISSION_TTL_S` (default 300 s) against the last seen time, renewed by JSON
  `ping` messages (not by WebSocket protocol pings). Expiry is lazy — it is noticed on
  the next admission attempt, not reaped by a background timer. Separately, Uvicorn's
  WebSocket protocol ping (20 s, close after 20 s without pong) cancels half-open
  connections server-side.
- Oversized audio messages are dropped by the serializer (with byte-phase kept); oversized
  or malformed text messages are dropped without a reply. There is no per-client rate
  limit beyond these size caps and the single-admission gate.

## Future ingress duties (not enforced today)

A future ingress in front of `/ws-client` must decide, and this table cannot settle:

| Duty | Question it must answer |
| --- | --- |
| Rate limit | Per-client / per-source message and connection rates, and the response to abuse (close, slow down, reject). Today only message-size caps exist; a fast sender inside the caps is unthrottled. |
| Concurrent session cap | Whether one admitted client per process remains the policy behind an ingress, or a bounded pool with explicit queueing/`busy` semantics. |
| Idle cleanup | Whether idle sessions are proactively reaped at the ingress (in addition to the lazy 300 s lease expiry and protocol-ping timeout above), and what idle means for a client that only sends protocol pings. |
| Handshake authentication | Whether the #58 header profile is activated behind a TLS-terminating owner ingress; the handshake alone (`hello`/`ready`) must never be treated as authentication. |

## Offline verification

`tests/test_ingress_capacity_doc.py` re-reads this table against the source constants it
names (`MAX_AUDIO_MESSAGE_BYTES`, `MAX_TEXT_MESSAGE_BYTES`, `MAX_IMAGE_BYTES`, the
`PIPECAT_ADMISSION_TTL_S` default and the derived ping interval). No listener is opened,
no load test is run and no ingress change is proposed by that test; it only keeps this
document honest about what source actually enforces today.
