# Security policy

## Threat model (read this first)

This service is designed for a **trusted LAN / loopback deployment**:

- The default profile has **no authentication**. Anyone who can reach the
  WebRTC port or the raw-PCM WebSocket can talk to the assistant. Do not
  expose it to untrusted networks.
- An opt-in header-authentication profile exists for the raw-WS transport
  ([docs/RAW-WS-AUTH.md](docs/RAW-WS-AUTH.md)); it is **off by default**, is
  not enabled by any Compose profile, and does not turn the service into an
  internet-facing one. TLS termination and network policy remain the
  deployer's responsibility.
- Model backends are reached through locally addressed gateways, but a local
  gateway does **not** guarantee local or free inference — a LiteLLM group
  can route to paid cloud providers. Review routing and cost before running
  live inference.
- Credentials belong only in the owner's untracked `.env` (mode `0600`).
  Never commit them, paste them into issues, or log them; diagnostics are
  designed to be credential-free (status codes and model ids only).

## Reporting a vulnerability

Please report suspected vulnerabilities **privately** via GitHub's
"Report a vulnerability" advisory flow for this repository (Security tab),
or open an issue containing only a non-sensitive summary and ask for a
private channel. Do not include live credentials, audio, or transcripts in
any report. Expect an acknowledgement from the maintainer; fixes land via
pull request with offline tests, per [CONTRIBUTING.md](CONTRIBUTING.md).
