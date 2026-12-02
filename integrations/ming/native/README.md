# Native Ming source custody

Ming is the speech engine behind this Pipecat profile. The hub sends bounded
phrases, reserves a native request identity and explicitly cancels that identity
when Pipecat abandons a turn. A cancellation acknowledgement means requested;
the model lease remains occupied until native execution actually exits.

This directory preserves the accepted native correction and its deterministic
HTTP harness alongside Pipecat source. It does not duplicate an engine checkout,
model, binary, build tree, speech recording or credential.

## Exact provenance

| Input | Exact identity |
| --- | --- |
| Accepted private candidate | `2829eebecc6b61e132ce4f5bec79bfdccab02c7d` |
| Clean audio.cpp upstream | `082177ecac45f1965929ded33cd81a85c13542f1` |
| `native-lease-v1.patch` SHA-256 | `a1fb3f9fb18af58e70ee35258c671eeecd1de8c929d08ee9619f9cade8524bb7` |
| `dec03_request_cancel_http.cpp` SHA-256 | `e8d447cd3bef145a8d486af1b9348ee35a517c578391666ca3137a0d8d55d17b` |

Both source files were extracted from the accepted Git object, not the candidate's
working tree. Earlier uncommitted peer-disconnect/half-close experiments remain
in their original retained custody and are not inputs to this patch.
`source-receipt.json` lists all sixteen patched-file hashes and the independent
receipt identities. The full original private evidence must remain in the
verified candidate archive; this is a compact index, not permission to discard it.

audio.cpp upstream is Copyright 2026 ShugoAI LLC and licensed under Apache-2.0.
`LICENSE.audio-cpp` is its exact retained license. No root `NOTICE` file existed
at the named upstream commit. The patch visibly records this private integration's
modifications and retains upstream source attribution. Dependencies retain their
own licenses in the existing upstream dependency tree.

## Reproduce without downloading

Use the existing clean upstream commit with its already-installed dependencies.
First verify the patch/test hashes and the upstream commit. Prepare an owned,
disposable **build input directory**, leaving the canonical and cached upstream
source unchanged. Unmodified inputs may be read-only symlinks to the verified
cache; each of the sixteen patch destinations must be a separate regular file.
Check and apply this patch only in that owned build input directory. Compare
every resulting file with `patched_file_sha256` in `source-receipt.json` before
building. Stop if source, dependency closure or the 30 GiB root floor is missing.

With `MING_SOURCE` identifying that verified patched input directory and
`MING_BUILD` an owned build output directory, the retained CPU build used:

```sh
cmake -S "$MING_SOURCE" -B "$MING_BUILD" -G Ninja \
  -DCMAKE_BUILD_TYPE=Release -DAUDIOCPP_VERSION=ming-private-2829eebecc6b \
  -DAUDIOCPP_MODEL_SET=custom -DAUDIOCPP_MODELS=ming3_tts \
  -DENGINE_ENABLE_CUDA=OFF -DENGINE_ENABLE_HIP=OFF -DENGINE_ENABLE_VULKAN=OFF \
  -DENGINE_BUILD_TESTS=OFF -DENGINE_BUILD_EXAMPLES=OFF \
  -DAUDIOCPP_BUILD_NATIVE_MODEL_MANAGER=OFF \
  -DAUDIOCPP_BUILD_SERVER_FRONTENDS=OFF -DAUDIOCPP_DEPLOYMENT_BUILD=ON \
  -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
nice -n 10 cmake --build "$MING_BUILD" -j 2 --target audiocpp_server audiocpp_cli
```

The retained toolchain was GCC 13.3.0, CMake 3.28.3 and Ninja 1.11.1 on
Ubuntu-Max Linux x86_64. A rebuilt binary needs its own hash, version and linkage
receipt; embedded Git metadata may differ with the source-view location.

The deterministic harness compiles with C++17, pthreads, function/data sections
and linker garbage collection. Include the patched root, `include`, `app/server`,
`external/ggml/include` and `external/cJSON`. Compile this test together with
`src/framework/io/json.cpp` and `external/cJSON/cJSON.c`. For the parallel variant,
also define `TEST_PARALLEL` and compile `app/server/http.cpp` separately. Run both
under a bounded timeout. It uses fake blocked computation and socket pairs or
ephemeral loopback sockets; no model or GPU is needed.

## Retained evidence and limits

On **3 December 2026, 07:21 AEDT**, independent runs passed fourteen contract
groups in each of the legacy and parallel HTTP implementations. These overlap;
they are not twenty-eight distinct behaviors. Coverage includes reservation
ownership, queue cancellation, legitimate request-write half-close, explicit
cancel after full disconnect, non-cooperative computation retaining its lease,
late cancellation isolation, exceptions and the next request.

The CPU build completed at **08:12:56 AEDT** in 135.362 seconds, with maximum child
RSS 908,740 KiB. At **08:43:37 AEDT**, an independent check rehashed all sixteen
patched inputs, checked the CPU-only executable/linkage and rehashed the existing
1,742,280,896-byte model. Their exact identities are in `source-receipt.json`.

The isolated three-case **CPU TTS** canary completed at **08:49:34 AEDT** and was
independently checked at **08:50:37 AEDT**. It produced 1.3 seconds of real PCM,
cancelled an admitted native request without emitting its audio, then produced
1.2 seconds of PCM for the next request. The first sampled idle native slot was
154.1 ms after cancellation, with 50 ms polling; this is an observation, not a
general latency guarantee. Peak cgroup memory was 1,483,591,680 bytes, with zero
swap, no GPU devices and loopback-only networking. Owned processes exited and
temporary units were absent. `cpu-canary-receipt.json` records the compact proof.

This does not establish a complete WebRTC conversation, intelligibility judged
by a listener, physical microphone/speaker acceptance, GPU/APU support, sustained
latency or the original Ming Voice APU publication score. The live profile's
owner-access and direct-local LLM/STT gates have separate Pipecat tests.

For rollback, retain the prior verified binary/configuration and stop only the
owned Ming worker before selecting that recorded version. Do not remove the
access gate, restart shared models or erase source/evidence to restore service.
