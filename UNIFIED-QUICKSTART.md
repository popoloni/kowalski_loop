# Kowalski: one configuration, one model, one monitored session

**Update 2.2 — Bonsai token-count correction.** Read [TOKEN-COUNT-FIX.md](TOKEN-COUNT-FIX.md). The shared configuration, approved checkpoint, runtime versions and limits are unchanged.


> **Audit build 2.1:** monitoring fixes, backend-specific response replay and a live read-only `dashboard --verify --json` check are documented in [DASHBOARD-AUDIT.md](DASHBOARD-AUDIT.md). The validation figures below are the original 2.0 record; the current audit report records the additional checks.

*Unified integration 2.0 · 7 October 2026*

**Choose a model → start Kowalski normally → monitor the existing dashboard → run Claude Code or the evaluation suite.** Everything now reads **`llmstack_config.json`**. There is no separate M4 configuration to initialize, synchronize or rename.

The supplied configuration contains only **packed ternary Bonsai** and **Qwen3.8 IQ2_S**, reusing the checkpoints and inference environments from your working laboratory. The source implements and tests the control path; real tool calling and coding performance still depend on the actual local model. A passing small JSON test is not a coding benchmark.

## 1. Install the controller; keep the working model environments

Extract `Kowalski_Unified_Config_and_Dashboard.zip` into `~/LocalAI`. The archive root is `kowalski-unified`. Keep the previous Kowalski folder as a rollback copy; do not merge an old 64 GB configuration into this file without reviewing its schema.

```bash
cd "$HOME/LocalAI/kowalski-unified"
bash bin/install_kowalski.bash
```

The installer uses `/opt/homebrew/bin/python3.11` unless `KOWALSKI_BOOTSTRAP_PYTHON` is explicitly provided. It creates/reuses **this repository's `env/`** and installs the controller, `rich`, `psutil` and pytest. It does not install MLX, change the laboratory virtual environments, download weights or run `sysctl`.

All normal launchers use `env/bin/python`. An existing `.venv-m4/bin/python` is a compatibility fallback only when `env/` does not exist. No launcher uses whichever Conda interpreter happens to be active.

For an existing installation, the code changes and the new schema belong together. The old `llmstack_m4_16gb.json` is not read, even if left on disk. The supplied canonical file already has the default model paths. Check those paths and the `dev_root` workspace before proceeding.

## 2. Choose the model in the common configuration

```bash
bash bin/kowalski.bash model list
```

For Bonsai, review the already downloaded `ternel_packed_model.py` and the associated checkpoint. Then make a one-time, explicit approval while selecting it:

```bash
bash bin/kowalski.bash model use bonsai-ternary --accept-checkpoint-code
```

This writes `active_model` and the approved loader's SHA-256 **into `llmstack_config.json`**. Each future startup compares that approval with the local loader. Changed checkpoint code requires renewed review; an arbitrary Boolean does not silently approve future revisions. The hash records what was acknowledged, not a security certification.

For the Qwen candidate:

```bash
bash bin/kowalski.bash model use qwen38-iq2s
```

Run only the selection you intend to use. Subsequent Bonsai selections can omit the approval flag while the approved file remains unchanged. Model selection is refused while a managed session owns the configuration. Finish the client, stop that session, select the next model, then restart.

The shared file controls the selected model, native and gateway ports, runtime paths, context/output budgets, sampler settings, workspace, dashboard behavior, and evaluation source/limits. The relevant hierarchy is:

```text
llmstack_config.json
  active_model
  models.{bonsai-ternary,qwen38-iq2s}
  local_host / inference_port / gateway_port
  dev_root / log_dir
  session.{state_dir,context_tokens,output_tokens,token_margin,timeouts,auto_probe}
  dashboard.{auto_start,refresh_seconds}
  claude.{timeout_seconds,max_turns,tools}
  evaluations.{repo,remote,ref,speed_words,output_limits,verifier_timeout_seconds}
```

The exact JSON names are shown in the actual file, not inferred from this condensed diagram. There is no separate `backend_port` setting to keep synchronized with `inference_port`: the internal native adapter derives its view in memory from that one value.

The default limits are 4,096 total context tokens, at most 1,024 generated tokens, a 128-token counting margin and one request in flight. Eight thousand one hundred ninety-two context tokens is an explicitly permitted **new experiment**, not a 16 GB guarantee. Keep the existing modest baseline until actual memory and task results justify changing it.

