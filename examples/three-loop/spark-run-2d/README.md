# Spark Run — classic 2D fixture

This example freezes six milestones from the original Spark Run specification: foundation, Spark movement/collection, drones, overload, progression, and the shell/audio/input/accessibility. It retains the original 80 classic criteria and adds four browser/pixel checks under M6, for 84 criteria. The [specification](spec/SPEC.md) and [map](spec/maze.txt) are authoritative; the [seed](seed/README.md) contains instructions only, with no implemented game.

The fixture uses the model selected in the controller configuration. The current separately recorded retry uses native oMLX `mlx-community--Qwen3.6-35B-A3B-4bit`, its installed DFlash drafter, Headroom and the 64 GiB host profile. Earlier Qwen3.8 results remain separate evidence. The example does not select a cloud model. L1 uses Read/Edit/Write/Glob; an external operator-owned Node/Playwright verifier runs the browser. No shell tools are enabled for the model. Node and Playwright/Chromium must already be installed in the controlled verification environment; the game itself uses no dependencies or network requests.

For sequential builds, use the [physical stage contracts](stages/README.md) and [stage preparer](prepare_stage.py). M1 contains only foundation requirements; subsequent stages add requirements cumulatively and start from the previous independently accepted product. The tested model, 32k context and 4096-token output limit remain unchanged. Read each required specification range once and keep each file-writing call below 80 lines and approximately 5,000 characters.

```sh
python examples/three-loop/spark-run-2d/prepare_stage.py --stage M1 --out /absolute/new/fixtures/M1
# Only after M1 completes and its browser evidence has been reviewed:
python examples/three-loop/spark-run-2d/prepare_stage.py --stage M2 --out /absolute/new/fixtures/M2 --previous-run /absolute/run/M1
```

Point the controller at the prepared project's `threeloop.json` and a fresh run directory for each stage. The preparer rejects an incomplete predecessor, failed or mismatched acceptance rows, and a modified product; it never seeds from an unverified workspace. The controller re-verifies prior milestones before accepting them without another model edit. Current-stage attempts still run cumulative regression checks. Preparation does not launch inference or automatically advance stages.

The managed file-tool client denies writes to the installed specification and companion files while allowing reads. The controller also compares their bytes before and after each attempt. Keep the client turn limit short enough to return unfinished candidates to the independent verifier; a bounded handoff does not establish acceptance.

The [full project configuration](threeloop.json) runs the entire stable acceptance matrix. Prepared stage configurations pin the verifier to their cumulative prefix: 12, 24, 41, 52, 64 and 84 checks. The original deterministic checks use real browser execution and debug setup; the added M6 pixel checks inspect actual canvas pixels, while separate desktop and phone playtests drive real keyboard/touch controls without state-changing hooks. Every stage also captures diagnostic desktop and phone screenshots outside the candidate workspace. Diagnostic captures alone are not acceptance tests. The Qwen3.6 experiment replaces manual visual review with the separate automatic image gate below; machine acceptance never claims human approval.

The M1 timing assertions in [AC-1.7 and AC-1.10](acceptance/m1.mjs) also verify that title waits for Enter while explicit ticks advance, and that ready lasts 120 ticks independently of time already spent on title. The real-time check waits on title before starting, verifies that its global tick still advances at 60 per second (±25%), and confirms ready is still active about one second after Enter before eventually reaching playing. This detects a stopped title clock or stale elapsed time shortening ready. These strengthen the existing criteria without changing their IDs, counts or authoritative specification; earlier 12/12 reports did not exercise these additional assertions. Pause interactions remain outside this M1 hardening.

The M2 [level-completion check](acceptance/m2.mjs) also verifies uninterrupted global ticks and exact 120-tick durations for both level completion and the next ready phase. A level change restores the maze and positions while preserving score and lives; it must not reset the clock as a new game does. This strengthens AC-2.10 under the same specification and criterion ID.

Future M6 verification also checks pause semantics under the existing IDs. [AC-6.3](acceptance/m6.mjs) requires 60 explicit paused steps to advance the global tick by exactly 60 while gameplay stays frozen. The desktop and phone playtests in [AC-6.19 and AC-6.20](acceptance/visual.mjs) wait one second during real-time pause and require the global clock to continue at 60 ticks per second (±25%), while entity positions, score, mode, overload and bonus timers remain unchanged. These are M6 checks, not new M2 requirements, and are not retroactively included in earlier frozen runs.

