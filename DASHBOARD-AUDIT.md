# Kowalski verification: two backends, one configuration, truthful monitoring

*Audit build 2.1 · 7 October 2026. This is a controller and monitoring correction, not a new model benchmark.*

## Verdict and scope

The normal configuration-driven startup, gateway, existing Rich dashboard, Claude launcher and evaluation attachment paths were rechecked. The initial delivery passed its 123 model-free tests. Additional inspection and adverse-input tests nevertheless exposed monitoring and identity gaps; this build corrects them rather than treating the old test count as proof of complete correctness.

**196 controller/replay tests passed in the final grouped run.** The count contains the original 123 checks and 73 additional audit checks. Eighteen recorded responses—12 packed-ternary Bonsai responses and six Qwen3.8 IQ2_S responses—from the supplied `logs.zip` were replayed through both the engine/state/dashboard chain and actual local HTTP subprocesses. Source token counts, cache counters and reported native timing fields were preserved. Synthetic startup/tool responses, token counting and native preflight are explicitly separate from those historical records.

The full two-model test command ran on Linux/Python 3.13.5. There was **no live MLX/Metal inference, real Claude Code session, Mac memory-capacity test, or new Raschka model evaluation** in this audit. The new read-only verification command is designed to check the actual running session on the Mac after its real startup tool gate completes.

The final count comes from three disjoint pytest invocations (97 core/regression, 26 unified lifecycle, 73 backend audit). One earlier all-in-one invocation was interrupted by the tool execution limit; its partial output is retained, not counted as a completed run.

[Final test transcript](validation/audit/controller-tests.txt) · [Eight overlay tests](validation/audit/updater-tests.txt) · [Before-change reproductions](validation/audit/before-findings.json) · [Replay checks](validation/audit/response-replay-report.json)

## What was fixed

| Finding in the delivered source | Audit correction |
|---|---|
| The gateway could accept a response naming a different native model, then label the result with the configured alias. | When `response.model` is present it must match the configured native ID. A mismatch is rejected and invalidates readiness. Its tokens are not credited to the selected model. Missing native identity remains unavailable, not fabricated. |
| A response rejected for malformed or truncated tool output lost its token counts, timing fields and truncation status. | Bounded numeric evidence is collected before protocol validation. Failed/truncated responses remain visible and their consumed work is counted; response text and tool arguments are not copied into telemetry. |
| Optional cache metadata with the wrong type could crash telemetry; infinity and boolean rates could be displayed as numbers. | Typed backend-specific metric extraction rejects invalid numbers and malformed optional fields. Unknown measurements remain `N/A`; warnings explain discarded metadata. |
| Backend-independent test fixtures always supplied a llama.cpp-like timing object, even for Bonsai. | Synthetic fixtures now represent each backend separately. Real historical payloads test both exact schemas. Bonsai cannot inherit a llama.cpp speed field. |
| Native MLX-LM's `message.reasoning` field was not covered by the existing two-name reasoning check. | `reasoning`, `reasoning_content` and `thinking` are all detected. Unexpected reasoning in this non-thinking configuration is rejected and recorded without logging its text. |
| PID existence alone could make an old session look live after a PID was reused. | Manager and native-process identity use PID plus creation time. Stale heartbeats, missing processes and uncertain generation invalidate the displayed tool gate; missing/stale RSS is not attributed to the model. |
| A late background update could change a terminal `stopped` session back to `ready`. | Finalized session snapshots cannot be resurrected. Late events are marked and excluded from active counters/rows. |
| Event filtering checked session ID but not the selected model and configuration digest. | All three must match. Foreign, malformed, clipped and late records do not become current dashboard rows. |
| Evaluation progress admitted invalid or negative counts and could arrive without an active matching suite. | Counts, stage and run identity are checked; progress must belong to the active suite. Attempted/pass/fail/not-run values cannot contradict each other or move backwards in the same run. |

These are source/test findings. Except where linked to your earlier logs, they are not claims that you experienced every edge case on your Mac.

## What each backend actually supplies

