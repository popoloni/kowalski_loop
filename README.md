> **oMLX integration:** explicit external backend, native token contract and separate 64/16 GiB context profiles. See [OMLX-INTEGRATION.md](OMLX-INTEGRATION.md) for the original integration review. The optional three-loop engine and its Wordfreq fixture are described below; native acceptance of that new workflow is a separate result.

> **Current Spark Run experiment:** this Mac has **64 GiB unified memory**. Native Qwen3.6-35B-A3B-4bit runs through oMLX with its configured DFlash drafter, Headroom and the 64 GiB controller profile. The historical 16 GiB profiles below are compatibility experiments, not this host's capacity or the current run's limit. See [the three-loop setup](#optional-three-loop-engine-wordfreq-and-spark-run-2d) and [terminal replay instructions](../runs/spark-staged-20261129T214829Z/REPLAY.txt).

> **Latest integration: 2.13 model-catalog restore.** The verified original Kowalski registry (7 models) is restored alongside `bonsai-ternary` and `qwen38-iq2s`; no Empero model is added. See [MODEL-CATALOG-RESTORE.md](MODEL-CATALOG-RESTORE.md).

> **Historical integration: 2.9 original workflows.** Read [ORIGINAL-WORKFLOWS.md](ORIGINAL-WORKFLOWS.md). That experiment used the two quantized models with the original plan/agent/direct/retry engine and a fixed 16 GiB target policy. It does not describe this Mac's physical memory or the current Spark Run profile.

> **Managed direct experiment (2.8):** [Pac-Man MVP plan, configuration and comparison](DIRECT-PACMAN.md). Uses the same `llmstack_config.json` and dashboard, without Claude Code.

# Kowalski — one configuration, one monitored local session

**Update 2.2 — Bonsai token-count correction.** Read [TOKEN-COUNT-FIX.md](TOKEN-COUNT-FIX.md). The shared configuration, approved checkpoint, runtime versions and limits are unchanged.


> **Audit build 2.1:** monitoring fixes, backend-specific response replay and a live read-only `dashboard --verify --json` check are documented in [DASHBOARD-AUDIT.md](DASHBOARD-AUDIT.md). The validation figures below are the original 2.0 record; the current audit report records the additional checks.

This edition keeps the **original Kowalski multi-backend registry** and adds the two compact 16 GB candidates to the same normal launcher and dashboard. Choose a model in `llmstack_config.json`, start normally, then attach Claude Code, the original unattended supervisor, or the evaluation runner to the same session.

The restored original catalog contains DFlash Qwen3.6-27B, DFlash Qwen3.6-35B-A3B, DFlash Ornith-35B, DFlash/MLX Gemma, MLX Ornith and TurboQuant Qwen3.6-35B-A3B entries. The **packed ternary Bonsai** and **Qwen3.8 IQ2_S** entries remain as the compact 16 GB candidates. Model availability and resource admission are separate: restoring a registry entry does not claim that the larger original checkpoint fits a 16 GiB policy. No Empero model is included.

## Install and choose

```bash
bash bin/install_kowalski.bash
bash bin/kowalski.bash model list
```

Select Qwen:

```bash
bash bin/kowalski.bash model use qwen38-iq2s
```

Or, after reviewing the packed Bonsai loader, select and approve its exact hash once:

```bash
bash bin/kowalski.bash model use bonsai-ternary --accept-checkpoint-code
```

Do not select both; the last deliberate choice becomes `active_model` in the common configuration. Review `dev_root` and model runtime paths in that file.

## Start normally

```bash
bash bin/launch_kowalski.bash
```

The manager starts one backend, the authenticated gateway, automatic synthetic tool-round-trip checks, and the **existing dashboard** when attached to a terminal. Leave it running. A failed gate remains a failure; no model is silently substituted.

A separate dashboard is optional:

```bash
bash bin/launch_dashboard.bash
```

## Attach Claude or an evaluation in Terminal B

```bash
bash bin/launch_claude.bash
```

The model, endpoint, context and workspace are taken from `llmstack_config.json`; the client must match the running session. For the reviewed evaluation fork, fetch source explicitly and review it before accepting code execution:

```bash
bash bin/kowalski.bash fetch-evals
bash bin/kowalski.bash eval list --accept-suite-code
bash bin/launch_llmstack_evals.bash reasoning --accept-suite-code
```

Run commands separately and inspect results. Speed and the Claude coding problem pack are described in the full guide; the latter executes candidate Python and requires a disposable account/VM without secrets.

## Stop and switch

Exit the client/evaluation, then stop the manager normally:

```bash
bash bin/kowalski.bash stop
```

You can also press Ctrl+C in the owning terminal. Only owned native/dashboard children are stopped. The configuration cannot be switched under a live session. Configuration drift, stale-session requests and worker failures are surfaced in the dashboard.

## Complete profiles and component switches

Profiles are full snapshots inside the same [llmstack_config.json](llmstack_config.json). A switch restores the complete model registry, ports, context, memory policy, workspace and component flags. The profile catalog stays available, and one previous complete runtime snapshot is recorded atomically for reversal. There is no residual merge from the outgoing profile.

While stopped, save the current setup and inspect alternatives:

```bash
bash bin/kowalski.bash profile save before-omlx
bash bin/kowalski.bash profile list
bash bin/kowalski.bash profile show before-omlx
bash bin/kowalski.bash profile diff omlx-64g
bash bin/kowalski.bash profile diff omlx-16g --from omlx-64g
```

Prepare each oMLX configuration without activating it. These commands only save complete profiles; they do not contact oMLX or load a model. Omit `--apply` to preview the saved proposal, and use `--replace` explicitly to overwrite an existing profile name.

```bash
env/bin/python -m llmstack.tools.configure_omlx --profile local-64g --save-as omlx-64g --apply
env/bin/python -m llmstack.tools.configure_omlx --profile local-16g --save-as omlx-16g --apply
```

Review a switch, then apply it deliberately; `back` restores the immediately previous complete runtime configuration and can be used again to return to the newer one:

```bash
bash bin/kowalski.bash profile use omlx-64g
bash bin/kowalski.bash profile use omlx-64g --apply
bash bin/kowalski.bash profile back
bash bin/kowalski.bash profile back --apply
bash bin/kowalski.bash component list
bash bin/kowalski.bash component set headroom off
bash bin/kowalski.bash component set headroom off --apply
```

`use`, `back` and component `set` default to preview. All writes share the session lifecycle lock and check both outgoing and incoming managed ports. `model use` selects a unique saved full profile for that model when available; ambiguous profiles require `profile use`. A switch to or from oMLX requires a complete saved profile or a matching previous snapshot, so oMLX context and component settings cannot silently leak into the returning backend.

The component list maps real flags to their effects: Headroom compression, dashboard autostart, startup probe, resource monitoring, the standalone direct benchmark, restored-loop autostart, agent-edit permission, verification permission, advisory review and Claude compaction. Dashboard off leaves telemetry active; direct is the separate benchmark, while restored-loop executors are selected by task mode. Automatic loop startup requires the probe, resource policy, approved workspace and verification permission; agent tasks separately require edit permission. Local 16/64 GiB contexts and restored workflows require resource monitoring. Thinking defaults to off and can be configured explicitly for oMLX with the reasoning command below. Native token admission, tool gates and session ownership remain mandatory. A toggle never grants another component's permissions implicitly.

## Optional three-loop engine: Wordfreq and Spark Run 2D

`workflow.engine` selects the orchestration engine in the same [llmstack_config.json](llmstack_config.json). Its default, `supervisor`, retains the original plan/continuous/watch/supervised scheduling. The optional `three_loop` engine runs ordered milestones: L1 edits through restricted Claude file tools, L2 checks the candidate with external tests and owns retries/checkpoints, and L3 drafts and checks a new memory store after each accepted milestone. It shares the managed session, gateway, model, resource checks and dashboard; it never runs a second Supervisor underneath L2.

L3 allows at most two learning attempts per milestone. Its checker cites source IDs and line ranges instead of copying requirement quotations. Kowalski resolves those references to the original text, rejects unknown or stale references, removes only the cited conflicting memory lines, and checks the resulting memory again. Each attempt permits at most three strictly shrinking filtering rounds: one draft and up to four full-specification checks, all charged to the existing native budget. Empty memory, remaining contradictions or exhausted budgets block adoption. The audit preserves each removed line's original coordinates and each intermediate store hash. This avoids rejecting an otherwise valid review merely because the model changed Markdown punctuation while quoting a requirement.

After a rejection, the next attempt receives bounded excerpts of the rejected proposal and all checker responses, when present, together with the recorded rejection reason. Optional feedback excerpts shrink further if needed to fit the role prompt; their original hashes and omission counts remain, and the complete specification and current store are retained. Those excerpts are untrusted feedback. The learning model must revise its proposal and may omit optional disputed lessons while retaining useful independent lessons; it does not have to accept a reviewer's allegation as true. Hashes tie feedback to the same milestone, specification, active memory and recorded audit. Exhausting learning attempts prevents milestone promotion even when the code passes its browser checks.

The fixtures include [Wordfreq](examples/three-loop/wordfreq/threeloop.json), with three milestones and 15 tests, and [Spark Run 2D](examples/three-loop/spark-run-2d/README.md), with the six classic-game milestones. Selecting this engine does not change the selected model, backend, context or memory limits. Keep these recorded for each experiment; an explicit model change starts a separately identified retry. Integration tests use fixture executors; native completion requires a recorded model run and independent acceptance evidence.

The [paired validation runner](llmstack/tools/run_three_loop_validation.py) freezes the controller and fixtures, forks a worker process, and waits for its terminal result. It first runs the complete Wordfreq example independently on Qwen3.6 and Qwen4. **Both must pass before any Spark attempt starts.** Each model then starts Spark M1 from its documentation seed and advances through M6 only after its own cumulative tests, L3 learning and automatic image gate pass. Every coding attempt uses a fresh conversation capped at 12 turns. Failed runs, reservations and budgets are preserved; the worker never edits a candidate or restarts external oMLX. The command journal and replay instructions record the actual profiles and outcomes.

Sampling now follows the common configuration through the Anthropic bridge and native oMLX request. Missing client fields use the configured model values; explicit numeric overrides are validated. The recorded `submitted_sampling` fields include temperature, top-p, top-k, min-p, presence, repetition and frequency penalties. Native per-model forced sampling is refused because it would override those requests. Submitted values are observable evidence; they are not a server-side sampler echo.

Reasoning is an explicit setting for the oMLX adapter. While the managed session is stopped, preview a change and apply it with:

```bash
bash bin/kowalski.bash reasoning on --budget-tokens 2048 --output-tokens 8192
bash bin/kowalski.bash reasoning on --budget-tokens 2048 --output-tokens 8192 --apply
bash bin/kowalski.bash reasoning off --apply
```

The default remains `thinking_mode: "off"`. On mode requires a positive `thinking_budget_tokens` smaller than the total output budget. Reasoning and the final answer share that output allowance. The `local-64g` profile permits explicitly configured output up to 16,384 tokens; its default stays 4,096. Counting and generation use the same thinking template options and complete assistant reasoning history. The bridge preserves native reasoning as local thinking blocks and checks their integrity on subsequent turns. A host relay must use the same reasoning policy as its controller. Screenshot review uses a separate explicit off-mode host profile on the same native model.

The [context diagnostic](llmstack/tools/check_omlx_context.py) tests distant exact facts, repeated-prefix reuse, tool calls and a changed suffix in at most four requests per condition. A controlled Qwen3.6 comparison changes only TurboQuant's enable flag and checks restoration afterward. Qwen4's QSA cache is excluded from TurboQuant by the installed oMLX runtime, even when the UI flag is enabled. Configuration and activation evidence are recorded separately. TurboQuant is lossy KV compression; a passing bounded diagnostic does not establish unchanged quality for every prompt.

Spark Run 2D uses the same three-loop engine with a browser verifier: Node.js, Playwright and Chromium execute the checks after each file-editing attempt and retain screenshots. For the paired Qwen experiment, each selected model also reviews actual desktop and phone screenshots automatically, as requested. This replaces the manual visual-review step for that experiment; it does not claim human approval. The fixed browser/pixel criteria remain required. This fixture covers the classic 2D game only; 3D cameras and OVERFLOW are outside its specification. See its README for dependencies and commands.

For a phase-by-phase build, use the [cumulative Spark contracts](examples/three-loop/spark-run-2d/stages/README.md): M1 first, then prepare each next stage from the independently accepted previous product. A partial M1 candidate may be continued as M1 with recorded provenance; it never qualifies as an accepted seed for M2. Each run freezes its cumulative browser checks and stage-specific context budget; the model stays the same throughout.

For an installed vision-capable oMLX checkpoint, set `text_only: true` on the **coding route** in both the controller and host relay. This explicitly permits the native `vlm` engine and locally installed Hugging Face cache snapshots while retaining exact model/tokenizer path checks and rejecting multimedia requests on that route. For `mlx-community--Qwen3.6-35B-A3B-4bit`, keep the existing DFlash configuration in oMLX itself; it is not a separate Kowalski DFlash process. Confirm a fresh drafter-attachment log and speculative decode activity during native execution before claiming DFlash is active.

The separate [capture helper](examples/three-loop/spark-run-2d/capture-vision.mjs) records real title and playing screens without mutating debug state. The host command `env/bin/python -m llmstack.tools.check_spark_capture` reviews a blank negative control first, then four candidate images, using the selected installed model. It saves hashes, model/configuration evidence, native usage and structured observations. A failed, ambiguous or malformed result blocks promotion. Run it only after coding has stopped and native work is known idle; it makes at most five serial image calls, with no automatic retries. Each image is limited to 2 MiB and 1024 pixels per side, and each response to 512 tokens. Images go directly to native oMLX: its installed `/v1/tokenize` endpoint rejects image content, so this path does not claim exact image-token admission or use text compression. The image gate currently checks visible foundation layout and HUD; later gameplay behavior remains the browser verifier's responsibility. The phase runner must require both browser acceptance and this separate visual gate before preparing the next stage.

The paired validation uses the host's **64 GiB unified memory** and the `local-64g` profile: both models have an explicit 49,152-token context, 8,192-token output allowance, 2,048-token reasoning budget, 50 GiB native limit and 8 GiB OS reserve. Historical M2/M3 experiments used 32,768 context tokens and later stages used 49,152, with 4,096 output tokens and reasoning off. The separate 16 GiB compatibility profiles elsewhere in this repository do not apply. Native oMLX also has its own memory guard; its balanced policy retains a dynamic reserve and prefill protection. Headroom below is the request-compression component, separate from memory reserved for the OS.

The `local-64g` default remains 32,768 context tokens; 49,152 requires explicit configuration and actual native admission. The recorded M4 V15 run completed a request with 32,729 input tokens plus a 4,096-token output reserve and 128-token admission margin: a 36,953-token envelope under the 49,152 limit, with zero native token-count delta. This establishes native operation under the later-stage profile with an envelope exceeding 32,768; the input itself remained below 32,768, and the full 49,152-token capacity has not been tested.

Headroom is a component of this same managed session. Enable it in the selected Qwen profile while stopped (`component set headroom on --apply`), and set `headroom.executable` to the installed runtime available to that controller. The native path is gateway → local Headroom → authenticated private guard → oMLX. The guard counts the transformed request with the native tokenizer and rejects changes to model, output budget, tool definitions or `tool_choice`. The proxy must support `--no-ccr-inject-tool`, `--no-ccr-marker` and `--no-read-lifecycle`: the restricted client has no retrieval handler, and a failed Edit must not cause its previous Read to be discarded as stale. Structural/code compression remains enabled; the separate learned compressor stays disabled.

Use `env/bin/python -m llmstack.tools.check_headroom_route` from the controller configuration directory before the retry. This proves local routing with a synthetic response, not compression savings or game acceptance. Measure compression separately with the same native tokenizer before and after transformation; recent code reads may stay unchanged. Headroom does not shrink Claude's internal transcript or repair an unsupported tool call. Keep each stage's browser acceptance and automatic visual-review result separate from proxy metrics.

Populate Headroom's tokenizer cache during runtime setup, before entering its offline route. For the tested `headroom-ai[proxy,code]==0.27.0` runtime, preload `cl100k_base` and `o200k_base` with its own Python interpreter and use the same persistent `TIKTOKEN_CACHE_DIR` when starting Kowalski. Missing tokenizer assets can make Headroom forward an unchanged request with `x-headroom-compression-failed: true`; Kowalski treats that header as an error, including during the startup route check. A live-request error can arrive after native inference has run, so it must not trigger an automatic replay.

While stopped, save the complete current profile before preparing a separate Wordfreq profile. In the common configuration, use a new disposable run directory outside this checkout and outside the frozen example directory. The candidate must be exactly `run_dir/workspace`. For example, the following fields belong in the common configuration; retain the selected model and its other reviewed settings:

```json
{
  "dev_root": "../runs/three-loop-wordfreq/workspace",
  "loop_mode": "plan",
  "workflow": {
    "engine": "three_loop",
    "startup": "serve",
    "workspace_approved": true,
    "allow_agent_edits": true,
    "allow_verification_code": true,
    "stop_server_on_complete": false,
    "three_loop": {
      "project_config": "examples/three-loop/wordfreq/threeloop.json",
      "run_dir": "../runs/three-loop-wordfreq",
      "max_run_seconds": 7200,
      "max_native_calls": 200,
      "max_total_tokens": 2000000,
      "max_attempts": 4
    }
  }
}
```

Set the approval flags only after reviewing the workspace and verifier. All six `three_loop` fields are required. Limits must be positive integers: up to 86,400 seconds, 10,000 native calls, 100,000,000 total tokens and eight attempts per milestone. The engine default and example remain four attempts; a larger limit must be explicit. Every native request, including Claude's individual tool turns and L3 calls, is admitted against the shared run budget. Resume retains spent tokens/calls and elapsed wall time, including downtime. Legacy USD fields in the borrowed example do not control billing or admission. Read/Edit/Write/Glob remain the default file tools. `claude.tools` can explicitly add the read-only `Grep` tool; Bash, network tools and delegation remain unavailable. This keeps the same restricted launcher and immutable-file rules. Search known workspace paths with `output_mode="content"`, `-n=true` and `head_limit=20`, then read only relevant ranges. The Read limit below does not cap Grep output.

`claude.max_turns` accepts explicit integers from 1 to 48; its default remains 12. Increasing the client turn limit does not increase the shared native-call, token, elapsed-time or milestone-attempt budgets.

Optional `claude.read_max_tokens`, for example `2000`, requests a default client `Read` limit through `CLAUDE_CODE_FILE_READ_MAX_OUTPUT_TOKENS`. It must be a positive integer. Kowalski removes inherited overrides; omitting the field leaves the client's default, and each invocation records the configured value. A model-free loopback probe of installed Claude Code 2.1.332 with a synthetic token counter observed a shortened whole-file view at `1500`, an explicit error for an oversized `offset`/`limit` range, and a successful ten-line range; the default control returned the complete file. This is a protective default, not an absolute bound: [Claude Code's large-file contract](https://code.claude.com/docs/en/tools-reference#large-files) permits `allow_large: true` to exceed it using remaining context. Native tokenizer admission remains authoritative. The setting does not enable compaction or increase model output or attempt limits.

For the tested Qwen route, request bounded `Read` ranges with explicit `offset` and `limit`. Claude Code's oversized whole-file path adds a mid-conversation system notice, which this model's message contract rejects; the gateway preserves that rejection. Oversized explicit ranges return an ordinary tool-result error. The default limit does not make unbounded reads compatible with this route.

A definitive Claude `error_max_turns` or confirmed local `Prompt is too long` context stop can hand the candidate back to L2 as `bounded_handoff`. The context case requires the exact structured terminal result and matching synthetic client error; a remote API rejection or another blocking condition does not qualify. Both cases require a completed client invocation, an unchanged healthy session, explicitly idle inference, no pending native reservation and no tool-contract block. The adapter's `ok` then means the attempt is safe to verify; it does not certify the implementation. L2 accepts only if every test in the cumulative milestone scope passes. Otherwise it applies its existing attempt limit, feedback, best-state rollback and stagnation policy. The original client stop and all consumed tokens/calls remain recorded. The adapter never retries the invocation itself, and timeouts, transport uncertainty, tool-contract failures and exhausted run budgets are not converted into this handoff.

L2 protects every passing criterion in the verified checkpoint, including passes acquired within the current milestone. A higher total cannot compensate for losing one of those passes. L2 can retain a changed candidate when the executor succeeds and independent verification confirms exactly the same set of passing criteria. The snapshot, content hash and failure feedback are updated together; attempt history records `retained_equal: true` and `improved: false`. This still counts toward stagnation: plateau counters, attempt limits and usage budgets are unchanged. An executor error or an unverified edit cannot qualify. Retaining partial repairs does not accept a milestone or bypass learning and visual gates.

When L2 discards a changed candidate and restores the checkpoint, the next L1 also receives a separate historical report capped at 2,000 characters. It identifies current-milestone criteria gained and lost by that candidate, prioritizes regression diagnostics, and records the candidate, checkpoint and source-report hashes. It explicitly states that the discarded edits are absent from the restored workspace. This feedback does not change the selected work item or acceptance criteria. An earlier-milestone failure still present in the checkpoint receives a bounded repair assignment for one named criterion.

A project may optionally define ordered `agent.work_items` to divide a large milestone into smaller coding assignments. Each item has `id`, `title`, `milestone`, `criteria` (existing criterion IDs) and `instructions` (strings). L1 receives the first item with a currently failing criterion, its focused instructions and its relevant failures; the shared rules still apply. Earlier-milestone failures take priority with a bounded named-criterion repair. These items control the prompt only: every attempt still runs the complete cumulative verifier, and milestone acceptance, L3 learning, visual review and budgets remain unchanged. The Spark M3 preparation uses separate target, movement, schedule, release and collision assignments so a local model can edit one subsystem before its context fills.

For existing source files, a project can opt into `agent.execution_mode: "direct_patch"` with an explicit `agent.patch_files` list such as `["js/engine.js"]`. The default remains `"claude"`. This path sends the assignment, authoritative specifications and numbered source snapshots in one request through the same managed model gateway, including Headroom and native budget admission. It avoids spending repeated tool turns rereading the files. The model returns JSON edits containing `path`, `start_line`, `end_line` and `text`. The controller binds that response to the original snapshot and records and checks its SHA-256 hashes itself; the model does not copy checksums. Only listed existing files can change; hidden paths, symlinks, specification files, overlapping ranges, changed source bytes, malformed or truncated responses and no-op patches are refused. Bundles are limited to 12 files and 60,000 source characters; native token admission still decides whether the complete request fits. The controller checks that inference has settled before applying changes, stages replacements and restores originals if a commit fails. An unresolved native request or failed restoration stops automatic continuation. A valid applied patch proceeds to the full independent verifier; it does not establish milestone acceptance. L3 learning and visual review remain separate gates, and all requests consume the same run budget.

Direct-patch projects may explicitly set `agent.patch_prompt_format: "literal"`; the default stays `"json"`. The literal format includes the complete specifications and numbered sources in UTF-8 blocks with explicit byte lengths, preserving Unicode, original line endings and unterminated final lines while avoiding JSON string escaping. It does not change the response schema, editable files, model settings or acceptance gates. Each attempt saves the exact user content submitted to the managed gateway as `patch-request.txt`, with format, byte count and SHA-256 in `patch-request-metadata.json`; the structured `patch-input.json` and separate source-binding audit remain available. These records precede any Headroom transformation. Source integrity checks still use the trusted snapshot. Smaller text does not prove token fit: the gateway must count and admit the complete native request. Existing frozen runs retain their recorded format.

`max_run_seconds` limits inference admission using elapsed wall time and sets the remaining timeout available to model roles; it is **not a hard wall-clock cap for the entire command**. A timeout does not prove native cancellation, and uncertain completion blocks further calls. Verification has a separate `verify.timeout_s` limit: the Wordfreq configuration allows up to 120 seconds per verifier invocation, including final verification. Verification can therefore finish after the inference deadline. Resuming an already completed run re-verifies its saved product without making new model calls.

Inspect the fixture before model execution, then start the normal managed session and use Terminal B:

```bash
bash bin/kowalski.bash three-loop check
bash bin/launch_kowalski.bash
# In Terminal B, after the managed session is ready:
bash bin/kowalski.bash three-loop run
bash bin/kowalski.bash three-loop status
bash bin/kowalski.bash three-loop resume
```

`check` executes the approved verifier on a temporary seed copy with zero model calls. Its failing baseline tests describe the work to implement; a successful check command does not certify a completed product. `run` requires a new run; `resume` requires saved state and refuses unresolved inference or changed frozen inputs/budgets. The existing `loop` command dispatches to the selected engine too. Use `status` to read the saved result without starting a session. The dashboard shows L1/L2/L3 activity, milestone progress, active memory store, native usage and caps. Logs, budget records, checkpoints and verified product stay under the run directory, outside the editable candidate.

For this machine's Qwen3.6/DFlash/Headroom experiment, the [exact command journal](../runs/spark-staged-20261129T214829Z/COMMANDS.txt), [terminal replay instructions](../runs/spark-staged-20261129T214829Z/REPLAY.txt) and [M1 replay script](../runs/spark-staged-20261129T214829Z/replay-qwen36-spark-v2.sh) are saved beside the run evidence. The script creates fresh named fixtures and a frozen controller, allows up to 16 coding turns per attempt, then requires all 12 M1 browser checks, L3 memory acceptance and the automatic image gate. The [stage replay script](../runs/spark-staged-20261129T214829Z/replay-qwen36-stage.sh) prepares one subsequent milestone only when its predecessor has complete, unchanged acceptance evidence. These scripts use existing local dependencies and credentials; they perform no downloads or cloud inference. Local Qwen still performs coding and image review, but no chat assistant is needed to run the commands. The journal starts when recording was requested and includes diagnostic commands; use the ordered replay instructions instead of executing the entire journal blindly.

The M4 V15 run `qwen36-dflash-m4-persistent` passed all 52 frozen browser criteria, L3 learning and the automatic visual gate. A subsequent [strengthened AC4.3 check](../runs/spark-staged-20261129T214829Z/ac43-walkability-attempt06.json) found a frightened scout entering a wall in its final immutable snapshot. The original passes remain historical evidence; current M4 acceptance requires a fresh M4 run or continuation with the strengthened verifier and all outer gates before M5 can proceed.

Return by switching back to a saved full profile. A supervisor configuration must omit `workflow.three_loop`; this prevents silently ignored settings. The existing `workflow pacman` command explicitly prepares a Supervisor plan and records the complete previous configuration for rollback.

Reference helpers and fixtures are adapted from [loopeng4aiagents](https://github.com/popoloni/loopeng4aiagents/tree/cd4baee43c8ce6149dad16d0c0aab8b2bd151f60/3-loop), pinned to `cd4baee43c8ce6149dad16d0c0aab8b2bd151f60`, under [Apache-2.0](llmstack/three_loop/reference/LICENSE); see [provenance](llmstack/three_loop/reference/PROVENANCE.json). The verifier's local `{artifacts}` placeholder names a persistent directory outside the temporary candidate copy. Native role execution uses the configured Kowalski gateway, with no cloud fallback.

## Documentation

[Complete quickstart](UNIFIED-QUICKSTART.md) · [Implementation map](UNIFIED-IMPLEMENTATION.md) · [Validation record](UNIFIED-VALIDATION.md)

**Flows and backends.** Two flows exist: the managed flow (`runtime_mode: managed_local`; gateway, no CCR; the only one with oMLX and three-loop) and the legacy CCR flow. Which backend types work in which flow, and how to run each, is in [LOCAL-THREE-LOOP_README.md §1.1](LOCAL-THREE-LOOP_README.md#11-flows-and-backends-what-works-with-what) (Italian: [LOCAL-THREE-LOOP_LEGGIMI.md](LOCAL-THREE-LOOP_LEGGIMI.md)).

Only `llmstack_config.json` is configuration. Session/provenance/result JSON files are evidence, never replacement settings. The older `llmstack m4`/`launch_m4.bash` names are compatibility aliases only; they do not create or load a separate config.

Older articles in `docs/` and legacy backend modules are retained as historical material. For restored original aliases, managed mode resolves their original Hugging Face IDs only from an existing local cache and requires a compatible local legacy runtime; it does not download or install them automatically. New physical-Mac inference and live Claude/Raschka scores are not pre-populated; inspect the actual on-machine results.
