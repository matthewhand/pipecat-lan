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
| Text message size | 1 MiB of characters (`len(str)` cap; multibyte UTF-8 can exceed 1 MiB on the wire) | `raw_pcm_serializer.py`: `MAX_TEXT_MESSAGE_BYTES = 1024 * 1024`, compared against `len(data)` on the decoded string |
| Image payload (`image` message) | 700 KiB decoded | `vision_tool.py`: `MAX_IMAGE_BYTES = 700 * 1024` |
| Admission lease TTL | 300 s by default, `PIPECAT_ADMISSION_TTL_S` | `client_admission.py`: `_default_ttl()` falls back to 300.0 |
| Ping interval advertised to clients | 10 s at the default TTL (`min(10.0, ttl / 3)`) | `client_admission.py`: `ping_interval_s`; sent in the `ready` reply by `raw_ws_control.py` |
| Cooperative admission | 1 active lease per runner process | `lan_transport.py`: module-level `CLIENT_ADMISSION = ClientAdmission()`; a competing connection gets `busy` while the lease is live |

Behaviour notes matching that table:

- **Handshake.** The first `hello` claims a lease. While it is live, a competing
  connection receives `busy` even if it uses the same client name. A repeated
  `hello` renews the lease only for its current client and generation. The
  handshake does not authenticate a client. No tracked Compose profile enables
  [header authentication](RAW-WS-AUTH.md) by default. Check the operator
  configuration before drawing conclusions about a running instance.
- **Concurrent sessions.** One matching client and generation can renew the lease.
  The lease does not limit open WebSocket connections or gate audio. WebRTC
  sessions are separate. Admission alone cannot bound connection count.
- **Idle cleanup.** A JSON `ping` renews only the current unexpired lease.
  A client without a lease can receive `pong` without gaining admission.
  After expiry, `touch` rejects renewal and the next `hello` can claim the
  slot with a new generation.
  There is no periodic lease reaper. WebSocket ping and pong frames are
  transport checks and do not renew this application lease.
- The serializer drops oversized audio messages while preserving byte phase.
  It drops oversized or malformed text without a reply. There is no per-client
  message rate limit or open-connection cap.

## Future ingress duties (not enforced today)

A future ingress in front of `/ws-client` must decide, and this table cannot settle:

| Duty | Question it must answer |
| --- | --- |
| Handshake bursts | Decide how many connection attempts and initial `hello` messages to accept per source and in total during a time window. Define a retry policy before enabling ingress. The lease does not enforce a burst limit. |
| Rate limit | Per-client / per-source message and connection rates, and the response to abuse (close, slow down, reject). Today only message-size caps exist; a fast sender inside the caps is unthrottled. |
| Concurrent session cap | Set a ceiling for open connections, including clients that have yet to send `hello`. Decide separately how to queue or reject clients when a lease is busy. |
| Idle cleanup | Whether idle sessions are proactively reaped at the ingress (in addition to lazy lease expiry), and what idle means for a client that only sends protocol pings. |
| Handshake authentication | Whether the #58 header profile is activated behind a TLS-terminating owner ingress; the handshake alone (`hello`/`ready`) must never be treated as authentication. |

## Offline verification

`tests/test_ingress_capacity_doc.py` re-reads this table against the source constants it
names (`MAX_AUDIO_MESSAGE_BYTES`, `MAX_TEXT_MESSAGE_BYTES`, `MAX_IMAGE_BYTES`, the
`PIPECAT_ADMISSION_TTL_S` default and the derived ping interval). No listener is opened,
no load test is run and no ingress change is proposed by that test; it only keeps this
document honest about what source actually enforces today.
