# Kowalski 2.9 — original workflows, interchangeable backends, fixed 16 GB target

*8 October 2026. Source integration and model-free verification, not a new model benchmark.*

Your host is an **M2 Pro with 64 GB**. The target is a **16 GB M4-class memory envelope**. The extra host capacity is not used to increase the configured model, cache, context or workload allowances. This is a capacity-policy simulation: it does not reproduce the M4 processor, memory bandwidth, paging pressure or thermals.

The previous 2.8 Pac-Man runner was too narrow: it filled JavaScript regions and made direct mode exclusive of Claude. This revision instead connects the two backends to the **original `Supervisor`, `Executor.choose_executor`, loop modes, verification pipeline and Git checkpoint workflow**. Pac-Man is ordinary task data. Neither model receives a special application executor.

## What the original documentation actually says

I reviewed the supplied repository, specifically [LOOP.md](docs/original-workflow-reference/LOOP.md), [HEADROOM.md](docs/original-workflow-reference/HEADROOM.md), its README and the callable source. Their source hashes are retained. The original semantics are:

- `Supervisor.run()` is the common engine for `plan`, `continuous`, `watch` and `supervised` modes.
- A task defaults to `agent`. `mode: direct` with `strategy: rewrite` chooses whole-file direct generation; `strategy: edit` chooses the agent. Otherwise the original context/file-size rule applies. There is no new LLM complexity classifier.
- Deterministic verification, expected content, change requirements, wiring/smoke hooks, plugin checks, risk policy and Git checkpoints decide whether a task is accepted. Optional LLM review retains the original advisory/fail-open semantics; it is not a substitute for those tests.
- Retries and WIP resumes are bounded. A completed failed attempt can change executor. An unknown, possibly still-running inference is not safe to retry automatically.

These are implemented through the existing engine, with a managed-service/executor adapter. The original watcher remains optional and needs the project's `legacy`/watchdog dependency. Plan mode does not require watchdog. Supervised mode requires an interactive terminal, not the automatic background loop.

## One configuration and one session

Only **`llmstack_config.json`** supplies runtime settings. `plan.json` is task data, not another server configuration. Session records, hashes and backups are evidence, not competing configuration sources.

```text
                         llmstack_config.json
                     active_model + policy + startup
                                  |
                   normal launch_kowalski.bash
                                  |
             selected native backend + shared dashboard
                                  |
       +--------------------------+--------------------------+
       |                                                     |
 interactive Claude Code                    original Supervisor / plan loop
       |                                      direct OR agent per task
       +--------------------------+--------------------------+
                                  |
                existing Anthropic/OpenAI adapter :8790
                                  |
                    configured real Headroom :8789
                                  |
             private post-compression admission guard :8788
                                  |
                  one selected native model :8787
```

Both execution routes use the same Headroom process and the same post-compression token check. Failure of a configured Headroom process is an error, not a silent uncompressed fallback. Ports are drawn from the common file.

**Declared difference from the historical large-machine stack:** this managed path retains the built-in Claude protocol adapter developed in the earlier fixes, rather than starting a second CCR process. It now starts the real configured Headroom proxy. The proxy's structural/code-aware path remains available, while learned Kompress and its learned fallback are disabled to avoid an additional compressor model inside the target budget. This is not a claim of identical compression behavior to every previous CCR/Headroom installation.

The public count-tokens endpoint counts the original request. Native generation is admitted against the actual post-Headroom token sequence; those are different boundaries. No arbitrary character estimate replaces native token counting.

## The fixed target budget

The configured baseline is **16 GiB target − 4 GiB reserved for the operating system = 12 GiB charged workload**. The 4 GiB reserve is a proposed policy, not a measured amount used by every M4 system.

| Control | Fixed starting value |
|---|---:|
| Target RAM | 16 GiB |
| OS reserve | 4 GiB |
| Native-process RSS ceiling | 10 GiB |
| MLX evaluation-memory guideline | 9 GiB |
| MLX reusable allocation cache | 256 MiB |
| Context / output | 8,192 / 2,048 tokens |
| Concurrent native requests | 1 |
| Memory observation interval | 0.25 seconds |
| Allowed additional host swap | 0.25 GiB |

The monitor charges the controller's process tree and the registered client tree, including Headroom, Claude and browser/verifier children. It deduplicates PID/create-time identities. When available, overlapping MLX active-plus-cache memory is combined with native RSS using a maximum, not blindly added twice. Other-process shared pages can still be counted more than once: this conservative charge is not a perfect physical-memory measurement.

