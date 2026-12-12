# Kowalski direct-mode experiment: a single-file maze game

*Patch 2.8 · 8 October 2026 · For the unified 2.7 installation.*

**Choose Bonsai or Qwen → start Kowalski normally → monitor the same dashboard → run a bounded direct task. No Claude Code process.** `llmstack_config.json` remains the sole persistent configuration.

This patch prepares an experiment; it does not contain a successful Bonsai/Qwen game benchmark. The recent dashboard reports 64 GiB installed RAM. That is a useful development host, but neither success there nor a 12 GiB process-RSS sample demonstrates operation on a physical 16 GiB Mac. The runner records actual RAM and labels larger-host runs accordingly. It never reserves extra RAM to imitate a smaller computer or changes wired-memory limits.

The second model is **Qwen3.8-27B UD-IQ2_S**, the existing `qwen38-iq2s` profile—not a Claude 3.8 checkpoint. The two selected model paths, native environments and approvals remain unchanged.

## What direct means here

The original Kowalski direct executor requested raw file contents, then verified the result. Its legacy path could append continuation requests and rewrite a whole file. This managed direct adapter preserves the code-generation/verification pattern but deliberately does not reuse those unbounded-history and partial-write behaviors.

The live route is:

```text
Prepared milestone + small interface contract
                  ↓
Kowalski direct runner (fresh messages, no tools)
                  ↓
Shared authenticated /v1/chat/completions gateway
Exact token admission · selected session · native telemetry
                  ↓
One backend: Bonsai / MLX-LM OR Qwen IQ2_S / llama.cpp
                  ↓
Candidate region → assembled candidate HTML → browser checks
                  ↓
Promote the entire single-file milestone only after it passes
```

The same manager, native process, API key, configuration digest and dashboard are used. This is not a separate curl script bypassing Kowalski's context/identity checks. The direct path sends no Anthropic Messages requests, no tool schemas, no Claude prompt, and no chat history. Its startup gate checks a completed `READY` text response; it does not require an unused tool round trip. The dashboard labels this **Text gate**, not a tool-use pass. Claude is blocked while direct mode is selected, rather than silently mixing two harnesses.

## The test application and its limits

The prepared plan is in `experiments/pacman/PLAN.md`; the executable task definition is `llmstack/direct/taskpack.py`. These are task assets, not additional configuration files. Your current workspace `PLAN.md` and any existing `index.html` are not read, modified or replaced.

Five milestones yield separate single-file snapshots:

| Milestone | Model-generated behavior | Cumulative checks |
|---|---|---|
| 1. Static grid | Draw the fixed maze, pellets and player; initialize game state. | Actual canvas pixels, initial state, no script errors. |
| 2. Movement | Arrow-key movement and wall blocking. | One-tile moves, invalid-move rejection, walls, prior scene. |
| 3. Pellets | Collect once, add ten points, win after all pellets. | A fixed external route through the maze, repeat visits, score and won state. |
| 4. Ghost | One legal moving/chasing ghost and loss on contact. | Real interval movement, legal steps and collision from both directions. |
| 5. Controls | Restart, pause/resume and visible control instructions. | Keyboard/button reset, paused motion, restored pellets and prior checks. |

The host supplies a **small HTML/CSS envelope, map, state/interface skeleton, canvas and HUD elements**. It does not supply a completed game to the runner. Each model must generate the five JavaScript regions. Accepted earlier regions are kept unchanged; the host assembles all accepted regions into one `index.html`. Nothing is loaded from a CDN. The stored HTML retains the restrictive Content Security Policy used during verification, including disabled network connections and frames.

This is an **interface-constrained incremental synthesis test**, not unrestricted whole-repository development or Raschka's benchmark. That narrower task is intentional: it tests whether the model can implement and preserve working behavior without spending its context on agent scaffolding. A supplied test fixture under `tests/direct/reference/` is clearly marked synthetic, is never sent to the model, and is not promoted into user results.

### Why the context no longer grows with the conversation

Each call contains exactly one short system instruction and one task message: the shared interface contract and current milestone. The current whole HTML, old plans, previous conversations, and prior model responses are not appended. Interfaces, rather than the complete source, carry the dependencies between milestones.

There are at most **two attempts per milestone**. A second attempt is a fresh region-generation request with bounded external failure feedback. The failed candidate remains on disk but is not returned in the prompt. A timeout, transport error, context overflow or truncated response stops the run; it does not trigger a continuation chain. There is no automatic fallback to Claude or another model.

The configured baseline is **4,096 total tokens and a 1,536-token output ceiling**, retaining the existing token margin. With the usual 128-token margin, full-budget input allowance is 2,432 tokens. Some stages request a smaller output budget. The installed tokenizer/backend still performs exact admission; no character-count heuristic is used to waive a limit.