## 3. Start Kowalski normally in Terminal A

Stop the old laboratory server and other heavy inference applications. Do not leave L4 or L7's standalone runtime loaded beside this one.

```bash
bash bin/launch_kowalski.bash
```

That command reads `llmstack_config.json`, validates the selected local runtime, starts one native backend, starts the authenticated gateway, performs the synthetic readiness/tool-result round trip, and opens the **existing Rich monitoring dashboard in the same terminal** when standard output is a TTY and `dashboard.auto_start` is true.

The default native address is `127.0.0.1:8787`; the shared Claude/evaluation gateway is `127.0.0.1:8790`. These are not the old laboratory's 8081/8083 endpoints. Changing their values in the common file changes startup, clients and monitoring together.

No user CCR file, original Claude settings file or model environment is rewritten. The compact native pipeline replaces CCR/Headroom **for these two managed profiles**; the old large-machine plan/preset machinery is not applied to them. This startup prepares the service; it does not automatically edit a repository or run the coding benchmark.

A preflight-only check is available without loading weights:

```bash
bash bin/launch_kowalski.bash --preflight-only
```

Preflight is not a running service. Use the ordinary launch afterward. Normal startup does not automatically retry a failed model, drop required flags or select another model.

## 4. Read the dashboard's actual session state

The automatic dashboard follows the session that started it. The ordinary dashboard launcher also works in a separate terminal and follows the current managed session:

```bash
bash bin/launch_dashboard.bash
```

For comfortable display, widen the terminal to at least 100 columns. It shows configured and actually serving model, backend and ports, session ID, loading/probing/ready/error phase, context/output limits, tool gate, current Claude/evaluation activity, task progress, request counts, recent latency/token/cache counters, and native-process RSS with system-available memory and swap.

**Unknown metrics are N/A.** Native decode speed is shown only when the backend supplies it. There is no invented decode speed from tokens divided by end-to-end time, no fabricated GPU-memory figure, and no stale DFlash or Headroom statistics. RSS is not total unified/GPU memory. The buffered SSE heartbeat is not time to first model token.

A machine-readable snapshot and status use the same source:

```bash
bash bin/launch_dashboard.bash --json
bash bin/kowalski.bash status
```

The phase **READY** means the current session passed a short answer, a genuinely structured synthetic `lookup_order` call, and correct consumption of its synthetic result. The probe executes no external tool. A listening HTTP socket alone does not grant that gate. If `auto_probe` is explicitly disabled, invoke it yourself:

```bash
bash bin/kowalski.bash probe
```

If it fails, the dashboard records **NOT_READY** or **FAILED**. Diagnose that result instead of bypassing it. A normal chat is available for diagnosis, but Claude and the evaluation commands are not admitted until the gate passes.

```bash
bash bin/kowalski.bash chat --prompt "Explain retry versus rollback briefly."
```

## 5. Run Claude Code against that same session in Terminal B

Set `dev_root` in `llmstack_config.json` to a specific disposable workspace **before startup**. The supplied default is `./workspace`, which is included. Do not use a home directory, production checkout or credentials folder.

```bash
cd "$HOME/LocalAI/kowalski-unified"
bash bin/launch_claude.bash
```

This is also available as `bash bin/kowalski.bash interactive`. You no longer pass a model or gateway URL: the configured active model and the live session determine them. The CLI verifies the session ID, configuration path and semantic JSON digest before attaching. Every request carries that session ID, so a stopped/restarted session cannot be silently substituted under a still-running client.

Use an installed **Claude Code >=2.1.248** for `--restricted`. The existing compact harness uses `--bare --restricted`, an explicit system prompt, and the configured subset of Read, Edit, Write and Glob. Interactive permission prompts remain enabled. Bash, web tools, MCP servers and model fallback are not enabled by this launcher. The gateway still enforces the configured total-token budget, including actual rendered tool definitions.