An observed breach stops further execution and the owned native session even when the real host still has ample free RAM. Owned headless Claude/verifier processes also monitor session health and terminate on a stopped/over-budget session. Model switching never raises the target.

Before model import, the existing backend Python sets process-local MLX memory/cache/wired ceilings. Later Python setter calls cannot raise those configured ceilings. **MLX documents `set_memory_limit` as a guideline, not an OS hard allocation cap.** The independent sampler can observe an overshoot only after it occurs. A 64 GB host also retains different filesystem caches, compression and paging behavior. This package therefore never certifies hard 16 GB isolation or M4 performance equivalence.

For llama.cpp, fixed GPU placement and `--fit off` avoid selecting a larger working set from the host's 64 GB. Context and host cache remain bounded. Clear oversized weight payloads and declared host requirements are refused before load. A model remaining in the registry is not a promise that it meets this target.

The dashboard separates **actual installed RAM** from **target RAM, reserved OS, charged workload, remaining target headroom and peak charge**. Its native decode fields remain `N/A` when a server does not supply them. Headroom counters are shown only when present in this session's traffic records, with their sample/window scope; they are not native GPU counters.

## 1. Apply the source update while stopped

Exit Claude and stop the current Kowalski session normally. Keep your existing workspace, `PLAN.md`, approvals, model downloads and environments.

Extract `Kowalski_Original_Workflows_2_9.zip` into Downloads, then run:

```bash
"$HOME/LocalAI/kowalski-unified/env/bin/python" "$HOME/Downloads/Kowalski_Original_Workflows_2_9/apply_update.py" "$HOME/LocalAI/kowalski-unified"
```

The updater accepts the delivered **2.7 or 2.8 source** and refuses unknown local edits. It backs up changed code but does **not** replace `llmstack_config.json`, an environment, model, key, workspace or result directory. Its validation report distinguishes model-free tests from inference.

For a fresh installation, the complete cumulative ZIP contains `kowalski-unified/`; retain any existing directory as a rollback copy. Use `bash bin/install_kowalski.bash` only to install the controller in a fresh checkout. Do not copy the fresh configuration over your customized configuration.

## 2. Select the 16 GB policy and original Headroom installation

The earlier original documentation used `~/headroom-env/bin/headroom`. Check your existing location; this patch does not install or upgrade it:

```bash
cd "$HOME/LocalAI/kowalski-unified"
"$HOME/headroom-env/bin/headroom" proxy --help
```

Preview the common-file changes:

```bash
bash bin/kowalski.bash workflow configure --headroom-executable "$HOME/headroom-env/bin/headroom"
```

After reviewing, apply:

```bash
bash bin/kowalski.bash workflow configure --headroom-executable "$HOME/headroom-env/bin/headroom" --apply
```

Use the actual path when it differs. The configured executable must support the inspected proxy flags. A missing/incompatible proxy is a startup error; no model is quietly called by another route.

This command preserves the registry, active model, checkpoint approval and existing local model paths. It sets the fixed resource policy, disables the old special direct-only switch, and initially selects `workflow.startup: serve`. It does not authorize unattended file edits or verifier execution. It saves a configuration backup; do not re-run configure later merely to launch another task, because it resets workflow defaults and approvals for unattended execution.

Check the effective result:

```bash
bash bin/kowalski.bash workflow inspect
bash bin/kowalski.bash model list
```

## 3. Interactive Claude on either model

With the session stopped, select one backend:

```bash
bash bin/kowalski.bash model use bonsai-ternary
```

Your existing Bonsai loader approval is retained. A fresh installation requires reviewing the local loader and adding the existing `--accept-checkpoint-code` acknowledgment once. Do not approve a changed loader without review.

Start normally in Terminal A:

```bash
bash bin/launch_kowalski.bash
```

Wait for READY and the real tool round trip. In Terminal B:

```bash
cd "$HOME/LocalAI/kowalski-unified"
bash bin/kowalski.bash dashboard --verify --json
bash bin/launch_claude.bash
```

The previous safe-mode/restricted file-tool controls and message/template compatibility fixes are retained. Tools are the configured Read/Edit/Write/Glob subset; no shell or permission bypass is added. Headroom does not remove the actual native context limit. Large requests still fail rather than silently growing the memory envelope.

For Qwen, finish the client and stop Terminal A, then select `qwen38-iq2s` and start normally. Both use the same client commands and workflow; their native loaders are different.

## 4. Prepare Pac-Man as a normal plan