| Dashboard information | Packed ternary Bonsai / MLX-LM 0.31.3 | Qwen3.8 IQ2_S / llama.cpp |
|---|---|---|
| Selected model and session | Canonical configuration plus session ID/digest | Same source |
| Observed native model | `response.model` (the local checkpoint path) | `response.model` (the configured alias) |
| Runtime fingerprint | `response.system_fingerprint`, when present | Same field, e.g. the recorded llama.cpp build |
| Input/output tokens | `usage.prompt_tokens` / `usage.completion_tokens` | Same fields |
| Reused prompt tokens | `usage.prompt_tokens_details.cached_tokens` | Same field; explicit `timings.cache_n` fallback when needed |
| Native prompt-evaluation time | **N/A: absent from the pinned server's HTTP response** | `timings.prompt_ms / 1000` |
| Native decode rate | **N/A: not supplied by this pinned HTTP path** | `timings.predicted_per_second`, unchanged; never completion tokens divided by gateway wall time |
| Request wall time | Measured by the gateway, including tokenizer work | Same measurement boundary |
| Native process RSS | OS measurement, only for the PID/create-time-matched owned process | Same measurement method |
| System available RAM and swap | OS observations, separate from model counters | Same measurement method |
| GPU allocation, power, thermal state | **N/A when unavailable** | **N/A when unavailable** |
| Task/evaluation progress | Active suite's reported counts with the same session ID | Same mechanism |