This is a proposed small-context operating profile, not a proven 16 GiB capacity certification. The code does not assume that all future generated snippets or repairs will fit.

## 1. Apply the patch without overwriting configuration

Exit Claude, stop Kowalski normally and wait for its owned processes to exit. Extract `Kowalski_Direct_Pacman_2_8.zip` into Downloads. From any terminal:

```bash
"$HOME/LocalAI/kowalski-unified/env/bin/python" "$HOME/Downloads/Kowalski_Direct_Pacman_2_8/apply_update.py" "$HOME/LocalAI/kowalski-unified"
```

The updater checks the delivered 2.7 source hashes, backs up replaced files, and refuses unrecognized local edits or a running lifecycle lock. It does not run pip, download weights, execute a model, change macOS settings or modify `llmstack_config.json`. Do not replace a customized configuration with a default file from an older ZIP.

## 2. Prepare the browser verifier once

The verifier uses Playwright and Chromium in the **controller environment**, not the Bonsai environment. Install the version used for this integration's Python-side browser checks and download its matching browser:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
env/bin/python -m pip install "playwright==1.57.0" &&
env/bin/python -m playwright install chromium &&
env/bin/python -m pip check
```

These explicit installation commands need a network connection. Subsequent verification runs disable network access in a fresh browser context. They do not use your everyday browser profile or cookies. The controller requests Chromium's sandbox; there is **no automatic `--no-sandbox` fallback**. A sandbox or browser-launch failure stops before generation.

Generated JavaScript is still executable code. Use a disposable account without secrets, especially when extending this task. The browser restrictions are not a formal security audit or protection against every browser/OS vulnerability. Playwright documents isolated browser contexts, offline mode, request interception and Chromium's sandbox setting in its [BrowserContext](https://playwright.dev/python/docs/api/class-browsercontext), [network](https://playwright.dev/python/docs/network) and [BrowserType](https://playwright.dev/python/docs/api/class-browsertype) references.

## 3. Configure the common file explicitly

Inspect the proposed changes:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
bash bin/kowalski.bash direct configure
```

Then apply them while the managed session is stopped:

```bash
bash bin/kowalski.bash direct configure --apply
```

This backs up the existing common file and changes:

```text
session.context_tokens = 4096
session.output_tokens = 1536
direct.enabled = true
direct.task = pacman-mvp-v1
```

The same `direct` section also holds the two-attempt ceiling, region/artifact byte limits, browser timeout, run scheduling budget, temperature and observed-memory thresholds. Model selection remains in `active_model`; runtime paths remain in `models`. The helper preserves `dev_root`, model approvals, Claude settings, credentials and native environments. A repeated identical application is harmless; the default invocation prints a plan only.

The direct request uses temperature 0.2, top-p 1 and top-k 20. Native model-specific settings such as Qwen's presence penalty are preserved and recorded. This is a comparison of complete model/server configurations, not a controlled kernel benchmark that eliminates every backend difference.

Print the prepared application plan and verify the browser installation:

```bash
bash bin/kowalski.bash direct plan
bash bin/kowalski.bash direct doctor
```

Run these separately. `doctor` opens a blank test page and checks the verifier; it loads no model and runs no candidate code. Proceed only after `passed: true`.

## 4. Bonsai: use normal startup

With no other model server running, select the existing profile:

```bash
bash bin/kowalski.bash model use bonsai-ternary
```

Your existing hash-bound approval is preserved. If it is genuinely absent, review the checkpoint loader and use the existing `--accept-checkpoint-code` selection procedure—do not synthesize an approval flag in the configuration.

In **Terminal A**:

```bash
bash bin/launch_kowalski.bash
```

Wait for **READY** and **Text gate PASS (direct; no tools)**. The shared dashboard now shows the direct mode, the selected backend, native request counts and current milestone. Its session revision is `2.8-direct-pacman`.

Do not start `launch_claude.bash`. Direct mode intentionally has no Claude process or file-tool requests.

In **Terminal B**, begin with the static milestone only:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
bash bin/launch_direct.bash --allow-browser-execution --through 1
```

`--allow-browser-execution` is an explicit acknowledgment that the fixed verifier will execute the candidate JavaScript. It does not allow the model to choose a shell command, path or tool.

After inspecting that result and screenshot, run the full five-milestone experiment:

```bash
bash bin/launch_direct.bash --allow-browser-execution
```

Each command starts a **new, isolated experiment directory**. The full run begins at milestone 1; it does not inherit a favorable snippet from a previous model or manually edited workspace. A partial one-stage run is never marked as a completed application.

Kowalski stays in Terminal A after the direct runner finishes. Do not launch concurrent runners or another model.

## 5. Compare Qwen3.8 IQ2_S under the same task contract

After the direct runner has finished, stop Terminal A with Ctrl+C and wait for model exit. Then select the other existing finalist:

```bash
bash bin/kowalski.bash model use qwen38-iq2s
bash bin/launch_kowalski.bash
```

In Terminal B, after the new session is READY:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
bash bin/launch_direct.bash --allow-browser-execution
```