After coding stops, run [capture-vision.mjs](capture-vision.mjs) against the exact product, then run the native image checker on the host. Existing Node/Chromium dependencies must be available to the capture command. The direct host model configuration must use the explicit Qwen3.6 model ID and existing private authentication file.

```sh
node examples/three-loop/spark-run-2d/capture-vision.mjs --game /absolute/run/M1/product --out /absolute/new/captures --stage M1 --negative-control
env/bin/python -m llmstack.tools.check_spark_capture --model-config /absolute/host-model.json --capture-manifest /absolute/new/captures/manifest.json --output-dir /absolute/new/review --relay-state /absolute/host-state/relay-state.json
```

The checker first requires recognition of a blank control, then reviews four desktop/phone title and play screenshots serially. It records native usage, image hashes and observations; malformed, inconclusive or uncertain results fail closed without retries. Its visible-layout/HUD scope does not establish movement, timing, audio or later-stage gameplay. Require both the cumulative browser pass and the automatic visual pass before preparing another stage. The stage preparer itself checks browser acceptance; the outer runner owns this additional image gate. Image calls are bounded directly on oMLX and bypass the text-only coding/Headroom route because native image tokenization is unavailable.

Use the existing `workflow.engine=three_loop` configuration and `three-loop check/run/status/resume` commands described in the [main README](../../../README.md). Set project_config to this example's threeloop.json, choose a fresh external run_dir, and set dev_root to run_dir/workspace. Preserve a complete prior configuration profile before switching. The initial baseline is expected to fail because no game code is supplied. No native completion result is pre-populated here.