This is a bounded file-editing Claude harness, not the stock large-context Claude prompt. Oversized requests fail rather than dropping history or raising memory limits. Native completions are buffered before Anthropic SSE content is emitted; this integration does not claim incremental backend token streaming. Enterprise-managed CLI policy may still apply. See the official [CLI reference](https://code.claude.com/docs/en/cli-reference) and [environment-variable reference](https://code.claude.com/docs/en/env-vars).

Exiting Claude releases the client operation but leaves the server and dashboard running in Terminal A.

## 6. Run the reviewed Raschka fork, without another model session

The original upload's `.gitmodules` points to **`popoloni/local-coding-agent-evals`**, but the submodule directory is empty. Fetch it once while online:

```bash
bash bin/kowalski.bash fetch-evals
```

The remote and initial ref come from `evaluations` in the common configuration. Fetching resolves the ref to a recorded commit and file hashes; it does not import or execute suite code. Existing recorded/edited checkouts are not silently updated or reset. Review that source before accepting it:

```bash
bash bin/kowalski.bash eval list --accept-suite-code
```

While the same model remains READY in Terminal A, run the suites separately:

```bash
bash bin/launch_llmstack_evals.bash reasoning --accept-suite-code
```

```bash
bash bin/launch_llmstack_evals.bash speed --accept-suite-code
```

These original wrapper names now attach to the selected managed session. In managed mode they do **not** launch the historical all-model matrix or accept its auto-switching flags. The reasoning tasks/scorer and speed prompt generator remain imported from the reviewed fork; the context-sized sweep and generated-output limits come from the one configuration file. They are documented harness variations, not upstream reference-setting parity.

### Coding problem pack through Claude Code

**The external verifier executes candidate Python. Claude's restricted file tools are not an OS sandbox for pytest. Use a disposable OS account or VM, no secrets, and appropriate network isolation.** This explicit code-execution acknowledgment is still required.

Start with one problem:

```bash
bash bin/kowalski.bash eval agent-pack --accept-suite-code --allow-code-execution --problem problem-01-tokenizer-regression
```

After the whole path works, run the five-problem pack:

```bash
bash bin/launch_llmstack_agent_pack_matrix.bash --accept-suite-code --allow-code-execution
```

Despite that historical wrapper's name, in managed mode it tests **only the selected model in the current session**. No second server is started. The runner preserves original task definitions/prompts and verifies admitted source changes against a separate copy of the original tests. It records the original behavioral rubric as pending human review, rather than treating automated tests as complete human evaluation.

Only one managed CLI/Claude/evaluation operation runs at a time. A timeout or unknown inference state stops further work without transparent retries. Result records include the exact session ID, common-config digest, model/runtime provenance, suite commit, timings, changes and test outcomes. Dashboard progress belongs to that same session and result directory.

## 7. Stop and switch cleanly

Finish Claude/evaluation first. Then press **Ctrl+C in Terminal A** or, while idle:

```bash
bash bin/kowalski.bash stop
```

The owning manager stops its gateway, its native child and the dashboard it created. A separately opened dashboard is read-only and can remain open to see STOPPED or the next session. No unknown listener is killed, no global `pkill` runs, and no unrelated application is adopted.

Then select and start the next model normally:

```bash
bash bin/kowalski.bash model use qwen38-iq2s
bash bin/launch_kowalski.bash
```

An attempted `model use` during a running session is refused under the lifecycle lock. A manual edit to the file during a run is detected: the dashboard shows a configuration mismatch and subsequent generation/Claude/evaluation requests are refused until restart. This is intentional; changing a file must not relabel a model that is still in memory.

## 8. Where the records live

```text
llmstack_config.json                 ONLY persistent configuration
logs/<model>-<session>-backend.log    exact native server output
logs/kowalski-<session>.jsonl         request, gate, activity and evaluation telemetry
.local/kowalski/session.json         current/last session evidence, not configuration
.local/kowalski/gateway.key          local credential, not a cloud API key
.local/kowalski/results/<run>/       evaluation artifacts with matching session/config IDs
```

The paths derive from the common configuration. Evidence JSON files do not override its model, ports, budgets or runtime. Keep those records private until reviewed; benchmark artifacts intentionally contain prompts, code and responses.

## Limits and acceptance

The implementation was tested with synthetic local servers and a stub Claude process, not new Mac inference. The shipped validation record names exactly what ran. Your working standalone environments are preserved, but actual model tool calling, the full Claude request budget, memory pressure and Raschka task results must still pass on your Mac. A failed live gate is a real result to investigate—not an excuse to mark the integration successful.

The supplied standalone guide explicitly separated minimal tool-format checks from repository-level agent validation. This integration retains that distinction rather than promoting earlier 12/12 or 6/6 short-contract scores into new coding claims.