This reuses your existing `Qwen3.8-27B-UD-IQ2_S.gguf` and llama.cpp/Metal runtime. It does not download another quantization, run a draft model or stream MoE experts. The [published checkpoint](https://huggingface.co/unsloth/Qwen3.8-27B-GGUF) identifies the model family; your saved snapshot and runtime provenance identify the actual tested files.

Both runs must use the same task hash, configured context/output/attempt limits and physical machine before treating the results as a paired comparison. Models are loaded separately, not concurrently.

## 6. Read the outputs and comparison

Each run writes under the configured session state directory:

```text
.local/kowalski/direct-results/<timestamp>-<model>-direct/
  PLAN.md
  provenance.json
  memory-samples.jsonl
  result.json
  verifier-preflight/
  01-scene-attempt-1/
    request.json
    response.json
    gateway-evidence.json
    raw-region.txt
    candidate.html
    verification.json
    render.png
  mvp-01-scene/index.html
  ...
  mvp-05-controls/index.html
```

An unsuccessful candidate stays in its attempt folder. Only accepted milestones appear in `mvp-*` folders. A later failure never overwrites the previous accepted HTML. The terminal prints the last accepted path; open that path manually in a browser for visual/playability review. Model output is not copied into your old `workspace/index.html` automatically.

Some filenames are absent when failure happens earlier—for example, no `candidate.html` is promoted from a truncated response, and no `verification.json` exists before a candidate reaches verification. The error and available response remain recorded.

Per-request wall time includes the gateway/tokenizer/native call but not the later browser check. Whole-run wall time includes verifier preflight, generation, verification and repairs; it excludes the model loading that occurred before readiness. These are warm-session application measurements, not cold-load or pure decode benchmarks.

Get a machine-readable comparison:

```bash
bash bin/kowalski.bash direct compare
```

The comparison shows actual host RAM, context/output settings, passed/requested milestones, full-application automatic checks, wall time, available RSS/swap observations and each result path. It deliberately returns **no automatic winner** from incomplete or mismatched experiments. Rank complete, reviewed application behavior first; then compare attempts, latency and available memory evidence. Absence of a native decode counter remains missing, not a calculated fake rate.

## What a 16 GiB claim requires

The runner reads physical RAM from the operating system, not `hardware.ram_gb` in a template. It does not turn a 64 GiB host into a 16 GiB host. Larger-host runs are marked **development host only; NOT a 16-GiB validation** even if the program passes all five stages.

While running, the memory sampler records system available memory, swap growth and the owned native process's PID/create-time-matched RSS every half second. The default soft stop thresholds are native RSS above 12 GiB, system availability below 2 GiB, or more than 0.25 GiB of additional swap. Crossing a threshold stops scheduling further work after the current operation returns. This is **not** a hard allocation cap or a guarantee of protection against OOM. RSS excludes or overlaps memory in ways that prevent equating it to total GPU/unified memory.

For an actual 16 GiB result, run the same experiment on the physical target and keep Activity Monitor open. Stop the owning server immediately if the system becomes unresponsive, memory pressure stays high or swap grows. The supplied source guide also keeps runtime memory and whole-system pressure separate; these principles are retained, not replaced with a fabricated VRAM calculation.

`measured_16gb_success` can become true only for an observed 16-GiB Mac with all five automatic milestones passed and no observed stop condition. Its scope remains limited: sample-based observations and automated checks, not a formal memory guarantee or human gameplay certification. `manual_gameplay_review` remains pending until you actually review the output.

## Returning to Claude later

Stop the direct client and the managed session. Disable direct mode in the same common configuration:

```bash
bash bin/kowalski.bash direct configure --disable --apply
```

This does not restore the earlier 8K/2K context settings automatically. Any deliberate context change remains a separate, backed-up common-configuration edit with the existing helper. Restart normally afterward; Claude still requires its genuine tool round trip. No tool gate is fabricated by a successful direct code generation.

## Validation boundary

Read `DIRECT-VALIDATION.md` for executed tests. The two end-to-end direct fixtures use the actual manager, gateway, dashboard and browser verifier but **synthetic native model responses and synthetic token counts**. Their generated snippets are test fixtures, not local-model results. No live Bonsai/Qwen inference or 16-GiB hardware experiment ran while preparing this patch.