The new task is a complete **single-file HTML/CSS/JavaScript application**, built through five whole-file/edit milestones. It is not the earlier host-written JavaScript-region scaffold. The plan specifies a compact grid and public state interface for deterministic verification; that is a declared benchmark contract, not a prewritten solution.

1. Draw the static grid, pellets and player.
2. Implement arrow movement and collisions.
3. Add pellet collection, scoring and winning.
4. Add one moving ghost, collision and losing.
5. Add restart, pause and instructions; rerun cumulative checks.

Each passing task commits a working milestone. A failed later task rolls back to the last checkpoint. The plan file stores original status fields, and the run artifacts retain responses and verification failures. Browser checks are mechanical; visual quality and playability still need manual review.

The checker uses the Playwright installation supplied for the earlier experiment. When it is absent, install it into the controller environment, not the model environment:

```bash
env/bin/python -m pip install "playwright==1.57.0"
env/bin/python -m playwright install chromium
env/bin/python -m pip check
```

**Unattended verification executes generated JavaScript, and arbitrary original plan verifiers can execute other code. Use a disposable account or VM without secrets. The original Git loop resets/cleans rejected work inside `dev_root`. Never point it at an uncommitted production checkout.**

Choose one test mode; each command below creates a new isolated experiment directory and an ordinary original-schema `plan.json`:

```bash
bash bin/kowalski.bash workflow pacman --mode direct --allow-verification-code --apply
```

```bash
bash bin/kowalski.bash workflow pacman --mode agent --allow-agent-edits --allow-verification-code --apply
```

```bash
bash bin/kowalski.bash workflow pacman --mode mixed --allow-agent-edits --allow-verification-code --apply
```

Do not run all three creation commands before one run: the last explicitly applied plan becomes active. **Mixed** starts the first two tasks as direct rewrites and the later three as agent edits, with bounded cross-executor fallback. Pure direct and pure agent disable cross-mode switching to make the comparison interpretable.

Your existing `workspace/PLAN.md` and `index.html` are untouched. The new common configuration deliberately points `dev_root` and `plan_file` at the new experiment. The plan is printed/available under `experiments/` for inspection before execution.

## 5. Start the unattended loop normally

After selecting the model and preparing the plan, run in Terminal A:

```bash
bash bin/launch_kowalski.bash
```

`workflow.startup: loop` now causes normal startup to run the configured plan automatically after the text gate. The original `Supervisor` then picks the task executor. Before an agent attempt it also requires the live tool gate. No manual prompt is needed between passing milestones.

The dashboard shows the current task, executor, attempt, switch origin, outcome and resource charge alongside the same native model/session. External tests decide acceptance. A real resource violation, native crash or unknown in-flight timeout stops the run; the controller does not turn it into another executor attempt.

To attach a plan manually to an already READY serving session instead:

```bash
bash bin/kowalski.bash loop
```

Do not invoke this alongside an automatically running loop. The shared client-operation lock refuses overlapping clients/evaluations.

At completion, the server stays available by default, with the loop result visible. `workflow.stop_server_on_complete` is the explicit alternative. Stop it before changing model or configuration.

To return to interactive startup after a plan experiment:

```bash
bash bin/kowalski.bash workflow startup serve --apply
bash bin/launch_kowalski.bash
```

The current `dev_root` remains the experiment workspace, so Claude can inspect the accepted artifact; change it deliberately while stopped when necessary.

## Retry and verification policy

This is the policy prepared for mixed execution:

```json
{
  "max_retries": 3,
  "max_resumes": 1,
  "retry_policy": {
    "direct_to_agent": true,
    "agent_to_direct": true,
    "outcomes": ["VERIFY_FAILED", "BAD_OUTPUT", "FORMAT_ERROR", "OUTPUT_LIMIT", "CONTEXT_LIMIT"],
    "max_switches": 1
  }
}
```

These fields are in `llmstack_config.json`; a task may override `retry_policy` with the same validated fields. A switch consumes the next bounded attempt; it is not an uncounted nested generation. Git rollback precedes switching, and the same model/context/memory envelope remains selected.

`mode`, `strategy`, `file`, `context`, `verify`, `expect`, `require_change`, `on_format_error` and `loop_strategy` retain their original roles. An agent-to-direct fallback requires a declared output file. Optional token-estimate budgets in the original runlog remain explicitly estimates, separate from native token usage.

**Safety distinction from the older transport:** a completed bad answer can switch executors. A timeout with uncertain inference, a dead worker, a memory breach or a damaged tool protocol does not automatically restart or retry. Direct output ending at the token ceiling is recorded but not appended indefinitely; it can fall back to a scoped agent edit when policy permits. Original WIP resume decisions are retained for cleanly returned `TIMEOUT`/`AGENT_ERROR` outcomes, not for an unknown running native request.