The [pinned MLX-LM response construction](https://raw.githubusercontent.com/ml-explore/mlx-lm/v0.31.3/mlx_lm/server.py) and [llama.cpp timing documentation](https://raw.githubusercontent.com/ggml-org/llama.cpp/master/tools/server/README.md) were checked on 7 October 2026. The response replay itself is grounded in your original logs, including build `b11429-d81235049` for Qwen and the recorded MLX-LM/MLX fingerprint for Bonsai. No new dependency or runtime version was selected.

The gateway still uses buffered native completion with Anthropic SSE framing. Pings and SSE message starts are **not** model TTFT. Live per-token progress and unavailable native decode rates are deliberately not invented. “Responses completed” also is not a model-quality pass counter; readiness and evaluation results have separate gates.

## Replayed dashboard previews

These previews run the actual controller, gateway and dashboard against a synthetic native process replaying the historical API payloads. Native token/cache/timing values are historical. The displayed wall times belong to local replay overhead and **are not new Mac latency measurements**. Linux harness memory is omitted to prevent it being mistaken for Apple model memory. The three startup tool-gate replies are synthetic; the rows below omit those synthetic replies.

### Packed ternary Bonsai

![Bonsai dashboard replay: input/output/cache counts preserved; unavailable native prefill/decode displayed as N/A.](validation/audit/bonsai-ternary-wide.png)

[Wide text/HTML](validation/audit/bonsai-ternary-wide.html) · [Compact preview](validation/audit/bonsai-ternary-compact.png) · [Captured JSON](validation/audit/bonsai-ternary-snapshot.json)

### Qwen3.8 IQ2_S

![Qwen dashboard replay: native prefill seconds and decode rates come from llama.cpp timing fields.](validation/audit/qwen38-iq2s-wide.png)

[Wide text/HTML](validation/audit/qwen38-iq2s-wide.html) · [Compact preview](validation/audit/qwen38-iq2s-compact.png) · [Captured JSON](validation/audit/qwen38-iq2s-snapshot.json)

## Install this correction without replacing your configuration

Use the companion `Kowalski_Dashboard_Audit_Update.zip` overlay for an existing unified installation. Extract it in Downloads, then stop the running Kowalski session normally. Run from Terminal:

```bash
"$HOME/LocalAI/kowalski-unified/env/bin/python" "$HOME/Downloads/Kowalski_Dashboard_Audit_Update/apply_update.py" "$HOME/LocalAI/kowalski-unified"
```

The updater verifies the original package file hashes, backs up replaced files and refuses unrecognized local edits. It acquires the same lifecycle lock as normal startup. It does not modify `llmstack_config.json`, model files, native runtimes, Python environments, local keys, benchmark checkouts or saved session results. No `pip`, model download, `sudo` or memory-limit change is executed. The overlay also passed eight separate updater tests: applying to the original distribution with a customized configuration, idempotence, local-edit refusal, corrupt payload refusal, live-lock refusal, symlink refusal, protected-configuration refusal and rollback on a simulated write failure. Editable controller installs see the source updates on restart. Do not copy the default configuration out of the full ZIP over your customized file.

The full corrected distribution remains rooted at `kowalski-unified/`. Its complete manifest verifies the distributed archive, not later user edits to configuration. The update writes a separate checksum list for only its changed files.

## Run the live consistency check on your Mac

Keep the same two-model selection and normal startup. In Terminal A:

```bash
cd "$HOME/LocalAI/kowalski-unified"
bash bin/launch_kowalski.bash
```

After the real startup tool round trip passes and the dashboard reports READY, run in Terminal B:

```bash
cd "$HOME/LocalAI/kowalski-unified"
bash bin/kowalski.bash dashboard --verify --json
```

A successful check has `verification.passed: true` and exits 0. The session record identifies `controller_revision: "2.1-audit"`. The check compares the canonical configuration/digest, selected model, local session, live authenticated gateway, context/output limits, PID/create-time identities, expected native catalogue ID, prior tool gate and last observed native response model. It sends only read-only requests; it does not start a model, generate a new answer, execute a tool, alter readiness or change configuration. Exit 1 means the session could not be fully verified; inspect the listed failed checks instead of bypassing them.

For a saved full snapshot:

```bash
bash bin/kowalski.bash dashboard --verify --json > logs/dashboard-verification.json
```

The configuration's log directory can be different from `logs/`; adjust the destination when you changed that path. Avoid overwriting an earlier diagnostic you need to keep. This JSON contains local paths and process metadata; review it before publishing.

The separate existing dashboard launcher still works:

```bash
bash bin/launch_dashboard.bash
```

Use a reasonably wide/tall terminal (approximately 140 columns and 45 rows) for all panels, or `dashboard --json` for the complete untruncated record. Cached tokens of zero are a real observation; `N/A` means unavailable. A native HTTP catalogue on its own does not prove that generation is working.

After verifying, the normal clients remain:

```bash
bash bin/launch_claude.bash
```

```bash
bash bin/launch_llmstack_evals.bash reasoning --accept-suite-code
```

Each attaches to the existing session and selected model. Model-switching remains an explicit stop → choose → start operation. Run the same consistency check again after switching from Bonsai to Qwen or back. The compact Claude harness, 4K default context and all code-execution acknowledgments remain unchanged.

## Reproduce the source-level verification

```bash
env/bin/python -m pytest tests/m4 tests/unified tests/audit tests/test_phase3_init_wizard.py tests/test_phase4_active_model_detection.py tests/test_readme_commands.py -q
```

```bash
env/bin/python validation/replay_dashboards.py
```

The second command starts only synthetic local test processes and replaces native preflight/token counting inside those isolated test subprocesses. It rewrites preview artifacts under `validation/audit/`; it does not touch your real model configuration or launch MLX. Native flags were separately checked against the archived runtime help for both selected backends.

The unfiltered historical test collection still contains the old optional `watchdog` boundary documented in the preceding release. It is not part of the managed two-model test claim. Its collection output is retained separately rather than treating those legacy modules as validated by the new count.

## Remaining live checks

The 18-record replay demonstrates correct mapping and propagation of the recorded backend fields through the corrected code. It does not establish today's hardware memory margin, a new model's tool reliability, a real Claude Code session, or a real Raschka coding score. Run the real tool gate, the read-only consistency check and then one bounded coding task before the complete suite. The external pytest verifier still executes model-modified code under its OS user; use the previously documented disposable account/VM without secrets.

**Configuration remains singular: `llmstack_config.json`.** Session snapshots, telemetry, audit fixtures and verification outputs are evidence, not independent model configuration sources.
