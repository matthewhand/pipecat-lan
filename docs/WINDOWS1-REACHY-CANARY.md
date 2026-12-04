# Windows1 Reachy voice canary

The Windows1 candidate uses this repository’s Pipecat 1.14.0 SmallWebRTC
runner with an explicit, separate loopback configuration. It stages a local
canary. The existing Reachy route stays on Ubuntu-Max until an owner approves
a separate cutover.

## Source and host evidence

Windows1 had uv-managed x64 CPython 3.12.9 on 5 December 2026 AEDT. The
Windows Python launcher listed only 3.10, so select the uv-managed interpreter
explicitly. The inspected 3.12.9 interpreter could import the pip package and
had no Pipecat distribution available. The previous Windows1 readiness checks
found no confirmed voice runner.

The existing Unreal demo checkout had uncommitted work at upstream
`930a0dc`. Its PowerShell launcher starts an Unreal **client** against the
Ubuntu-Max WebRTC `/start` route. Its separate Pipecat 1.12.0 bot implements
Daily and raw WebSocket with Deepgram and Cartesia. Use the private Pipecat
LAN checkout for this canary and preserve the Unreal checkout.

## Offline preparation

1. Use the scoped private checkout and verify its reviewed commit. Keep
   configuration JSON outside the checkout.
2. Write one explicit API root and model for each of `stt`, `llm` and `tts`.
   Each API root must be a literal loopback HTTP URL with an explicit port.
   Inspect the selected servers and any downstream routing before using them.
   An endpoint on loopback can still forward requests to a network provider.
3. Run the default preflight from the checkout with the intended interpreter.

   ```powershell
   $Python = 'absolute path to the selected Python 3.12 interpreter'
   $Plan = Join-Path $HOME 'ReachyWindowsCanary\canary.json'
   & $Python scripts/windows1_canary.py --config $Plan
   ```

The configuration takes this shape. The values below are synthetic and do
not identify installed services. Models that require voice design instructions
need a nonempty `tts.instructions` string. A preset voice can be selected
with `tts.voice`; neither setting is printed by the plan.

```json
{
  "roles": {
    "stt": {"url": "http://127.0.0.1:19001/v1", "model": "fixture-stt"},
    "llm": {"url": "http://127.0.0.1:19002/v1", "model": "fixture-llm"},
    "tts": {"url": "http://127.0.0.1:19003/v1", "model": "fixture-tts"}
  }
}
```

The plan reads local source and configuration only. The repository’s pinned
requirements exclude uvloop on Windows and include the Windows-only
requirements observed in installed package metadata. This is source-level
dependency verification. Verify wheel availability and install the active
pins in a dedicated Windows venv only after approval. A passing package
check does not prove imports, WebRTC negotiation or a spoken turn.

## Owner-approved foreground check and rollback

1. Confirm port 18186 is free on Windows1. Verify the selected Windows
   venv and exact pins, then start the candidate in a dedicated foreground
   console, on `127.0.0.1:18186` only. Set `$Python` to the dedicated venv
   interpreter before either command.

   ```powershell
   & $Python scripts/windows1_canary.py --config $Plan --check-runtime
   & $Python scripts/windows1_canary.py --config $Plan --run-foreground
   ```
2. Request `GET /status` and verify WebRTC is advertised. Readiness can
   query model metadata, so use `GET /readiness` only with approved
   endpoints. Treat successful metadata checks as a separate acceptance
   result from WebRTC negotiation and audio.
3. Open `http://127.0.0.1:18186/local/` on Windows1 and record handshake,
   input, transcription, generated reply, and audible synthesis separately
   for one approved utterance. Stop the canary with Ctrl+C in its own console.
   Check that port 18186 is released.
4. Reachy integration needs a separate authenticated reachability and
   source/cost decision. Save the exact existing Reachy route before any
   approved change. If the canary fails or the owner ends it, restore that
   route, verify the Ubuntu-Max endpoint again and stop only the Windows
   canary process. A loopback-only canary never changes the live Reachy route.

Keep [physical voice acceptance](https://github.com/matthewhand/pipecat-lan-private/issues/23)
open until the actual endpoints, provider path and physical turn are verified.
