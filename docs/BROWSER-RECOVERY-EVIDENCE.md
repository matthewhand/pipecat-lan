# Privacy-safe browser voice recovery evidence

Record outcomes for `/local/`, not session contents. This guide does not authorize a live session. The [synthetic first-run receipt](receipts/local-voice-first-run.json) is an example of recording UI states and teardown outcomes. It uses mocked browser APIs; it does not prove audio delivery, audible playback, or recovery in a live browser.

For each check, record `pass`, `fail`, or `not_run`. Include the source revision, browser family and major version (or fixture name), and whether the check was synthetic or an approved live observation. Use these observations rather than copying browser or server diagnostics:

| Check | What to record |
| --- | --- |
| Microphone permission denied | Whether the denial message appeared and the button returned to **Connect**. If permission was later granted, note whether a new attempt reached **Ready to talk**. |
| Autoplay blocked | Whether **Play reply audio** appeared and whether it cleared after selection. A cleared button is a UI result, not proof of audible playback. |
| Disconnect or navigation, then reconnect | Record which action ended the session, whether the microphone-use indicator cleared if visible, and whether a fresh **Connect** reached **Ready to talk**. Do not infer teardown from a successful reconnect alone. |

Use short outcome labels. Do not capture or retain audio, transcripts, device serials, SDP or ICE details, session IDs, URLs with private parameters, or credentials. Do not attach screenshots, network dumps, or raw logs to the issue; report any unobserved step as `not_run`.

This evidence does not replace [physical microphone and speaker acceptance (#53)](https://github.com/matthewhand/pipecat-lan-private/issues/53) or the [Ubuntu-Max service rollback checklist (#65)](https://github.com/matthewhand/pipecat-lan-private/issues/65).