Optional review remains advisory as documented in the original source. For this Pac-Man comparison, the supplied deterministic browser checks and task risk policy are the acceptance mechanism; LLM review defaults off.

## Backend interchangeability, not a two-name special case

The managed registry now accepts the existing `mlx`, `dflash` and `turboquant` types in addition to `mlx_packed` and `llamacpp_iq2`. It does not require exactly two aliases. Selection, supervisor, retry engine, dashboard and evaluation paths use the configured registry entry, not a branch testing whether the name contains Bonsai or Qwen.

Existing additional entries are retained by the configuration updater. In a managed entry, use the existing **local checkpoint path** and its actual `runtime_python` or native executable; preserve the Hub identity in `source`. For DFlash include its local draft path. This path does not automatically fetch a missing Hub model or borrow another environment. The pinned text-tokenizer and native support must pass preflight for that actual runtime.

A generic ordinary MLX entry has this shape (replace the paths with real existing ones before selecting it):

```json
{
  "type": "mlx",
  "target": "/absolute/path/to/existing-4bit-model",
  "runtime_python": "/absolute/path/to/its-venv/bin/python",
  "source": "publisher/exact-checkpoint",
  "ram_required_gb": 16,
  "temp": 0.2,
  "top_p": 0.95,
  "top_k": 20
}
```

Add it under `models` in the same common file, stop/select/start normally, and use the unchanged plan. The old registry's declared 48/56 GB models are not deleted, but are **not admitted by the 16 GB policy**. A nominal 16 GB host requirement is not incorrectly treated as 16 GB of model-process memory; payload and observed-process checks remain separate.

The old bigger-machine presets are overridden in the derived runtime view by this experiment's fixed cache/concurrency/context settings. Compatibility at the registry/interface layer does not prove every old checkpoint or CLI version works within 16 GB. Unsupported native flags fail visibly; no runtime upgrade or silent flag removal occurs.

## Compare and retain evidence

Run one fresh plan per model and mode. After stopping the server, select the other model and create the same plan mode again before launching: otherwise an already completed plan correctly has nothing left to do.

Loop artifacts live under the configured state directory's `loop-results/<timestamp>-<model>/`. They contain the actual model/session/config digest, original plan, attempt events, whole responses, verification outputs, and final result. Accepted code is in that experiment's `workspace/index.html` and its Git history. Runtime logs and resource observations remain session-specific.

Compare **accepted milestones, verification errors and attempts first**, then elapsed time and peak charged memory. Label results **M2 Pro host / 16 GiB target policy**, not physical M4 measurements. Earlier timings from this host must not be relabelled M4 results; there is no valid simple token-rate conversion between the two chips.

The existing Raschka evaluation commands attach to the same selected session and Headroom route. They remain a different task suite from Pac-Man. No successful model score is bundled.

## Validation and limits

See [WORKFLOW-VALIDATION.md](WORKFLOW-VALIDATION.md) for the executed test counts and evidence. Tests exercise the real Supervisor, Git operations, manager, gateway, dashboard and verification subprocesses, with explicit synthetic native/Claude/Headroom endpoints. A separate Chromium test executes the real checker against a hand-written reference fixture and rejects wrong scoring. The fixture is marked synthetic and never counted as a model-generated game.

**No live Bonsai, Qwen, Claude Code, real Headroom compression, macOS allocation enforcement or M4 run was executed in this container.** The source interfaces and shared control path have been exercised; the next run on your machine is the acceptance test for the real components. The optional watchdog/full historical suite is not claimed to run when its declared dependency is absent.

### Primary implementation references

- [Original workflow explanation](docs/original-workflow-reference/LOOP.md) and [source hashes](docs/original-workflow-reference/source-hashes.json).
- [Original Headroom configuration and behavior](docs/original-workflow-reference/HEADROOM.md).
- [MLX evaluation-memory guideline](https://ml-explore.github.io/mlx/build/html/python/_autosummary/mlx.core.set_memory_limit.html).
- [Headroom proxy upstream configuration](https://github.com/chopratejas/headroom/blob/main/headroom/proxy/server.py): upstream URL, offline controls, reported counters and Kompress fallback distinction.
- [llama.cpp server options](https://github.com/ggml-org/llama.cpp/tree/master/tools/server): native fit/cache/context options; actual installed build is checked.
- [Claude gateway protocol](https://code.claude.com/docs/en/llm-gateway-protocol): the previously implemented capability negotiation remains active.