This adaptation uses [loopeng4aiagents](https://github.com/popoloni/loopeng4aiagents/tree/cd4baee43c8ce6149dad16d0c0aab8b2bd151f60/3-loop/examples/example_spark_run), pinned to commit `cd4baee43c8ce6149dad16d0c0aab8b2bd151f60`, under [Apache-2.0](../../../llmstack/three_loop/reference/LICENSE). See [PROVENANCE.json](PROVENANCE.json). No observed completed implementation was copied.

## 2.13 — carrying what is learned across attempts, rounds and runs

Controller revision `2.13-l3-carry` (recorded in each batch `result.json` as `controller_revision`). Every option below is
optional and absent by default; with all of them off, prompts and frozen digests are identical to 2.12
(`tests/three_loop/test_golden_2_12.py`). Acceptance still comes only from the independent verifier and the visual gate;
nothing learned or carried relaxes it, and no model-written text reaches a prompt unless it passed the memory pipeline
(dream, schema review, full-spec check, fail-closed adoption).

**Plan keys** (batch plan, `run_three_loop_validation`):

| Key | Default | Meaning |
|---|---|---|
| `l3_carry` | `false` | Seed each stage run from the cross-run L3 library and promote what runs adopt. |
| `l3_library` | `<runs root>/l3-library` | Append-only library, outside every batch. Layout `<project family>/<model>/vNNNN-<sha12>/`, hash-chained `index.jsonl`. The family is the project name without `-M<n>`. |
| `round_seed` | `predecessor` | `best_checkpoint` starts a retry round from the best checkpoint of the failed round (evidence digest, tree hash, no earlier-milestone failure and progress over the predecessor are all re-checked; otherwise it falls back and records why). `fresh`/`best` are accepted aliases. |
| `max_turns` | per profile | One value shared by all models, 12 to 60 (the common configuration allows up to 60). |
| `read_lines` | `40` | Read-range bound stated in the rules (10 to 400). Frozen with the fixture. |
| `engine_options` | none | Any of `attempt_digest`, `symbol_index`, `learn_from_failures`, `recheck_seed` (Booleans) and `noop_limit` (integer), written into each stage's `threeloop.json`. |
| `prompt_aids`, `max_rounds`, `resume_from`, `reuse_wordfreq`, `round_seed` | see QWEN4-VALIDATION-CHANGES.md | Earlier Qwen4 options. |

**Project config keys** (`threeloop.json`):

| Key | Default | Meaning |
|---|---|---|
| `progress.repeat_limit`, `progress.strategy_switches` | `2`, `1` | Now honoured by the engine (they were ignored before). `strategy_switches: 0` disables the build-to-repair switch. This changes behaviour for Spark, whose runner sets `repeat_limit=3`. |
| `progress.noop_limit` | `2` | Consecutive turn-capped attempts that saved nothing; then the stage escalates as `turn_budget_no_edits`. They never count as repeats and never switch strategy. |
| `memory.seed_store`, `memory.seed_gate`, `memory.seed_version` | absent | A seed store (plain folder of flat Markdown files) copied into the run, hashed into the frozen inputs. `seed_gate` is `accepted` or `failed_round` and selects the MEMORY header the model sees. |
| `memory.recheck_seed` | `true` when a seed exists | Full-spec check of the seed against this stage's SPEC before the first attempt; contradicting lines are filtered out; a failed check blocks the run. |
| `memory.learn_from_failures` | absent (off) | One dream over a stage that escalated (stagnation, attempt budget, no edits); recorded in `state.memory.failure_learning`, never in `log`; status and reason are unchanged. |
| `agent.attempt_digest` | absent (off) | From attempt 2, controller-observed facts about the previous attempt (stop kind, tool counts, files read and written, diffstat, kept or discarded, verifier delta; at most 1800 characters). |
| `agent.symbol_index` | absent (off) | With `workspace_map`, a bounded list of top-level definitions and line numbers per JavaScript file (touched files first). |

`python -m llmstack.tools.summarize_three_loop_runs <runs_root> --out <dir> [--until qwen4-offline-21]` writes
`batches.csv`, `stage_runs.csv` and `summary.md` without touching the archive.

## 2.14 — technical debt for criteria that will not move

Controller revision `2.14-technical-debt`. Off unless the batch plan sets `debt`; with it absent or `false`, behaviour,
prompts and frozen digests are identical to 2.13. `debt: true` uses the default thresholds below; `debt` may instead be an
object overriding any of the three thresholds (an empty object means all defaults). It exists for the case where a stage sits at "all but one or two criteria"
across rounds and the model cannot find the defect: the stage is closed as **`accepted_with_debt`** (never `accepted`), the open
criteria are carried to the next stage, and the run can no longer end as a plain success.

A stage job that **escalated** (`stagnation`, `attempt_budget_exhausted` or `turn_budget_no_edits`) may close with debt only when
all of these hold (`llmstack/three_loop/debt.py`, re-derived from the job's own evidence by `accepted()`):

- the stage is `min_stage` (default `M3`) or later, and every earlier milestone of the stage was accepted;
- 1 to `max_per_stage` (default 2) criteria are new failures, all of this stage's milestone; at most `max_total` (default 3)
  criteria are open in total (new plus carried);
- none of the new failures is of class `visual`, `hook-contract`, `dom`, `quality` or `real-play`;
- the failing set is **identical at the end of 2 consecutive rounds** of the stage (the earlier round is re-read from disk and
  its summary hash is part of the debt record, so a plan needs `max_rounds >= 2`);
- the visual gate then runs exactly as for any accepted stage; a visual rejection is a plain failed round, never debt.

Everything else is unchanged: frozen inputs and inventory hashes, the independent verifier, the evidence chain in `accepted()`
(it only tolerates the declared ids, nothing else), no automatic replay. The next stage's `threeloop.json` carries the ids in
`progress.debt_ids` (frozen with the fixture); the engine then accepts a milestone whose only failures are those ids **while they
are failing at its checkpoint**, so a repaired debt cannot be broken again, and it shows them in a "Technical debt" block
(verifier id, class and message, not instructions) instead of treating them as regressions or as the assignment. A debt is
repaid simply by passing: the stage then becomes a plain `accepted`.

| Where | Key | Meaning |
|---|---|---|
| batch plan | `debt` (absent = `false` = off) | `true` or an object turns the policy on. Object keys, all optional: `max_per_stage` (1-5, default 2), `max_total` (1-10, default 3, not below `max_per_stage`), `min_stage` (`M1`-`M6`, default `M3`). The thresholds are frozen in the batch manifest, and `accepted()` re-applies them when it re-derives a debt. |
| Qwen4 helper | `--debt on\|off`, `--debt-max-per-stage`, `--debt-max-total`, `--debt-min-stage` | Same as the plan key (`DEBT`, `DEBT_MAX_PER_STAGE`, `DEBT_MAX_TOTAL`, `DEBT_MIN_STAGE` in `retry_qwen4_m1.sh`). Default on with the default thresholds. |
| `threeloop.json` | `progress.debt_ids` (absent) | Written by the runner; at most 10 ids (engine ceiling, independent of the plan thresholds). Engine waiver described above; `summary.debt = {ids, open}`. |
| `result.json` | stage `status: accepted_with_debt`, `debt = {ids, opened, carried, basis, job_status}` | `basis` lists the earlier rounds that justify a newly opened debt. Final status `completed_with_debt` (worker exit code 3) when debt is still open after M6. |

Engine milestone steps record `reason: tests_passed_with_debt` / `initial_workspace_verified_with_debt` and `debt: [ids]`. The
summarizer reports `accepted_with_debt` separately from `accepted`.

## 2.15 — work-item rotation, honest lessons, optional embedded source

Controller revision `2.15-work-item-rotation`. Every option is optional and absent by default; with all of them off, prompts and
frozen digests are identical to 2.14. Nothing here gives the model a hint about the game: they change how the controller scopes,
budgets and records attempts.

**Why.** In a stage with several failing criteria, each attempt is scoped to the first work item that still has a failing
criterion. If that item's diagnostic is opaque the model reads for the whole turn budget, saves nothing, and every later attempt
and round is scoped to the same item again, so the other failing criteria are never tried (batch 30: 8 attempts and 3 rounds on
`M5-speeds-overdrive` while AC-5.8, 5.11 and 5.12 were never targeted).

| Key | Default | Meaning |
|---|---|---|
| `agent.rotate_work_items` | absent (off) | An attempt that does not improve the checkpoint counts as a stall for its work item (`step.item_skips`); the next attempt targets the failing item with the fewest stalls (ties in definition order). An improving attempt resets its item to 0. The no-edit limit (`progress.noop_limit`) and the repeat limit (`progress.repeat_limit`) become at least the number of still-failing work items, so each one gets a turn before the stage is declared stalled. History entries record `work_item`. Regression repairs are never rotated. |
| `memory.tool_aware_lessons` | absent (off) | The dream prompt names the executor's configured tools and, without `Bash`, forbids lessons that tell it to run, probe or execute anything; no lessons about turn limits, budgets or how an attempt was conducted. |
| `agent.embed_workspace`, `agent.embed_workspace_max_chars` | absent, `70000` | **Experimental.** Put the workspace's text files (as on disk, numbered like the Read tool, `index.html` first, then its scripts in load order) in every prompt. A file that does not fit the budget is left out whole and named. Costs roughly 1 token per 3.2 characters of the 57k input window. |

Also: failure learning (`memory.learn_from_failures`) is now skipped, with `failure_learning = {status: skipped, reason:
no_edits_observed}`, when no attempt of the stage changed the workspace (a dream over attempts that saved nothing can only
describe the harness). Plan `engine_options` accepts `rotate_work_items`, `tool_aware_lessons`, `embed_workspace` and
`embed_workspace_max_chars`; the Qwen4 helper has `--rotate-work-items`, `--tool-aware-lessons` (both default on),
`--embed-workspace` (default off) and `--noop-limit` now defaults to 3 (`ROTATE_WORK_ITEMS`, `TOOL_AWARE_LESSONS`,
`EMBED_WORKSPACE`, `EMBED_CHARS`, `NOOP_LIMIT` in `retry_qwen4_m1.sh`).

## 2.16 — running it through the generic batch tool

`bin/three_loop_batch.bash` replaces the old `replay_qwen4_only.py` / `retry_qwen4_m1.sh` helpers: copy `batch.example.json` (this folder),
set `root`, the model block (`bin/three_loop_batch.bash discover` prints one) and the container, then `doctor`, `start` or
`resume --from <batch>`. The options keep their 2.13-2.15 names and defaults (see LOCAL-THREE-LOOP_README.md, section 8.6). The `spark`
profile needs the Docker backend; the generic `project` profile and the local (venv) backend are described in the same guide.

## 2.17 — debt classes

`debt.allow_classes` in the batch file's `options` (or `--debt-allow-class quality|real-play` on the command line) lets criteria of those classes become technical debt;
`visual`, `hook-contract` and `dom` never can. Off by default. See LOCAL-THREE-LOOP_README.md, sections 3.3 and 8.11 (also the commands for a Qwen3.6 run from scratch).
