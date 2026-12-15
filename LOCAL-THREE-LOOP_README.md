# Local three-loop with Kowalski — work summary and operating guide

Written on 2026-12-13, updated on 2026-12-15 (exploratory step). Reference controller revision: `2.19-exploration`.
Italian version: [LOCAL-THREE-LOOP_LEGGIMI.md](LOCAL-THREE-LOOP_LEGGIMI.md) (same content; where they differ, the Italian version is authoritative).
Source of the experimental content: working sessions on the Mac (64 GiB, oMLX + Qwen4-35B-A3B-4bit, Headroom, restricted Claude CLI).
It does not replace the [main README](README.md) (installation, profiles, oMLX, Headroom) or
[QWEN4-VALIDATION-CHANGES.md](QWEN4-VALIDATION-CHANGES.md) (technical list of changes); it complements them.

Contents

1. [What it is and how it is integrated](#1-what-it-is-and-how-it-is-integrated)
2. [History: versions, experiments, results](#2-history-versions-experiments-results)
3. [What was implemented (keys and defaults)](#3-what-was-implemented-keys-and-defaults)
4. [Tests](#4-tests)
5. [Errors met and fixes](#5-errors-met-and-fixes)
6. [Current state and known limits](#6-current-state-and-known-limits)
7. [Guide 1 — Writing the specification for a project from scratch](#7-guide-1--writing-the-specification-for-a-project-from-scratch)
8. [Guide 2 — Running three-loop locally on a new project](#8-guide-2--running-three-loop-locally-on-a-new-project)
9. [Guide 3 — Continuing the run after an error](#9-guide-3--continuing-the-run-after-an-error)
10. [Appendix: file map and useful commands](#10-appendix-file-map-and-useful-commands)

---

## 1. What it is and how it is integrated

three-loop is an engine of ordered milestones in which a **local** model writes the code and an **independent verifier**
decides whether it is acceptable. Three loops:

| Loop | Who | What it does |
|---|---|---|
| **L1** (coding) | Restricted Claude CLI (`Read, Write, Edit, Glob, Grep`; no Bash, no network) talking to the local model through the Kowalski gateway | Edits the workspace files. Every attempt is a new conversation with a turn cap. |
| **L2** (verification/control) | `llmstack/three_loop/engine.py` | Runs the hidden tests on a throwaway copy, keeps the best checkpoint, rolls back when an edit makes things worse, decides retry / strategy switch / escalation. |
| **L3** (memory) | `llmstack/three_loop/memory.py` | After an accepted milestone the model "dreams" short lessons; a schema review and a check against the whole SPEC filter them; only those that pass enter later prompts. |

Native transport chain: `Claude CLI → Kowalski gateway → Headroom (compression) → private guard → host relay → oMLX`.
No cloud fallback.

**Governance principles (fail-closed, non-negotiable):**

- Acceptance comes **only** from the independent verifier (plus the visual gate in the runner, for Spark). Nothing "learned"
  or "carried" relaxes acceptance (explicit, opt-in exception: *technical debt*, §3.3).
- Frozen inputs: SPEC, tests, config, seed, limits and hash inventories; a hash-chained `governance.jsonl`; durable ledger and native
  budget; **no automatic replay** of an uncertain native request.
- Text written by the model does not enter a later prompt unless it went through the memory pipeline
  (dream → schema review → full-SPEC check → fail-closed adoption). Prompts only receive facts observed by the controller.

Two ways to run it (details in §8):

| Mode | Command | When to use it |
|---|---|---|
| **B. Generic batch** | `bin/three_loop_batch.bash init/start/resume/status/doctor/discover/docker` | **The recommended path** for any project with a `threeloop.json` (`project` profile) and for the Spark validation (`spark` profile). Recovery rounds, restart from the best checkpoint, resumes across batches, L3 library, technical debt, metrics. `local` backend (venv, no Docker) or `docker`. |
| **A. Native** | `bin/kowalski.bash three-loop check/run/status/resume` | One managed Kowalski session, one run, manual control. |

Folder layout (see also `runs/spark-staged-…/LAYOUT.md`):

| Where | What |
|---|---|
| `~/local-llm-workspace` | The original Kowalski (untouched). |
| `~/LocalAI/kowalski-unified` | **The only working version** of the code (git, branch main). |
| `~/LocalAI/runs/spark-staged-20261129T214829Z` | Scripts, plans, fixtures, `work/<batch>/…` with the **frozen copies** of the code and the evidence. Not a source of truth. |

### 1.1 Flows and backends: what works with what

Kowalski has two **flows**, selected by one field of `llmstack_config.json`, and several **backends** (model types).
three-loop belongs to the new flow only.

**Flows**

| | **Managed flow** (new) | **Legacy flow** (old) |
|---|---|---|
| Selected by | `"schema_version": 2` and `"runtime_mode": "managed_local"` in `llmstack_config.json` | a config **without** `runtime_mode: managed_local` |
| Entry points | `bash bin/launch_kowalski.bash` (starts the session + dashboard); `bash bin/kowalski.bash <command>` (same as `llmstack <command>`) | `llmstack serve / proxy / interactive / run` |
| Chain | Claude CLI → Kowalski gateway (built-in Anthropic↔OpenAI adapter, native token counting, session ownership) → optional Headroom → private guard → backend | Claude Code → **CCR** (`ccr`, Claude Code Router) → Headroom `:8789` → backend started by Kowalski |
| CCR | not used (the gateway replaces it) | required (`npm i -g @musistudio/claude-code-router`; the config is rendered into `~/.claude-code-router/config.json`) |
| Commands | `run`/`serve`, `interactive`/`claude`, `loop`, `workflow`, `direct`, `three-loop`, `probe`, `chat`, `eval`, `dashboard`, `doctor`, `status`, `stop`, `cleanup-stale`, `profile`, `component`, `reasoning`, `model` | `serve`, `proxy`, `interactive`, `run`, `dashboard`, `doctor`, `model`, … |
| three-loop | **yes** (`three-loop` command and the batch runner) | **no** |
| Setup | main [README](README.md) | [INSTALL.md](INSTALL.md) |

The managed flow is **not** only for three-loop: plain `interactive`/`claude` sessions, `loop`, `workflow`, `direct`, `probe`, `chat` and `eval`
run through the same gateway. three-loop is one more command on top of it.

**Backends** (the `type` of a model in `models`)

| `type` | Who starts the server | Managed flow | Legacy flow | three-loop |
|---|---|---|---|---|
| `omlx` | **nobody in Kowalski**: oMLX is an external service you run (Kowalski attaches to it by PID + create time and never starts, restarts or stops it) | yes | **no** (the legacy validator does not accept the type; the adapter cannot build a serve command; the CCR provider has no Bearer key) | yes — the only backend used live (Qwen3.6 and Qwen4) |
| `dflash`, `mlx`, `turboquant` | Kowalski starts the MLX server | accepted by the managed config | yes | native mode: allowed by the code, **not exercised** with three-loop |
| `mlx_packed` (packed Bonsai), `llamacpp_iq2` (llama-server) | Kowalski starts the server | accepted by the managed config | accepted by the legacy validator | native mode: allowed by the code, **not exercised** with three-loop |

three-loop modes and backends (details in §8):

| three-loop mode | Backends | Flow |
|---|---|---|
| **A. Native** (`bash bin/kowalski.bash three-loop check/run/status/resume`) | no `type` check in the code (engine and runner are backend-agnostic); verified live **only with oMLX** | managed |
| **B. Generic batch** (`bin/three_loop_batch.bash …`) | **oMLX only**: the runner requires `backend == omlx` with external ownership, an `api_model` and an API key file | managed (its own worker process; `docker` or `local` execution backend, §8.3–8.4) |

Note the two different meanings of "backend" in this guide: the *model backend* above (oMLX, MLX, llama.cpp, …) and the batch runner's
*execution backend* (`docker` or `local`: where the Claude CLI and the verifier run). The execution backend does not change the model backend.

**How to use each**

- **oMLX + three-loop (what this guide documents)**: start oMLX yourself, then use mode B (§8) or mode A (§8.9). Select the oMLX model with
  `bash bin/kowalski.bash profile use omlx-64g --apply` (main README, "Complete profiles and component switches") while the session is stopped.
- **Kowalski-launched backends (`dflash`, `mlx`, `turboquant`, `mlx_packed`, `llamacpp_iq2`) with the managed flow**: choose the model in
  `llmstack_config.json` (`active_model`) or with `bash bin/kowalski.bash model use <name>`, start with `bash bin/launch_kowalski.bash`, then
  `bash bin/kowalski.bash interactive` / `loop` / `workflow`. Switching to or from oMLX needs a complete saved profile (`profile save/use`) so that oMLX
  settings do not leak into the other backend.
- **Legacy flow (CCR)**: keep a config without `runtime_mode: managed_local` and follow [INSTALL.md](INSTALL.md) (`llmstack model use`, `serve`,
  `interactive`, `run`). Only the legacy model types work there; oMLX and three-loop are not available. Do not mix the two: a config with
  `runtime_mode: managed_local` always goes through the managed flow, even for `llmstack serve`.
- **Headroom** is optional in both flows, but the managed flow starts it itself (`headroom.executable` in the profile, with Headroom's own CCR
  retrieval features disabled, see the main README) whereas the legacy flow runs it as a separate process on `:8789`.

---

## 2. History: versions, experiments, results

### 2.1 Controller versions

| Revision | Content |
|---|---|
| base v3 (paired validation) | Wordfreq + Spark M1–M6 on Qwen3.6 and Qwen4, 12 turns, 49152 context. |
| `2.12-loop-lifecycle` | Qwen4 adaptations: single-model plan, reuse of an already accepted Wordfreq run (`reuse_wordfreq`), recovery rounds (`max_rounds`), seed from the best product between rounds and between batches (`resume_from`), 65536 context with 8192 output, thinking on/off with a budget, **only the latest turn's reasoning** is resent, a single retry on an empty reply, Docker check, `.DS_Store` ignored, relay clean-up after a start-up failure, visual profile `qwen4-installed-current-v1` and flexible Booleans (`true/yes/1`, `false/no/0/null`). |
| `2.13-l3-carry` | Seven changes C1–C7 (§3.1): cross-run L3 library, failure learning, best-checkpoint seeding, digest between attempts + symbol index, L2 fixes (`repeat_limit`, `strategy_switches`, attempts without edits), budget knobs (`max_turns` 12–60, `read_lines`), metrics + summarizer. |
| `2.14-technical-debt` | Optional technical debt (§3.3) + resume fixes (chained resume, frozen helpers, checkpoints with inherited debt). |
| `2.15-work-item-rotation` | Work-item rotation, "honest" (tool-aware) lessons, failure learning skipped when nothing was edited, embedded workspace (experimental) and handling of oMLX's `invalid_tool_call` (§3.4). |
| `2.16-generic-batch` | The batch runner becomes generic: `project` profile (any `threeloop.json`), execution backend `docker` or `local` (venv, no container or relay), CLI `bin/three_loop_batch.bash` in the repository (init/start/resume/status/doctor/discover/docker), `micro-textkit` example, Dockerfile template (§3.5). |
| `2.17-debt-classes` | Opt-in `debt.allow_classes` (§3.3): a plan may let criteria of class `quality` and/or `real-play` become technical debt. Off by default (prompts, digests and behaviour identical). Also the fixes found in the first live runs of 2.16 (approvals in the generated config, Claude version check in `doctor`, metrics) and the reasoning-field classification in `protocol.py`. |
| `2.18-visual-retries` | Malformed visual replies are always recorded (raw text bounded + hash) and the aggregate shows the real error; plan key `visual_retries` (0–3, spark, default 0) retries the same request when a *complete* reply is not a valid verdict. See §3.6. |
| `2.19-exploration` | Opt-in `progress.explore_after` (plan `engine_options.explore_after`, CLI `--explore-after`): after N stalled attempts one candidate that gains at least as much as it loses, within the current milestone, becomes the new base. See §3.7. |

### 2.2 History of the Qwen4 batches (folder `work/qwen4-offline-NN`)

| Batch | Outcome | Note |
|---|---|---|
| 05 | Wordfreq 15/15 accepted | Reused by all later batches (`--reuse-wordfreq qwen4-offline-05`). |
| 13, 14 | M1 ok, M2 failed | |
| 16 | M1: visual gate rejected | All tests passed but the renderer was never called (blank screen). |
| 17 | blocked in M2 | Time limit / uncertain session. |
| 18–20 | blocked at start | Docker down after the reboot; port 8766 held by an orphan relay. |
| 21 | M1, M2 ok; M3 failed (35/41) | With recovery rounds; base for the later resumes. |
| 22 | aborted | oMLX restart. |
| 23 | M3 41/41 ok; **M4 51/52** (AC-4.7) failed after 3 rounds | First run with 2.13 (L3 library loaded from batch 21). |
| 24, 25 | blocked | "Acceptance inputs do not match the frozen job" bug (resume of a resume). |
| 26 | M4 still 51/52, 0 edits in 41 turns; blocked in round 3 | Native request not finished → uncertain session. |
| 27, 28 | blocked | `verify_previous() takes 2 positional arguments but 3 were given` (helper frozen before 2.14). |
| **29** | **M4 closed as `accepted_with_debt`** (AC-4.7 open); M5 53→59/64; round 3 blocked | First real use of debt. Block: tool-gate probe → Headroom 422. |
| 30 | M5 stuck at 59/64 | Every attempt on the same work item (`speeds-overdrive`, AC-5.10). |
| **31** | M5 **60/64** (AC-5.12 fixed thanks to rotation); blocked at attempt 8 | First oMLX `invalid_tool_call` in all the logs. |
| **32** | **M5 closed as `accepted_with_debt`** (62/64, open: AC-4.7 inherited + AC-5.10); **M6 reached: 81/84**, `bounded_failure` after 5 rounds | Controller 2.15, 8.3 h. First run to reach M6. See §2.3. |
| micro-01…03 | generic batch on the `textkit` micro project (`local` backend): 01 and 02 stopped at once, **03 `completed` 12/12 in one round** | Two integration bugs found and fixed (§5 rows 19, 20), see §8.10. |

Open criteria after batch 32: AC-4.7 (M4 debt), AC-5.10 (M5 debt) and AC-6.14 (M6, class `quality`, so not eligible for debt).

### 2.3 Batch 32 in detail (Spark, Qwen4, 2.15)

| Stage | Rounds (best checkpoint) | Outcome |
|---|---|---|
| M1–M3 | reused from batches 21 and 23 | accepted (12, 24, 41 tests) |
| M4 | reused from batch 29 | `accepted_with_debt`, AC-4.7 open |
| M5 | r1 60/64 (3 attempts, 0 edits) → r2 62/64 (6 attempts, 6 edits) → r3 62/64 (3 attempts, 0 edits) | **`accepted_with_debt`**: the same failing set (AC-5.10) at the end of two consecutive rounds, class `rules`; AC-4.7 inherited |
| M6 | r1 66→74 (8 attempts) → r2 76 → r3 81 (8 attempts) → r4 81 → r5 81, the last two ending in `turn_budget_no_edits` | **`bounded_failure`**: 81/84; failing AC-4.7 and AC-5.10 (both waived debt) and **AC-6.14** |

What the analysis shows:

- Rotation and best-checkpoint seeding work: M5 went 60 → 62 and M6 66 → 81 across rounds, and the debt mechanism closed M5 exactly as designed.
- **M6 stopped on a single new criterion, AC-6.14** (`[quality]` soak test: 20,000 random-input ticks with the N4 invariants). Class `quality` is on the
  non-debtable list (§3.3), so the controller correctly refused to carry it as debt and the batch ended `bounded_failure` although only one criterion was left.
- The failure message was informative (`bitsRemaining 0 vs 200` at tick 2001, level 1, right after the test calls `debug.eatBits(240)` at tick 2000), yet rounds 4 and 5 made
  **no edits at all** (70 and 51 reads, 0 edits): the model could read the code but did not form a fix. Both AC-5.10 and AC-6.14 concern the `bitsRemaining` bookkeeping; whether they share a cause was not verified.
- Cost: M6 alone took five rounds (≈4.4 h); the whole batch 8.3 h.
- A metrics artifact surfaced: `failure_classes` read `regression` for every M5/M6 attempt, because a failing criterion of an earlier milestone (the inherited debt AC-4.7)
  was counted as a regression. Fixed (§5 row 21); it never affected acceptance, which already waived inherited debt.

---

## 3. What was implemented (keys and defaults)

All options are **optional and absent by default**: with all of them off, prompts and frozen digests are identical to the
previous version (`tests/three_loop/test_golden_2_12.py`).

### 3.1 Version 2.13 (C1–C7)

| # | Feature | Where |
|---|---|---|
| C1 | **Cross-run L3 library**, append-only (`<lib>/<family>/<model>/vNNNN-<sha12>/`, hash-chained `index.jsonl`). A seed for every stage; promotion of what the run adopts. | `three_loop/l3_library.py`, runner |
| C2 | **Failure learning**: one "dream" over a milestone that escalated (stagnation, attempt budget, no edits); recorded in `state.memory.failure_learning`, never in `log`. | `engine.py`, `memory.py` |
| C3 | **Best-checkpoint seed** in retry rounds (`round_seed: best_checkpoint`) with re-checks of the evidence digest, the tree hash and the absence of regressions. | runner |
| C4 | **Digest of the previous attempt** (observed facts only: stop, turns, tools, files read/written, diffstat, kept/discarded, verifier delta) and **symbol index** in the workspace map. | `engine.py`, `prompts.py` |
| C5 | **L2 fixes**: `progress.repeat_limit` and `strategy_switches` are now honoured (the engine used a fixed 2 before); attempts cut by the turn cap without edits are distinguished (`turn_budget_no_edits`). | `engine.py` |
| C6 | Knobs: `max_turns` 12–60, `read_lines` 10–400. | runner, `managed_config.py` |
| C7 | Per-stage metrics in `result.json` and `summarize_three_loop_runs.py` (read-only). | `run_metrics.py`, `tools/summarize_three_loop_runs.py` |

`threeloop.json` keys introduced (all absent by default):

| Key | Meaning |
|---|---|
| `progress.noop_limit` (engine default 2) | Consecutive attempts without edits before a `turn_budget_no_edits` escalation. |
| `memory.seed_store`, `seed_gate`, `seed_version`, `recheck_seed` | A memory store brought in from outside; `seed_gate` ∈ `accepted`/`failed_round` selects the header shown to the model; `recheck_seed` (true when there is a seed) re-checks it against the SPEC. |
| `memory.learn_from_failures` | Failure learning (C2). |
| `agent.attempt_digest`, `agent.symbol_index` | C4. |

**Batch plan** keys (mode B only):
`l3_carry` (false), `l3_library` (`<root>/l3-library`), `round_seed` (`predecessor`, alias `fresh`; `best_checkpoint`, alias `best`),
`max_turns`, `read_lines` (40), `max_rounds` (1–5), `resume_from`, `reuse_wordfreq`, `prompt_aids`, `engine_options` (writes the keys above into every `threeloop.json`).

### 3.2 Handling rounds and resumes (runner)

- A failed stage is retried as a **new round** (new job, never a replay) up to `max_rounds`.
- `resume_from` re-checks **all** the stages accepted by the previous batch against *their own* frozen evidence (including chains of resumes:
  every stage is verified by the batch that produced it) and restarts from the best checkpoint of the first failed stage, even if the batch
  stopped (`blocked`) before recording its row: it uses the rounds recorded in `recovery` **and the round that was running**
  (`last_stage`), always with hash checks.

### 3.3 Technical debt (2.14, opt-in)

Plan key `debt`: absent/`false` = off; `true` or an object = on.

| Threshold (object) | Default | Meaning |
|---|---|---|
| `max_per_stage` (1–5) | 2 | **New** criteria a stage may open as debt. |
| `max_total` (1–10, ≥ `max_per_stage`) | 3 | Criteria open at once (new + inherited). |
| `min_stage` (`M1`–`M6`) | `M3` | First stage that may carry debt. |
| `allow_classes` (2.17: a list drawn from `quality`, `real-play`) | `[]` | Classes that, in addition to the default ones, may become debt. Only these two can be named: `visual`, `hook-contract` and `dom` are **never** waivable (listing them, or any other name, is refused when the plan is validated). |

Conditions (all of them): the stage job escalated for stagnation / attempt budget / no edits; the earlier stages are accepted; the new
criteria belong to the stage and are not of class `visual`, `hook-contract`, `dom`, `quality`, `real-play`; **the same set of
failing tests appears at the end of 2 consecutive rounds** (needs `max_rounds ≥ 2`; the evidence is re-read from disk);
then the **visual gate** runs as usual (a rejection is a failed round, never debt).

**`allow_classes` (2.17).** By default the classes `visual`, `hook-contract`, `dom`, `quality` and `real-play` are refused for *new* debt. A plan can opt in to `quality` and `real-play` (never the other three). Every other rule above is unchanged. The choice is part of the frozen plan, so acceptance re-derives the debt with the same limits, and the chain of an earlier batch is re-verified with the **current** plan: a `resume` that must re-verify a debt on a `quality` criterion needs the same `allow_classes`, otherwise it stops with `ineligible_class` (fail-closed). Inherited debt is never judged again by class: only the criteria a stage opens are checked. The engine does not look at classes at all (it waives by id), which is why prompts and digests do not change. Why it exists: in batch 32 the last milestone stood at 81/84 and the only new failing criterion, AC-6.14, is `quality`; the class rule, not the number of criteria, refused the debt (§2.3). Allowing it makes the final outcome `completed_with_debt` (exit 3), never `completed`, and since M6 is the last milestone there is no later stage to repay it.

Effects: the stage becomes `accepted_with_debt` (never `accepted`); the next stage receives `progress.debt_ids` (frozen);
the engine accepts a milestone that fails only those ids **while they are failing at the checkpoint** (a repaired debt cannot be
broken again) and shows them as a "Technical debt" block (id, class, message; not an instruction). The batch can never
end `completed` with open debt: it ends `completed_with_debt` (worker exit code 3). Debt is repaid simply by the test
passing.

### 3.4 Version 2.15

| Feature | Key | Default |
|---|---|---|
| **Work-item rotation**: an attempt that does not improve the checkpoint counts as a stall for its work item; the next attempt targets the still-failing item with the fewest stalls (ties: definition order). The noop/repeat limits grow up to the number of still-failing items. | `agent.rotate_work_items` | off |
| **Honest lessons**: the dream knows the executor's tools; without `Bash` it cannot advise running/probing anything or write about turns and budgets. | `memory.tool_aware_lessons` | off |
| Failure learning is **skipped** if no attempt changed the workspace (`failure_learning = {status: skipped, reason: no_edits_observed}`). | — (with `learn_from_failures`) | — |
| **Embedded workspace** (experimental): the workspace's text files, numbered like Read output, in every prompt. A file that does not fit the budget is left out whole and named. | `agent.embed_workspace`, `agent.embed_workspace_max_chars` | off, 70000 |
| The plan's `engine_options` also accepts `rotate_work_items`, `tool_aware_lessons`, `embed_workspace`, `embed_workspace_max_chars`. | | |
| **`CompletedRejection`**: an error declared by oMLX after the keepalive (`invalid_tool_call`, `incomplete_tool_call`) no longer makes the session "uncertain": budget settled as a known outcome, session usable, **a single** resubmission of the same request (event `completed_rejection_retry`); a second one in a row is fatal. | automatic | — |

The cap of **8 attempts per milestone** (`ledger.validate_limits`) is a safety limit and was not changed: more attempts
come from more rounds (`max_rounds` up to 5).

---

### 3.5 Version 2.16 — generic batch

- **Runner profiles** (`plan.profile`): `spark` (unchanged: Wordfreq + stages M1–M6, visual gate) and `project` (new): the user's project is frozen in
  `work/<batch>/source/project`; every job covers **all** milestones; job name `<batch>-<model>-project[-rN]`. Model labels are free in the
  `project` profile (in the `spark` profile they stay `qwen4`/`qwen36`); the safety checks (no inline credentials, shared context and turns, start-up probes owned by the worker)
  stay, those specific to the Spark validation (64 GiB, mandatory Headroom, fixed model ids) apply only to `spark`.
- **Execution backend** (`plan.execution`): `docker` (the historical default: container + host relay + `/work`,`/fixtures`,`/state` paths) or `local` (the venv's python from the frozen
  controller copy, host paths, direct oMLX, no relay). The native identity is the relay's (docker) or the direct listener's (local).
- **Rounds, checkpoints, resumes and debt in the `project` profile**: see §8.7. Resumes also from a batch that stopped in the middle of a job (`last_stage`).
- **CLI** `llmstack/tools/three_loop_batch.py` (+ `bin/three_loop_batch.bash`): batch file → plan; read-only `doctor`; `discover` for the `model` block; `docker` to
  build/start the container; it replaces `replay_qwen4_only.py`, `retry_qwen4_m1.sh` and `check_qwen4_settings.sh` (which stay in the runs folder only as history).
- New plan keys: `profile`, `project.config`, `execution`, `budget`; engine options exposed in `engine_options`: `workspace_map`, `embed_spec`.

### 3.6 Version 2.18 — malformed visual replies (opt-in retries)

Found live in `qwen36-offline-01`: the visual reviewer's reply for one screenshot was complete (`finish_reason: stop`) but not a valid verdict, so the whole gate stopped
and the batch ended `blocked` — and the raw reply was not kept. 2.18 changes two things.

- **Always recorded.** A reply that arrives complete but fails the verdict schema is stored in the image's report under `malformed_attempts`: attempt number, the error, `finish_reason`,
  request id, usage, the text itself (first 4000 characters, with its length, a truncation flag and the SHA-256 of the whole text). The aggregate now reports the real
  error ("Visual review failed: Every visual check requires …") instead of a secondary "schema or stage is invalid". This is on even with retries off.
- **Retried only on request.** Plan key `visual_retries` (0–3, `spark` profile only; CLI `--visual-retries N`, batch file `options.visual_retries`; default 0 = as before).
  With `N > 0` the **same request** is sent again, up to `N` extra times per image, **only** when the reply was complete and the settings did not change (the post-flight check
  runs after every attempt). Nothing else is retried: a transport failure or timeout (the native state is uncertain, the review stops), an incomplete reply (`length`), tool calls or
  reasoning in the reply, a wrong model, inconsistent usage, a settings change — and never a *valid* verdict, even a negative or inconclusive one (that is a judgement, not a malformation).
  This is a deliberate, narrow exception to "no automatic replay", chosen by the plan and frozen in it.
- **Accounting.** Every attempt counts: `native_post_attempts` = 1 + recorded malformed replies; the aggregate's `usage` includes the failed attempts; `max_native_calls` becomes
  `5 × (1 + N)`; the aggregate records `malformed_retries_allowed` and `malformed_retries_used`. The runner re-derives all of it when it accepts the stage and refuses evidence
  that does not match the plan (retries recorded in a batch that did not allow them, miscounted usage, a missing record). With retries off the reports keep their previous shape,
  plus `malformed_attempts` only when a malformed reply actually occurred.

### 3.7 Version 2.19 — exploratory checkpoint step (opt-in)

Found in `qwen36-offline-02` (M3): the seed passed AC-3.7 and AC-3.17 only because the drones were never moved. Every real fix made them move, exposed real bugs, lost those two
*protected* passes and was rolled back, so 16 attempts in a row were rejected (§2.3 of the trial log). The engine's rule — a new failure cannot be traded for a larger total — is what protects
earlier work, but it also locks a milestone whose checkpoint contains vacuous passes.

- **Option** `progress.explore_after` (integer ≥ 2, absent = off; plan `engine_options.explore_after`, CLI `--explore-after N`). After `N` attempts in a row without improvement (counting the
  candidate itself), **one** candidate may become the new base even though it loses passes of the checkpoint, if **all** of these hold: the executor ended cleanly; it gains at least as many
  criteria as it loses (so the score never goes down); everything it loses belongs to the **current** milestone (nothing of an earlier milestone); it is not the milestone's second exploration
  (at most one per milestone job); and it does not already pass everything (that is plain acceptance).
- **What changes**: the checkpoint (`best_*`) moves to the candidate; the stall counters restart; the step records `explorations` (`attempt`, `gained`, `lost`, `passed`, `from_passed`), the attempt's
  history entry gets `explored: true` and the engine emits a `checkpoint_explored` event. The next prompt is built as always from the new checkpoint, so the criteria that were hidden now appear as
  ordinary failures with their real messages; no text is added.
- **What does not change**: acceptance still needs every test, an earlier milestone can never be traded, the rule never lowers `best_passed`, and with the option absent nothing differs (digests, prompts, state).
- **Limits**: it removes a trap, it does not make the model able to fix what it then sees. At most one exploration per milestone job also bounds the risk of flip-flopping between bases.
  Recorded `qwen36-offline-02` round 3 would have qualified at attempt 2 (gains AC-3.12 and AC-3.13, loses AC-3.7 and AC-3.17).

## 4. Tests

Running them (always use `python -m pytest`, otherwise `from tests…` does not resolve):

```bash
cd /Users/enricopapalini/LocalAI/kowalski-unified
env/bin/python -m pytest tests/three_loop -q -p no:cacheprovider     # engine, runner, memory, batch CLI (≈1300 tests, ~35 s)
env/bin/python -m pytest tests -q -p no:cacheprovider                 # everything (2891 passed, 5 skipped by design, ~2.5 min)
```

State: **all tests pass** (2957, 5 skipped: tokenizer-only/Bonsai subprocess checks and an explicit opt-in installed-CLI test). Two audit tests (`tests/audit/test_backend_dashboard.py::test_all_native_reasoning_fields_refused_in_non_thinking_mode[reasoning|thinking]`)
were already failing on the base code: they expected the "Unexpected reasoning" error and received "Unsupported native reasoning representation". Root cause:
`protocol.openai_to_anthropic` judged the *representation* (`reasoning`/`thinking` are not supported) **before** looking at the mode, so in
non-thinking mode a reasoning field other than `reasoning_content` was classified as an "unsupported representation" instead of as unexpected
reasoning. Now, without thinking, any non-empty reasoning field is "Unexpected reasoning in the non-thinking baseline"; with thinking the
previous rules still hold (only `reasoning_content` is supported). Tests added in `tests/m4/test_reasoning_history_and_empty_retry.py`.

Method followed:

- **Red → green**: every new behaviour has a test that fails on the previous code (copying the tests into a `git archive HEAD` tree
  under `/tmp/head_tree`) and passes on the new one.
- **Golden test** (`test_golden_2_12.py`, `golden_2_12.json`): with every option off, prompts and frozen digests stay byte-identical.
- **Manual mutation testing**: for the most delicate parts (engine/debt waiver, `accepted()`, rotation, `CompletedRejection`) targeted
  defects were introduced and at least one test was verified to fail. The only survivor: a check that is redundant by construction.
- Read-only checks on the real archive (e.g. simulating a resume from an existing batch) before every relaunch.
- Main test files: `test_l2_progress`, `test_attempt_digest`, `test_l3_library`, `test_l3_seed`, `test_l3_runner`,
  `test_failure_learning`, `test_round_seed_checkpoint`, `test_budget_knobs`, `test_metrics_summarizer`, `test_chained_resume`,
  `test_debt_engine|policy|prepare|runner`, `test_work_item_rotation`, `test_project_profile`, `test_project_rounds`, `test_project_run_job`,
  `test_batch_cli`, `test_micro_example`, `tests/m4/test_completed_rejection.py`, `tests/audit/test_completed_rejection_engine.py`,
  `tests/m4/test_reasoning_history_and_empty_retry.py`.

---

## 5. Errors met and fixes

| # | Symptom | Cause | Fix |
|---|---|---|---|
| 1 | M1 stopped after 5 attempts | No recovery between rounds | Recovery rounds (`max_rounds`), seed from the best product. |
| 2 | Visual gate rejected pages that passed all tests | Renderer defined but never called | Generic round hints (later made less intrusive) and a visual rejection is never reseeded. |
| 3 | `check_spark_visual` rejected `"True"`, `yes`, `1` | Boolean parsing too strict | `true/yes/1` and `false/no/0/null` accepted. |
| 4 | Context saturated by old reasoning | All `reasoning_content` resent | `reasoning_history = latest`. |
| 5 | An empty reply (reasoning only) was fatal | Session poisoned at the first empty reply | `EmptyCompletionError` with a single retry. |
| 6 | Batches 18–20 did not start | Docker down, orphan relay on port 8766 | `check_container()`, relay clean-up only for pre-loop failures. |
| 7 | `repeat_limit=3` had no effect | The engine used a fixed 2 | C5 (declared as a behaviour change for Spark). |
| 8 | `preparation.json` with a stale `seed_sha256` | Seed replaced after preparation | Updated when the seed is a checkpoint. |
| 9 | Batches 24/25: "Acceptance inputs do not match the frozen job" | Resume of a resume: reused stages had to be verified by the batch that produced them | `lineage_worker()`: every reused stage is re-checked against the evidence of its originating batch. |
| 10 | M4 stuck at 51/52 for 40+ turns with no edits | AC-4.7: a drone "snap" at (13,10) moves 0.63 tile in one tick (>14/60+0.1); the model did not see the number | Diagnosis (`/tmp`), then *technical debt* to proceed; no hint to the model. |
| 11 | Batches 27/28: `verify_previous() takes 2 positional arguments but 3 were given` | The `prepare_stage.py` helper frozen in old batches does not know about debt | The extra argument is passed only when there is debt. |
| 12 | Resume lost the 51/52 checkpoint | "No-progress" rounds rejected; the blocked batch did not record the stage's row | `require_progress=False` on resume; use of `recovery` and `last_stage` (interrupted round), with hash checks. |
| 13 | M5 checkpoint rejected as "earlier milestone failure" | AC-4.7 (M4) is inherited debt | Inherited ids (`frozen-inputs.debt_inherited`) do not count as a regression. |
| 14 | Batch 29 round 3 blocked | Tool-gate probe → empty reply → Headroom 422 → the runner recognises a "readiness rejection" only for Wordfreq | **Open**: relaunch; option to extend the rule to Spark stages (not done). |
| 15 | Batch 30: 8 attempts/3 rounds on the same criterion | The prompt is always scoped to the *first* work item with a failure; AC-5.10 has the most opaque message; AC-5.8/5.11/5.12 never tried | Work-item rotation (2.15); AC-5.12 fixed in batch 31. |
| 16 | Memory lessons saying "run a scripted probe" | The executor has no Bash; dreams of failed rounds described the process, not the code | `tool_aware_lessons`; failure learning skipped without edits. |
| 17 | Batch 31 blocked at attempt 8 ("Managed session is unowned, busy, or uncertain") | **Not memory/OOM**: oMLX finished the generation, rejected a malformed tool call (`invalid_tool_call`) and, with the keepalive already sent (HTTP 200), put the error in the body; the adapter read it as a "model mismatch" (502) → gateway: uncertain state, pending budget | `CompletedRejection` (§3.4): correct classification, budget settled, one retry. |
| 18 | Two audit tests failing since the base code (`...refused_in_non_thinking_mode[reasoning\|thinking]`) | The reasoning representation was judged before the mode | `protocol.openai_to_anthropic`: without thinking every reasoning field is "Unexpected reasoning" (§4). |
| 19 | `micro-01`: the batch blocked at once with "Managed session is unowned, busy, or uncertain"; `loop-console.json`: "Set workflow.workspace_approved only after reviewing dev_root" | The config generated by `three_loop_batch` had no `workspace_approved` / `allow_verification_code` / `allow_agent_edits` (the Spark profile had them in its saved profile) | `build_plan` sets them; test `test_the_generated_config_carries_the_approvals_that_three_loop_run_requires`. |
| 20 | `micro-02`: every attempt `request_rejected` with 0 native calls ("Configured Read limits require Claude Code >=2.1.332") | Host `claude` 2.1.293; the check happens per attempt, so a whole batch of rounds was wasted | `doctor` checks the client version on the jobs' `PATH`; private install of 2.1.332 (§8.3). |
| 21 | `failure_classes` all `regression` in batch 32 (M5, M6) | The metric counted a failing criterion of an earlier milestone (inherited, waived debt) as a regression | `failure_class(rows, stage, waived)` ignores waived ids. Also, a **completed** project job had empty metrics (no single stalled milestone): it is now measured per attempted milestone (`<job>:<M>`). |

How to tell a memory problem from a protocol one: `ps -p <oMLX pid>` (alive? RSS), `vm_stat`/`memory_pressure`,
`~/.omlx/logs/server.log` (look for `Tool call generation failed`, `JSON keepalive request failed`, `memory`), `~/.omlx/logs/crash.log`,
`<job>/relay-audit.jsonl` (`http.end` with `http_status`).

---

## 6. Current state and known limits

- **Spark Run 2D**: after batch 32 M1–M3 are accepted, M4 and M5 are `accepted_with_debt` (AC-4.7, AC-5.10) and **M6 stands at 81/84** with AC-6.14 (`quality`, not eligible for debt) the only new
  failing criterion. Closing it needs either a fix by the model (two rounds with no edits suggest it will not form one), a change in the SPEC/test design, or an explicit operator decision: since 2.17 that decision is the plan option `debt.allow_classes: ["quality"]` (§3.3, commands in §8.11); the controller never takes it by itself.
- Rotation and the other 2.15 options are verified by tests and by batch 31 (rotation worked), but `embed_workspace` **has not been
  tried live**: on M5 `sim.js` alone is ~52k numbered characters; you need `EMBED_CHARS≥100000` (≈31k tokens out of a 57k window) and
  there is a risk of overflowing the context. A possible unverified problem: Claude Code's `Edit` may require a previous `Read`.
- `CompletedRejection` is proven by tests and by the oMLX source (`server.py`, `_ToolCallGenerationError`), not by a real recording of the body.
- Pre-engine "readiness rejections" are recognised only for Wordfreq: a failed tool-gate probe at the start of a Spark stage blocks the batch.
- The "constant" rounds required by debt must be inside the same batch (rounds of earlier batches do not count).
- The **`project` profile**, the **`local` backend** and the **generic CLI** are covered by offline tests (≈1300 tests in the `three_loop` package) and, live, by one **happy-path** run on the micro
  project (§8.10: three milestones, one attempt each). Not yet seen live: recovery rounds, technical debt and `resume` in the `project` profile, the `docker` backend for `project` jobs, a project with a UI.
- `summarize_three_loop_runs` only understands Spark job names (`…-qwen4-m1…m6`); for the `project` profile read `result.json` (`project_jobs`, `metrics`) or use `three_loop_batch.bash status`.
- The Dockerfile (`docker/three-loop/Dockerfile`) is a template reconstructed from the image that was used, **not rebuilt** nor tried in this session.
- In the `local` backend the relay's ledger (`relay-state.json`) is missing; native uncertainty is tracked only by the gateway and the native budget.
- The `project` profile has no visual gate: for projects with a UI you need a verifier that also checks the look.

---

## 7. Guide 1 — Writing the specification for a project from scratch

A three-loop project is a **frozen** folder (the agent does not see it and cannot modify it):

```
my-project/
├── threeloop.json        # configuration (see below)
├── SPEC.md               # specification: milestones and criteria (the model's only source of truth)
├── seed/                 # starting point of the workspace (usually just a README)
└── hidden_tests/         # independent verifier (the model never sees it)
```

The run folder (`run_dir`) must be **outside** the Kowalski checkout, `~` and the project folder; the candidate is always `run_dir/workspace`.

### 7.1 SPEC.md

Parser rules (`reference/spec.py`, configurable in `threeloop.json → milestones`):

- A milestone is a heading `## M1 — Title` (level 2–4; separator `—`, `–`, `-` or `:`). Its body runs to the next heading of the same or higher level. A duplicate id is an error.
- A **criterion** is a line starting with `- **AC-<m>.<n>** text` (regex `^\s*[-*]\s+\*\*(AC-[\w.]+)\*\*`). Ids must be unique.
- Milestones are **cumulative**: the N-th milestone's verifier also runs the earlier milestones' tests (so regressions show up).

Skeleton:

```markdown
# project-name — specification

Constraints that hold for every milestone (language, no external dependencies, folder structure, public interface…).

## M1 — Foundations
Short description.

- **AC-1.1** `parse("a,b")` returns `["a", "b"]`.
- **AC-1.2** `parse("")` returns `[]` and never raises.

## M2 — Next feature
- **AC-2.1** …
```

Lessons from the experiments (to apply *when designing the specification and the tests*, not as hints to the model while it runs):

1. **Every criterion must be mechanically verifiable by a test**, with numeric values and explicit tolerances
   (`±1 tick`, `1e-6`), not adjectives ("smooth", "correct").
2. **Declare the observable interface first** (for a game: a `window.SparkRun` hook with `getState()`, `step(n)`, `reset()`, `input()`,
   `debug.*`; fixed-tick time; seeded RNG). Tests drive the hook, not the DOM: they are deterministic and independent of internal names.
3. **One milestone = 10–20 criteria**, grouped into coherent subsystems (see *work items*). Too many criteria per milestone
   or criteria coupled to very different states make the model stall.
4. **Keep the cumulative SPEC under ~40 KB** (the Spark preparer embeds it in the prompt only if ≤ 40,000 bytes): the local model has a 65k-token window.
5. **Test failure messages are the only signal the model receives.** An opaque message
   (`bitsRemaining: expected 20, got 19`) blocked 11 attempts and 3 rounds; one that says *what the test did* and *what was observed*
   in domain terms (`after eating 1 bit with 21 left: expected 20 left, found 19`) is far more useful. Write short `expected/found` messages (≤ 600 characters; test and workspace paths are masked by the controller).
6. **One test per criterion, with id = the criterion's id** (so failures and regressions map 1:1) and a `cls` (class) field for every test:
   `rules`, `scoring`, `movement`, `timing`, `geometry`, `ai`, `input`, `audio`, `persistence` may become technical debt;
   `visual`, `hook-contract`, `dom`, `quality`, `real-play` may not (see §3.3).
7. **The baseline must fail**: on the seed every test must fail (the controller records the id→milestone matrix and refuses identity changes).
8. **Self-tests and negative controls** for the verifier itself (in the Spark fixtures: `selftest.mjs`, `negative-controls.mjs`): a test that always passes is worse than no test.
9. **Avoid depending on internal function or file names**: "Do not assume internal filenames" is in the agent's rules.
10. **Group criteria into work items** (3–6 per milestone, in dependency order): each item is a small assignment with focused instructions; with
    `agent.rotate_work_items` a blocked item is set aside. Each item: `id`, `title`, `milestone`, `criteria` (existing ids), `instructions`.
11. **M1's seed is documentation only** (a README); later milestones start from the previous one's accepted product.
12. If the project has a visual part, plan a **separate visual check** (in the Spark runner: 5 image reviews, one of them a negative control).

### 7.2 hidden_tests and the verifier

Any runner works if it writes **JUnit XML** (pytest `--junitxml`, Jest, Vitest, go-junit-report, Surefire, Gradle) or the small
**JSON**:

```json
{"results": [{"id": "AC-1.1", "milestone": "M1", "pass": false, "message": "expected …, found …", "details": "…", "cls": "rules"}]}
```

The test→milestone map uses a regex over file/class/name (`verify.milestone_from`; e.g. `(?i)test_(m\d+)_` for `test_m1_*.py` files).
Placeholders in the command (`verify.command`): `{python}`, `{unittest_runner}` (the bundled unittest→JUnit runner), `{tests}`, `{report}`,
`{workspace}`, `{milestones}`, `{artifacts}` (a persistent folder outside the throwaway copy). The verifier runs on a **copy** of the workspace.

Minimal example (Wordfreq style, Python `unittest`; the real files are in `examples/three-loop/wordfreq/hidden_tests/`): `_support.py`
provides `api(name)` (imports the package from the workspace and produces a clear message if it is missing) and `Case` (`expected/found` messages
instead of the generic `x != y`); `test_m1_tokenize.py`:

```python
"""M1 — Tokenizer."""
from _support import Case, api

class TestTokenize(Case):
    def check(self, text, expected, ac):
        got = api("tokenize")(text)
        self.assertEqual(got, expected, f"tokenize({text!r}) returned {got!r}, expected {expected!r} ({ac})")

    def test_ac_1_1_lowercase(self):          # the file name test_m1_*.py maps it to milestone M1 (verify.milestone_from)
        self.check("Hello World", ["hello", "world"], "AC-1.1: words are lower-cased")
```

The message says *which function*, *with which input*, *what came back*, *what was expected* and *which criterion*: in the loop it is the model's only
view of the test. The test id becomes `test_m1_tokenize.TestTokenize.test_ac_1_1_lowercase`.

For web/browser projects see the Spark fixture (`examples/three-loop/spark-run-2d/acceptance/run.mjs`: Node + Playwright, JSON report,
`--milestones M1,…,Mk`, evidence screenshots).

### 7.3 threeloop.json

Unknown keys are **rejected** (a typo must not disable a safeguard). Paths are relative to the file's folder.
Commented skeleton (start from the example `examples/three-loop/wordfreq/threeloop.json`):

```json
{
  "project": "my-project",
  "context": "one sentence describing the project for the model",
  "spec": "SPEC.md",
  "seed": "seed",
  "milestones": {
    "heading": "^(#{2,4})\\s+(M\\d+)\\s*(?:—|–|-|:)\\s*(.+?)\\s*$",
    "criterion": "^\\s*[-*]\\s+\\*\\*(AC-[\\w.]+)\\*\\*"
  },
  "verify": {
    "tests": "hidden_tests",
    "command": ["{python}", "{unittest_runner}", "--tests", "{tests}", "--out", "{report}"],
    "report": "junit",
    "milestone_from": "(?i)test_(m\\d+)_",
    "timeout_s": 120
  },
  "agent": {
    "tools": "Read,Write,Edit,Glob,Grep",
    "per_call_timeout_s": 1800,
    "rules": ["Short, concrete project rules (what the deliverable is, what not to do)."],
    "work_items": [],
    "attempt_digest": true,
    "symbol_index": true,
    "rotate_work_items": true
  },
  "budget": { "max_attempts_per_milestone": 8 },
  "progress": { "plateau_limit": 8, "repeat_limit": 3, "strategy_switches": 1, "noop_limit": 3 },
  "memory": {
    "enabled": true,
    "spec_check": true,
    "learn_from_failures": true,
    "tool_aware_lessons": true
  }
}
```

Notes: `agent.symbol_index` takes effect with `agent.workspace_map: true`; `workspace_map` and `embed_spec` appear in the Spark preparer
(`prepare_stage.py`, option `prompt_aids`). The USD fields (`total_usd`, `per_call_budget_usd`…) inherited from the reference control **nothing**.
`max_attempts_per_milestone` ≤ 8.

### 7.4 Checklist before the first launch

- [ ] The SPEC has at least one milestone, unique ids, criteria with numeric tolerances, a declared public interface.
- [ ] `three-loop check` (§8) shows the expected milestones and an **all-failing** baseline, with `unmapped: 0`.
- [ ] Every test has an understandable `expected/found` message; classes are assigned.
- [ ] Tests are deterministic (seed, tick-based time, no network/clock) and stable over 3 runs.
- [ ] A hand-written *reference implementation* passes all of them (otherwise you are asking the model for the impossible).
- [ ] The work items cover every criterion of every milestone.

---

## 8. Guide 2 — Running three-loop locally on a new project

### 8.1 Which mode to use

| Mode | Command | When |
|---|---|---|
| **B. Generic batch** (recommended) | `bin/three_loop_batch.bash init/start/resume/status/doctor/discover/docker` | Any project with a `threeloop.json`. Recovery rounds, restart from the best checkpoint, resumes across batches, L3 library, technical debt, metrics. **`local`** backend (venv, no Docker) or **`docker`**. `project` profile (any project) or `spark` (the Wordfreq + Spark Run 2D validation). |
| **A. Native** | `bin/kowalski.bash three-loop check/run/status/resume` | One managed Kowalski session, a single run, manual control (see §8.9). No recovery rounds or debt. |

In short: **for a new project use mode B with `profile: project` and `execution.backend: local`**, unless you need a container's isolation.

### 8.2 Common prerequisites

- macOS with **oMLX running** and the model loaded (in our case `mlx-community--Qwen4-35B-A3B-4bit`).
- **Claude Code CLI ≥ 2.1.332** (the verified client; Node ≥ 22 for the npm package) for L1 coding. An older client (e.g. 2.1.293) lets the session start but **every attempt
  fails at once** with "Configured Read limits require Claude Code >=2.1.332": `doctor` now checks the version. If your global `claude` is older, install the verified version in a private folder
  and put it first on the jobs' `PATH` (see §8.3).
- The **repository venv** (`env/`) with the `llmstack` dependencies (`rich`, `psutil`).
- Optional: **Headroom** (request compression, in a separate venv) and, only for browser verifiers, Node + Playwright + Chromium.

### 8.3 Setting up the local environment (`local` backend, no Docker)

```bash
cd /Users/enricopapalini/LocalAI/kowalski-unified
bash bin/install_kowalski.bash                          # creates env/ (see INSTALL.md)
env/bin/python -c "import llmstack, psutil, rich; print('ok')"
brew install node@22 && npm install -g @anthropic-ai/claude-code    # if missing; then: which claude
# optional, Headroom in an isolated venv (INSTALL.md): ~/headroom-env/bin/headroom
# optional, browser verifiers: npm install playwright and a Chromium (variable PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH
# to pass with "execution": {"backend": "local", "env": {...}} in the batch file)
bin/three_loop_batch.bash doctor my-batch.json          # checks everything, read-only (see §8.6)
```

How it works: the job launches `llmstack serve/status/loop/stop` with the **venv's python** from the frozen copy of the controller
(`work/controller-<job>`), with host paths, and the gateway talks **directly** to oMLX (`local` transport,
`http://127.0.0.1:8000/v1`). Neither the container nor the host relay is needed.

What changes compared with Docker (worth knowing):

- **Weaker isolation**: no bridge network, no non-root user, no `--cap-drop ALL`, no RAM limit. The Claude CLI runs with your permissions
  (still limited by the `--safe-mode --restricted` launcher and by the `Read/Write/Edit/Glob/Grep` tools only, but with no operating-system
  sandbox). If the project or its verifier is not trusted, use Docker.
- **No relay**: `host-state-<job>/relay-state.json` is missing, i.e. the relay's ledger that marks an unfinished native operation
  as "uncertain". Uncertainty is still tracked by the gateway (the "poisoned" session) and by the native budget, and the runner enforces it
  the same way (status `blocked`, no replay).
- **Host ports used**: gateway 8790, inference 8787 and, with Headroom, 8789/8788. If another Kowalski session holds them, `doctor` reports it.
- oMLX's native identity (pid + create_time of the listener on 8000) is recorded and re-checked as in Docker mode.

**A private Claude Code client (if the global one is older than 2.1.332).** Nothing global is touched:

```bash
cd <root>                                              # the batch's root folder
npm install --prefix tools @anthropic-ai/claude-code@2.1.332    # npm warns about Node < 22; the package ships a native binary and works
tools/node_modules/.bin/claude --version               # 2.1.332 (Claude Code)
```

then in the batch file (the jobs and `doctor` resolve `claude` on this `PATH`):

```json
"execution": {"backend": "local", "env": {"PATH": "<root>/tools/node_modules/.bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"}}
```

If Headroom needs a tokenizer cache (offline use), add `"TIKTOKEN_CACHE_DIR": "<a folder that already holds the tiktoken files>"` to the same `env`.

### 8.4 Setting up Docker (`docker` backend)

When to use it: isolating the coding and the verifier (bridge network, `--cap-drop ALL`, 4 GiB of RAM, non-root user, only `/work`,
`/fixtures`, `/state` mounted), or verifiers with dependencies you do not want on the host. It is the backend of the `spark` profile.

What the container holds (verified on the experiment's container): Python 3.12 with `rich`, `psutil`, `pytest`, `playwright`; Node 22;
Chromium; Claude Code CLI (2.1.332); a non-root user with `HOME=/work/home`. oMLX stays on the host: the container reaches it through a
**host relay** (`llmstack.omlx_host`, port 8766, started by the runner for every job) at `host.docker.internal`.

```bash
# 1. batch file with execution: {"backend": "docker", "container": "three-loop"}  (see §8.5)
# 2. print the commands (runs nothing)
bin/three_loop_batch.bash docker my-batch.json --image three-loop:local
# 3. build the image from the template and start the container (only with --apply)
bin/three_loop_batch.bash docker my-batch.json --apply build
bin/three_loop_batch.bash docker my-batch.json --apply run
bin/three_loop_batch.bash doctor my-batch.json          # checks container, python/claude inside, port 8766
```

- The **Dockerfile** is `docker/three-loop/Dockerfile`: a *reconstructed template* of the image that was used (not rebuilt from this file: compare it
  with your machine; for projects without a browser you can drop Chromium/Playwright).
- `docker run` uses: `--user <uid>:<gid>`, `--cap-drop ALL`, `--memory 4g`, `--add-host host.docker.internal:host-gateway`, the mounts
  `<root>/work:/work`, `<root>/fixtures:/fixtures`, `<root>/state:/state`, `<root>/client-secret:/run/secrets:ro` and `HOME=/work/home`.
  `init`/`start` create the folders, `work/home` and the relay key `<root>/client-secret/relay.key` (mode 600, once only).
- **Headroom in the container** (optional): a venv in `<root>/work/headroom-runtime` (`docker exec <container> python -m venv /work/headroom-runtime`
  and `/work/headroom-runtime/bin/pip install 'headroom-ai[proxy,code]==0.27.0'`, with the tokenizer cache as in the main README);
  in the batch file `"headroom": {"executable": "/work/headroom-runtime/bin/headroom"}` (a path **inside** the container). Without `headroom` it is not used.
- **Browser verifiers**: `NODE_PATH=/work/tools/node_modules` and `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH=/usr/bin/chromium` are already passed to the commands;
  install Playwright in `<root>/work/tools` (`docker exec -w /work/tools <container> npm install playwright`).
- After a Mac reboot: Docker Desktop, then `docker start <container>` (the runner fails immediately and clearly if it is not running).

### 8.5 Describing the batch: the batch file

A single JSON file (keys starting with `_` are comments). Full example: `examples/three-loop/micro-textkit/batch.example.json`;
for Spark: `examples/three-loop/spark-run-2d/batch.example.json`. Relative paths are relative to the batch file.

| Key | Meaning |
|---|---|
| `root` | Runs folder (created if missing): `work/`, `fixtures/`, `state/`, `plans/`, `record-command.sh` (command journal). Outside the checkout. |
| `profile` | `project` (default: any project) or `spark`. |
| `project` | `project` only: the `threeloop.json` (or its folder). It is **frozen** together with the controller. |
| `execution` | `{"backend": "local"}` (default) or `{"backend": "docker", "container": "name"}`; optional `container_python`, `env` (extra variables for the commands). |
| `python` | Python that runs the worker (default: the repo's `env/bin/python`). |
| `name_prefix` | Prefix of the batch names (`<prefix>-NN`); default: the project folder's name. |
| `model` | `api_model`, `target` (weights snapshot), `api_key_file` (the oMLX key file), optional `label`, `base_url`, `tokenizer_path`, `text_only`, `sampling`, `thinking` (on/off), `thinking_budget_tokens`, `context_tokens` (65536), `output_tokens` (8192), `max_turns` (20), `source`, `description`. |
| `headroom` | `{"executable": "...", "port", "guard_port", "code_aware"}`; absent = no Headroom. |
| `resources` | Overrides the resource profile (default: 64 GiB, OS reserve 8, native limit 50). For 16 GiB of RAM set `target_ram_gib` and consistent values (allowed contexts 4096/8192). |
| `options` | Batch options (§8.6); command-line flags override them. |

To get a ready `model` block from oMLX (it reads `~/.omlx/settings.json`; it writes the key file only with `--write-key`, mode 600):

```bash
bin/three_loop_batch.bash discover                                   # lists the models
bin/three_loop_batch.bash discover --model mlx-community--Qwen4-35B-A3B-4bit --write-key --key-file ~/.config/three-loop/omlx.key
```

### 8.6 Commands and options

```bash
bin/three_loop_batch.bash doctor  BATCH.json          # read-only: venv, claude, oMLX, model, ports, project/SPEC, orphans
bin/three_loop_batch.bash init    BATCH.json          # writes only the plan  <root>/plans/<name>.json
bin/three_loop_batch.bash start   BATCH.json          # plan + freeze + launch the worker and WAIT
bin/three_loop_batch.bash resume  BATCH.json --from <batch>      # a new batch that continues an earlier one
bin/three_loop_batch.bash status  BATCH.json [--name <batch>]    # summary + suggested next step
```

Options (recommended defaults; precedence: default < the batch file's `options` < flag). The flag names replace the variables of the old
wrappers `retry_qwen4_m1.sh` / `replay_qwen4_only.py`:

| Flag (`options`) | Default | Old variable | Meaning |
|---|---|---|---|
| `--max-rounds` (`max_rounds`) | 3 | `MAX_ROUNDS` | Rounds per stalled milestone (1–5). |
| `--round-seed` | `best_checkpoint` | `ROUND_SEED` | The retry round restarts from the best checkpoint (alias `best`); `predecessor`/`fresh` from the starting seed. |
| `--l3-carry on/off`, `--l3-library` | on | `L3_CARRY`, `L3_LIBRARY` | Cross-run L3 library. |
| `--read-lines` | 40 | `READ_LINES` | Per-Read line limit stated in the rules. |
| `--max-turns` | 20 | `MAX_TURNS` | Turns per conversation (1–60). |
| `--explore-after N` | off | `plan.engine_options.explore_after` | After N stalled attempts, one candidate that gains at least as much as it loses (current milestone only) becomes the new base (§3.7). |
| `--visual-retries N` | 0 | `plan.visual_retries` | Spark only: extra attempts when the visual reviewer's complete reply is not a valid verdict (§3.6). |
| `--debt on/off`, `--debt-max-per-stage`, `--debt-max-total`, `--debt-min-stage`, `--debt-allow-class` | on, 2, 3, third milestone, none | `DEBT*` | Technical debt (§3.3). `--debt-allow-class quality` (or `real-play`; repeatable, or `options.debt.allow_classes` in the batch file) is the 2.17 opt-in. |
| `--attempt-digest`, `--symbol-index`, `--learn-from-failures`, `--rotate-work-items`, `--tool-aware-lessons` | on | same names | Engine options 2.13–2.15 (`--embed-workspace` off). |
| `--workspace-map`, `--embed-spec` | on / on if the SPEC ≤ 40 kB | `PROMPT_AIDS` | Workspace map and SPEC in the prompt (`project` profile). |
| `--noop-limit` | 3 | `NOOP_LIMIT` | Consecutive attempts without edits before escalation. |
| `--reuse-wordfreq`, `--prompt-aids` | — | `reuse-wordfreq` | `spark` profile only. |
| `--name`, `--resume-from` | auto `<prefix>-NN` | `RESUME_FROM` | Batch name / batch to continue. |

In the batch file you can also set `options.budget` = `{"max_native_calls", "max_total_tokens", "max_run_seconds"}` per job (defaults 400 / 12,000,000 / 14,400 s;
maximums 10,000 / 100,000,000 / 86,400).

### 8.7 The `project` profile: how it behaves

- **One job per round, all milestones together.** The engine walks M1…Mn; the cumulative tests protect the milestones already passed. The job ends
  `completed` (everything accepted) or `escalated` at the first stalled milestone.
- **Recovery rounds**: an escalated job opens a new round, seeded with the **best checkpoint** of that milestone (with all the hash checks
  and no regressions on earlier milestones). `max_rounds` counts the stalled jobs on the **same milestone**; an escalation on a later
  milestone resets the count.
- **Technical debt** (when on): two consecutive rounds with the same set of failing tests at an eligible milestone → the criteria become
  `progress.debt_ids` of the next job (frozen in the fixture, with the *link* that justifies them in `frozen-inputs`), which accepts the milestone
  with those criteria still failing and carries on. The completed job is verified by the runner (`accepted()`), which **rebuilds the whole debt chain**
  from the earlier rounds' evidence. Outcome: `accepted_with_debt` → batch `completed_with_debt` (exit 3); `completed` only with zero debt.
- **No visual gate** (it belongs to the `spark` profile); the project's verifier is the sole authority.
- `result.json`: `project` (outcome per model), `project_jobs` (one record per job: status, milestone, failing criteria, summary hash, any debt opened),
  `recovery`, `metrics`, `l3`, `controller_revision`, `settings`.
- Resumes (`resume`) also work if the batch stopped in the middle of a job: the interrupted job's checkpoint is used, re-checked with its hashes.

### 8.8 Worked example: the `textkit` micro project

`examples/three-loop/micro-textkit/`: a 3-milestone Python package (slug, word-wrap, CLI), 11 criteria, 12 hidden tests, with work items;
a reference solution in the repository's tests shows that the tests are satisfiable and that the seed fails all of them.

```bash
cd /Users/enricopapalini/LocalAI/kowalski-unified
cp examples/three-loop/micro-textkit/batch.example.json ~/micro.batch.json      # then edit root, model.target, api_key_file
bin/three_loop_batch.bash discover --model mlx-community--Qwen4-35B-A3B-4bit --write-key --key-file ~/.config/three-loop/omlx.key
bin/three_loop_batch.bash doctor ~/micro.batch.json
bin/three_loop_batch.bash start  ~/micro.batch.json         # waits; in another terminal:  ... status ~/micro.batch.json
```

The results of the live trial (section 8.10) are reported below.

### 8.9 Mode A — native commands (one session, one run)

1. **Save the current profile** and prepare a dedicated one (see the main README, three-loop section). In the common file:

```json
{
  "dev_root": "../runs/my-project/workspace",
  "loop_mode": "plan",
  "workflow": {
    "engine": "three_loop",
    "startup": "serve",
    "workspace_approved": true,
    "allow_agent_edits": true,
    "allow_verification_code": true,
    "stop_server_on_complete": false,
    "three_loop": {
      "project_config": "../projects/my-project/threeloop.json",
      "run_dir": "../runs/my-project",
      "max_run_seconds": 14400,
      "max_native_calls": 400,
      "max_total_tokens": 12000000,
      "max_attempts": 8
    }
  },
  "claude": { "max_turns": 20, "tools": ["Read", "Edit", "Write", "Glob", "Grep"] }
}
```

   - `dev_root` **must** be `run_dir/workspace`; `run_dir` new, outside the checkout, disjoint from project/tests/spec.
   - All six `three_loop` fields are required; limits: ≤ 86,400 s, ≤ 10,000 native calls, ≤ 100,000,000 tokens, ≤ 8 attempts per milestone.
   - Set the approval flags **only after** reviewing the workspace and the verifier.
2. **Inspect without the model** (0 calls): `bash bin/kowalski.bash three-loop check` runs the verifier on the seed.
3. **Start the session** (Terminal A: `bash bin/launch_kowalski.bash`) and the run (Terminal B: `bash bin/kowalski.bash three-loop run`; `status`; `resume`).
4. **Monitoring**: dashboard, `run_dir/state.json`, `run_dir/episodes/<Mx>/attempt_NN/`, `governance.jsonl`, `native-budget.json`.
5. **Outcome**: `completed` → verified product in `run_dir/product`.

In mode A the 2.13–2.15 options are `threeloop.json` keys (`agent.attempt_digest`, `agent.symbol_index`, `agent.rotate_work_items`, `memory.learn_from_failures`,
`memory.tool_aware_lessons`, `progress.noop_limit`, …); `max_rounds`, `round_seed`, the L3 library, `resume_from` and `debt` belong **only** to mode B.

### 8.10 Live trial of mode B on the micro project

First live run of the generic batch (2026-12-14): `textkit` micro project, `profile: project`, `execution.backend: local`, Qwen4 on oMLX, Headroom 0.26 on the host, thinking on (4096), 64 GiB profile.

| Batch | Result | Cause / fix |
|---|---|---|
| `micro-01` | `blocked` before any model call (0 native calls) | The generated config lacked the three approvals `three-loop run` requires (`workspace_approved`, `allow_verification_code`, `allow_agent_edits`): the loop stopped with "Set workflow.workspace_approved only after reviewing dev_root". The Spark flow had them in its saved profile; the CLI-generated config did not. **Fixed** in `three_loop_batch.build_plan` (the operator who runs `start` approves the frozen project and its folder). The orphan session was closed with `kill -INT` after checking `native_calls: 0` and no pending reservation. |
| `micro-02` | `bounded_failure`, 3 rounds, 0 native calls | The host `claude` was 2.1.293; every attempt ended `request_rejected` ("Configured Read limits require Claude Code >=2.1.332"). **Fixed** in the environment (private 2.1.332, §8.3) and **`doctor` now fails** on an older client and looks on the `PATH` the jobs will use. |
| **`micro-03`** | **`completed`: M1 4/4, M2 8/8 (+M1), M3 12/12, one round, one attempt per milestone** | 19 native calls, 113,618 input / 26,392 output tokens, 7.5 min. The three milestones were accepted by the independent verifier; the product (145 lines under `textkit/`) was re-run by hand against `hidden_tests`: 12 passed. L3 adopted one store (`v0001`, gate `accepted`). No orphan processes afterwards. |

What the trial proves: batch file → plan → frozen project → `local` backend (venv python from the frozen controller, host paths, direct oMLX, no relay) → managed session with Headroom →
restricted Claude CLI → independent verifier → acceptance → L3, end to end, with `status` and `doctor` coherent before and after.
What it does **not** prove: the round loop with best-checkpoint seeding, technical debt and `resume` in the `project` profile (the model passed everything first time, so those paths
ran only offline), the `docker` backend for `project` jobs, and a project with a UI.

### 8.11 Spark Run 2D: resuming Qwen4 with debt classes, and Qwen3.6 from scratch

Both use the existing Spark runs folder and its running container (`docker` backend, `spark` profile) through the generic tool. Run them **one at a time**, from your Terminal:
two batches cannot share oMLX (the controller requires it idle), and nothing here may start while another batch worker is running (`doctor` says so). The batch files live next to the old scripts:
`<spark root>/batch-qwen4-2.17.json` and `<spark root>/batch-qwen36-2.17.json` (shown below so they can be adapted).

```bash
cd /Users/enricopapalini/LocalAI/kowalski-unified
SPARK=/Users/enricopapalini/LocalAI/runs/spark-staged-20261129T214829Z
```

**One script runs both, one after the other:** `$SPARK/run-spark-2.17-sequence.sh` (first `--check`: guards + `doctor`, starts nothing). It checks that both batch files carry `allow_classes: ["quality"]`, fingerprints the code (`llmstack`, `examples/three-loop`, `bin`, `docker`) and **refuses to start Qwen3.6 if the code changed since Qwen4 began** (each batch freezes a copy of the repository when it is prepared, so "the same code" means nothing may be edited in between), runs `doctor` again before the second experiment (a Qwen4 batch that ends `blocked` can leave a preserved session: the script stops there rather than starting on top of it), keeps the Mac awake with `caffeinate` and logs to `$SPARK/sequence-2.17-<time>.log`. Qwen3.6 is started even if Qwen4 ended `bounded_failure`: they are independent experiments. Steps (0)–(2) below are what it does, and can be run by hand.

```bash
bash $SPARK/run-spark-2.17-sequence.sh --check     # guards + doctor only
bash $SPARK/run-spark-2.17-sequence.sh             # both experiments (hours)
```

**(0) Read-only check of the new rule on the real evidence of batch 32** (no model call): with the default limits the last M6 round is refused for its class; with `quality` allowed the same evidence is approved.

```bash
env/bin/python - <<'CHECK_EOF'
import json
from llmstack.three_loop import debt
summary = json.load(open("/Users/enricopapalini/LocalAI/runs/spark-staged-20261129T214829Z/work/qwen4-offline-32-qwen4-m6-r5/M6/summary.json"))
stages = [f"M{n}" for n in range(1, 7)]
ids = debt.failing_ids(summary["final_verification"])
for allowed in ([], ["quality"]):
    limits = debt.limits_from({"max_total": 4, "allow_classes": allowed}, stages)
    print(allowed, debt.propose("M6", stages, summary, ["AC-4.7", "AC-5.10"], [{"failing": ids}], limits))
CHECK_EOF
```

Expected: `[] (None, 'ineligible_class')` and `['quality'] ({'ids': [..., 'AC-6.14'], 'opened': ['AC-6.14'], ...}, None)`.

**(1) Qwen4: continue batch 32 (M6) with `quality` allowed.** The new batch (`qwen4-offline-33`) re-verifies everything batch 32 accepted (M1–M5, including the two debts), seeds M6 from the best
checkpoint (81/84) and, if two consecutive rounds end with the same failing set, closes M6 as `accepted_with_debt` after the visual gate (the M6 gate has never run yet and may still reject).
Expect roughly one to two hours; the best possible result is `completed_with_debt` (exit 3).

```bash
bin/three_loop_batch.bash doctor $SPARK/batch-qwen4-2.17.json
bin/three_loop_batch.bash resume $SPARK/batch-qwen4-2.17.json --from qwen4-offline-32          # waits for the worker
bin/three_loop_batch.bash status $SPARK/batch-qwen4-2.17.json                                    # from another terminal
```

**(2) Qwen3.6-35B-A3B: the whole Spark series from scratch** (Wordfreq smoke first, then M1–M6; no earlier batch is reused, and the L3 library is empty for this model). The run is launched exactly like the Qwen4 one: **the batch files differ only in the model identity** (`label`, `api_model`, `target`), the batch-name prefix and the absence of `reuse_wordfreq` (Qwen3.6 has no accepted Wordfreq run to reuse). Context 65536, output 8192, 20 turns, thinking on with a 4096 budget and the same sampling (temperature 1.0) apply to both, so the two series differ in the model only. (Earlier Qwen3.6 runs used 49152 / 12 turns / 2048 / 0.6; to reproduce those instead, edit the `model` block.) The first request loads the model, which can take a minute.

**What oMLX does by itself for Qwen3.6 (not set by Kowalski, not set for Qwen4).** oMLX keeps per-model settings in `~/.omlx/model_settings.json`. For `mlx-community--Qwen3.6-35B-A3B-4bit` they currently include **DFlash on** (speculative decoding: a small draft model, `z-lab/Qwen3.6-35B-A3B-DFlash`, proposes tokens that the main model verifies; in principle it changes speed, not the answers) and **TurboQuant KV cache on at 3 bits** (lossy compression of the attention cache, which *can* change quality). Qwen4 has neither. Kowalski neither starts nor configures them and does not hide them: the native settings are read before the batch and frozen in the plan. So the two series are "the same harness", not "the same server settings". If you want a like-for-like model comparison, turn those two off in oMLX **before** starting (a change after preparation makes the batch refuse to continue); if you want to say DFlash was active, confirm in `~/.omlx/logs/server.log` that the drafter was attached and speculative decoding ran.
Debt is on with `quality` allowed, as for Qwen4, so the two series are comparable; to compare without it, delete `allow_classes` from the file (or use `--debt off` for no debt at all).

```bash
bin/three_loop_batch.bash doctor $SPARK/batch-qwen36-2.17.json
bin/three_loop_batch.bash start  $SPARK/batch-qwen36-2.17.json                                   # creates qwen36-offline-01
bin/three_loop_batch.bash status $SPARK/batch-qwen36-2.17.json
# if it stops (bounded_failure / blocked): see section 9, then
bin/three_loop_batch.bash resume $SPARK/batch-qwen36-2.17.json --from qwen36-offline-01 --max-rounds 5
```

The Qwen3.6 batch file (the Qwen4 one differs only in `name_prefix` = `qwen4-offline`, the model identity (`label`, `api_model`, `target`) and
`options.reuse_wordfreq` = `qwen4-offline-05`):

```json
{ "root": "<SPARK>", "profile": "spark", "execution": {"backend": "docker", "container": "kowalski-spark-staged-20261129"},
  "name_prefix": "qwen36-offline", "headroom": {"executable": "/work/headroom-runtime/bin/headroom"},
  "model": {"label": "qwen36", "api_model": "mlx-community--Qwen3.6-35B-A3B-4bit",
            "target": "~/.cache/huggingface/hub/models--mlx-community--Qwen3.6-35B-A3B-4bit/snapshots/38740b847e4cb78f352aba30aa41c76e08e6eb46",
            "api_key_file": "<oMLX key file>", "text_only": true, "sampling": {"temp": 1.0, "top_p": 0.95, "top_k": 20, "min_p": 0.0},
            "thinking": "on", "thinking_budget_tokens": 4096, "context_tokens": 65536, "output_tokens": 8192, "max_turns": 20},
  "options": {"max_rounds": 5, "debt": {"max_total": 4, "allow_classes": ["quality"]}} }
```

**(3) Qwen3.6: resume `qwen36-offline-01` after the visual-gate block (2.18).** M1 had passed its 12 tests; only the visual review of one screenshot was malformed. The resume file
`$SPARK/batch-qwen36-resume.json` has `visual_retries: 2` and `reuse_wordfreq: "qwen36-offline-01"` (the accepted Wordfreq run is re-verified against its own frozen evidence, not re-run);
no stage of that batch was accepted, so the new batch (`qwen36-offline-02`) redoes M1 from the start (about 25 minutes) and then continues M2–M6. It runs on the current code (2.18), which differs from the
code of the Qwen4 experiment: say so when comparing.

```bash
cd /Users/enricopapalini/LocalAI/kowalski-unified
SPARK=/Users/enricopapalini/LocalAI/runs/spark-staged-20261129T214829Z
bin/three_loop_batch.bash doctor $SPARK/batch-qwen36-resume.json
bin/three_loop_batch.bash resume $SPARK/batch-qwen36-resume.json --from qwen36-offline-01
bin/three_loop_batch.bash status $SPARK/batch-qwen36-resume.json
```

If a malformed reply occurs it is now kept: look at `qwen36-offline-02-qwen36-m1/M1-vision-review/*.json` → `malformed_attempts`.


**(4) Qwen3.6: continue `qwen36-offline-02` from M3 with the exploratory step (2.19).** One script does the guards, `doctor`, the resume and `status`:
`$SPARK/run-qwen36-explore.sh` (first `--check`, which starts nothing). It uses `$SPARK/batch-qwen36-explore.json`: same model, sampling (temperature 1.0), context, turns, debt and
`visual_retries: 2` as `qwen36-offline-02`, plus `engine_options.explore_after: 2`; Wordfreq is re-verified from `qwen36-offline-01`. M1 and M2 are re-verified and reused; M3 restarts from the best checkpoint
(34/41, the state in which the drones are not yet moved). Only the exploratory step differs from the stopped run, so a change in behaviour is attributable to it. The new batch is `qwen36-offline-03`.
oMLX and the Docker container must be running (`doctor` says so).

```bash
bash $SPARK/run-qwen36-explore.sh --check
bash $SPARK/run-qwen36-explore.sh
```

After it ends, look in `qwen36-offline-03-qwen36-m3*/M3/state.json` → `steps.M3.explorations` to see whether, when and at what trade the base moved.


Record the outcomes in the trial log (both language versions of this guide).

---

## 9. Guide 3 — Continuing the run after an error

### 9.1 Rules that always apply

1. **Never** delete, rewrite or reuse run/batch folders: "Old evidence is never reused or reset". Every restart creates a new job/batch.
2. **No automatic replay** of an uncertain native request: if a job is `uncertain`, restart it deliberately (new job); do not "unblock" it.
3. Orphan processes (relay, managed session) are **preserved** by the controller when the state is uncertain: stopping them is the operator's decision.
4. A batch name is never reused; the tool picks the first free one.

### 9.2 Diagnosis

With the generic batch: `bin/three_loop_batch.bash status BATCH.json [--name <batch>]` (summary, last job, error and a **suggested next step**) and
`bin/three_loop_batch.bash doctor BATCH.json` (environment, oMLX, ports, **orphan processes**). For the details:

```bash
R=<root>/work                                                   # the batch file's work folder
python3 -c "import json;d=json.load(open('$R/<batch>/result.json'));print({k:v for k,v in d.items() if k not in('spark','wordfreq','project','metrics','l3')})"
tail -20 $R/<batch>/worker.log
cat  $R/<job>/loop-exit.json ; ls $R/<job>/                      # job = the last `last_stage.work`
tail -c 1500 $R/<job>/gateway.log
grep -v "MTP\|Cache phase\|prefix cache\|Prefix cache\|Reserved" ~/.omlx/logs/server.log | tail -30   # oMLX side
```

Evidence of an attempt: `<job>/<stage>/episodes/<Mx>/attempt_NN/{prompt.md,transcript.jsonl,verify.json,executor.json,role-failure.json,gateway-events.jsonl}`
(in the `project` profile the stage is `project`). Comparative summary of all batches (read-only):
`env/bin/python -m llmstack.tools.summarize_three_loop_runs <root> --out <dir> [--until <batch>]`.

### 9.3 States and what to do

**Engine (the job's `state.json`/`summary.json`):**

| State | Meaning | Can it `resume`? | Action |
|---|---|---|---|
| `running` | interrupted midway | yes, if no native reservation is pending | `three-loop resume` |
| `learning_failed` | L3 did not adopt the memory | yes | `resume` |
| `completed` | every milestone accepted | re-verifies the product | nothing to do |
| `escalated` | milestone in stagnation / no edits / attempt budget | no (terminal) | a new run seeded from the best checkpoint (§9.5) |
| `budget_exhausted` (429) | time, call or token budget used up | no (budgets are frozen) | a new run with larger budgets, seeded from the checkpoint |
| `uncertain` | native request unfinished / session poisoned | no | deliberate session restart (and oMLX if needed), a new run from the checkpoint |
| `verification_failed` / `blocked` | verifier / integrity error | no | read `summary.reason`, fix the cause, a new run |

**Batch runner (`result.json`):**

| `status` | Meaning | Action |
|---|---|---|
| `completed` | all stages/milestones accepted | done |
| `completed_with_debt` (exit 3) | all accepted but with open debt | decide whether to accept it or repay it (§9.7) |
| `bounded_failure` | a stage/milestone used up its rounds | `resume BATCH.json --from <batch>` (possibly `--max-rounds 5`), consider debt, analyse the blocked criterion |
| `blocked` | infrastructure/integrity error (`error`) | see the table below, then `resume ... --from <batch>` |
| `smoke_failed` | Wordfreq does not pass | Spark is not started; fix the cause |

### 9.4 Known errors → action

| `error` / symptom | Cause | What to do |
|---|---|---|
| `Host relay port 8766 is already occupied` | orphan relay of an earlier batch | `lsof -nP -iTCP:8766 -sTCP:LISTEN`; check `host-state-<job>/relay-state.json` (`status: idle`, `operation_id: null`) and then `kill <pid>` |
| `Managed session is unowned, busy, or uncertain` / `Generation state is uncertain` | poisoned session (unfinished native request or invalid response) | see 9.6: clean up the orphans; if `relay-state.json` is `uncertain` with the **same** oMLX identity, the new batch refuses to start → restart oMLX (new PID); then resume |
| `Managed server exited during startup` / Docker does not answer | container down after a reboot | start the container (`docker ps`); the runner runs `check_container` |
| `Local HTTP 422/502 … Headroom` | empty reply or Headroom error in the tool-gate probe or in a request | read `state/<job>-<Mx>/logs/headroom-*.log`, `…-traffic.jsonl`; if there were zero native calls and no pending reservation, relaunch with resume |
| `oMLX returned an error object (…)` | oMLX reported an unclassified error in the body (keepalive) | read `server.log`; it stays fail-closed |
| `Acceptance inputs do not match the frozen job` | (fixed in 2.13+) resume of a resume | use the current controller |
| `Frozen controller or fixture source changed` | a frozen file was touched | never modify `work/<batch>/source`; create a new batch |
| `Batch name already exists` | name taken | use the tool's automatic name |
| `Native settings changed after preparation` / `Native process changed` | oMLX restarted or settings changed after `prepare` | create a new batch (`prepare` re-reads the identity) |
| `Native server is not idle` | a request is still running in oMLX | wait, or deliberately stop the load, then a new batch |
| `duration_budget_low` | less than 20 minutes of time budget | the milestone closes cleanly; a new round/batch |
| Stage blocked with 1–2 fixed criteria | the model is out of hypotheses | technical debt (§9.7); rotation is already on |
| `Visual review failed: Every visual check requires a Boolean …` / `Visual evidence does not match the frozen model and capture` | the visual reviewer's complete reply for one image was not a valid verdict (batch `blocked`) | read `malformed_attempts` in `<job>/<Mx>-vision-review/<image>.json` (2.18 keeps the raw text); if it looks sporadic, resume with `visual_retries` ≥ 1 (§3.6, §8.11) |

### 9.5 Continuing mode A after `escalated` / `budget_exhausted` / `uncertain`

The run cannot be resumed, but the good work must not be lost: **seed a new run with the best checkpoint.**

1. Find the checkpoint: `run_dir/state.json → steps.<Mx>.best_snapshot` (and `best_workspace_sha`, `best_evidence`, `best_evidence_sha`).
2. Verify integrity (tree and evidence hashes):

```bash
cd /Users/enricopapalini/LocalAI/kowalski-unified
env/bin/python - <<'E'
import json
from pathlib import Path
from llmstack.three_loop.reference.util import tree_hash, digest
run = Path("../runs/my-project")                         # run_dir of the stopped run
step = json.loads((run/"state.json").read_text())["steps"]["M3"]        # the failed milestone
snap = Path(step["best_snapshot"])
assert tree_hash(snap) == step["best_workspace_sha"], "snapshot altered"
assert digest(json.loads(Path(step["best_evidence"]).read_text())) == step["best_evidence_sha"], "evidence altered"
print("ok", step["best_passed"], "/", step["total"], snap)
E
```

3. Create a **copy** of the project folder with `seed/` replaced by the snapshot (the original folder stays intact), a **new** `run_dir`,
   and (if needed) larger budgets in the common config. The engine re-verifies the already accepted milestones with no edits
   (`initial_workspace_verified`) and works only on the first one that is not accepted.
4. Restart the session (if it was `uncertain`: deliberate stop → restart; restart oMLX if `relay-state.json` is `uncertain`), then `three-loop check` and `three-loop run`.

### 9.6 Continuing the batch after a `blocked` (or a `bounded_failure`)

1. **Read** `result.json` (`error`, `last_stage`, `recovery`) and the job's log (9.2). If the block is a session problem, it is **not a failure of the work**:
   the rounds already recorded and the round in progress keep their checkpoints.
2. **Clean up the orphans** (`doctor` lists them), after checking that they have no pending operations. `docker` backend:

```bash
lsof -nP -iTCP:8766 -sTCP:LISTEN                                       # orphan relay → kill <pid> if relay-state.json is idle
cat /Users/enricopapalini/LocalAI/runs/spark-staged-20261129T214829Z/host-state-<job>/relay-state.json
docker exec kowalski-spark-staged-20261129 ps -eo pid,etime,args | grep -i "llmstack\|headroom"
docker exec kowalski-spark-staged-20261129 kill -INT <pid llmstack serve>      # orphan managed session; then any Headroom
```

   `local` backend: no relay; look for leftover `llmstack serve` / `headroom` processes (`ps aux | grep -i "llmstack serve\|headroom"`) and stop them with `kill -INT <pid>`.
3. `docker` backend only: if `relay-state.json` was `uncertain` **and** the oMLX identity has not changed, the new batch refuses to start (`Unsettled native work`):
   check that oMLX is idle and **restart it deliberately** (new PID).
4. **Relaunch** with the batch file: `bin/three_loop_batch.bash resume BATCH.json --from <batch> --max-rounds 5` (same as `start --resume-from`). The resume re-checks
   every accepted stage/milestone (including those with debt) against the evidence of the batch that produced them and restarts from the best checkpoint (recorded rounds +
   the interrupted round, with hash checks). `project` profile: it restarts from the checkpoint of the last job (or from the product that carries the debt just opened).

(Optional, read-only, `spark` profile) to **simulate** the resume and see what will be reused:

```bash
cd /Users/enricopapalini/LocalAI/kowalski-unified
env/bin/python - <<'E'
from pathlib import Path
from llmstack.tools import run_three_loop_validation as r
w = r.Worker(Path('<root>/work/<batch>/manifest.json'))
w.plan["name"], w.plan["resume_from"] = "simulation", {"batch": "<batch>"}
done, best = w.resume_state(next(m for m in w.plan["models"] if m["label"] == "qwen4"))
print([(o["stage"], o["status"], o["passed"], o["total"]) for o in done])
print(best and {k: str(best[k])[-60:] for k in ("passed", "total", "round", "snapshot")})
E
```

### 9.7 Managing technical debt

- **When it triggers**: the same set of failing tests at the end of 2 consecutive rounds (inside the batch), ≤ `max_per_stage` new, a non-structural class, visual gate passed.
- **How to see it**: stage `accepted_with_debt` with `debt = {ids, opened, carried, basis, job_status}` in `result.json`; `step.debt` and `summary.debt` in the job.
- **Thresholds**: `--debt-max-per-stage`, `--debt-max-total`, `--debt-min-stage`, `--debt-allow-class` (2.17); `--debt off` restores the previous behaviour (failed stage = end of the series).
- **Debt is not a success**: the final outcome is `completed_with_debt` (exit 3). To close it for real it must be repaid (the test passes) or fixed by hand
  and verified with the independent verifier; a manual intervention must be recorded as such, not as an engine result.
- Debt does not hide regressions: a milestone is accepted only if **all the other** tests pass and the criteria in debt are still failing at the checkpoint.

### 9.8 When to stop insisting

If after rotation all the work items still fail with *real* attempts (edits present, no gain) and the evidence shows that the model cannot
form hypotheses from the error message, the limit is the model or the design of the tests (§7.1 point 5). Levers not yet exhausted: more
informative test messages, a lower `REASONING_TOKENS`, `embed_workspace` (experimental), smaller work items; then accept `completed_with_debt` as the result.

---

## 10. Appendix: file map and useful commands

| File | Role |
|---|---|
| `llmstack/three_loop/engine.py` | L2: milestones, attempts, checkpoints, rotation, debt waiver, failure learning |
| `llmstack/three_loop/memory.py` | L3: dream, schema review, spec check, `recheck_seed`, `validate_store` |
| `llmstack/three_loop/l3_library.py` | Cross-run L3 library (append-only, hash chain) |
| `llmstack/three_loop/debt.py` | Debt policy (thresholds, `propose`) |
| `llmstack/three_loop/run_metrics.py`, `llmstack/tools/summarize_three_loop_runs.py` | Metrics and archive summary |
| `llmstack/three_loop/reference/{config,prompts,spec,verify}.py` | Configuration, prompts, SPEC parser, verifier (adapted from loopeng4aiagents, Apache-2.0; see `PROVENANCE.json`) |
| `llmstack/three_loop/{runner,commands,adapter,ledger,native_budget}.py` | Integration with the managed Kowalski session, `three-loop` commands, budgets |
| `llmstack/tools/run_three_loop_validation.py` | Batch runner (prepare/run, `spark`/`project` profiles, `docker`/`local` backends, rounds, resumes, debt, Spark visual gate) |
| `llmstack/tools/three_loop_batch.py`, `bin/three_loop_batch.bash` | Generic CLI: batch file → plan; init/start/resume/status/doctor/discover/docker |
| `docker/three-loop/Dockerfile` | Template of the execution image (`docker` backend) |
| `llmstack/m4/{common,protocol,gateway}.py`, `llmstack/omlx.py` | oMLX gateway/adapter: `CompletedRejection`, retry on an empty reply, reasoning history, reasoning-field classification |
| `examples/three-loop/micro-textkit/` | **Micro project** (3 milestones, 11 criteria, 12 tests) with `batch.example.json`; reference solution in `tests/three_loop/micro_reference/` |
| `examples/three-loop/wordfreq/` | Small example project (3 milestones, 15 tests) — a model for hidden tests |
| `examples/three-loop/spark-run-2d/` | Large example (6 cumulative milestones, browser verifier, visual gate); README with sections 2.13/2.14/2.15; `batch.example.json` for the `spark` profile |
| `QWEN4-VALIDATION-CHANGES.md` | Technical list of changes per version |
| `runs/spark-staged-…/{replay_qwen4_only.py,retry_qwen4_m1.sh,check_qwen4_settings.sh,LAYOUT.md}` | Historical scripts (replaced by `three_loop_batch`) and a description of the runs folder (outside the repo) |

Commands:

```bash
# tests
env/bin/python -m pytest tests/three_loop -q -p no:cacheprovider
# mode A
bash bin/kowalski.bash three-loop check | run | status | resume
# mode B (generic batch)
bin/three_loop_batch.bash doctor|init|start|status BATCH.json ; bin/three_loop_batch.bash resume BATCH.json --from <batch>
bin/three_loop_batch.bash discover [--model ID --write-key] ; bin/three_loop_batch.bash docker BATCH.json [--apply build|run]
# archive
env/bin/python -m llmstack.tools.summarize_three_loop_runs <runs_root> --out <dir> [--until <batch>]
```

Quick glossary: **stage** = a job with cumulative milestones M1..Mk; **round** = a new attempt at a failed stage (a new job); **work item** =
a sub-assignment of a milestone; **checkpoint** = the best verified workspace; **debt** = criteria kept failing by an explicit operator decision;
**fail-closed** = when in doubt the controller stops and preserves the evidence.

---

## Trial log

| Date | What | Outcome |
|---|---|---|
| 2026-12-13 | Full suite after 2.16 and the fix of the audit tests | 2865 tests passed, no failures (`project` profile, `local`/`docker` backends, CLI, micro example). |
| 2026-12-14 | Batch 32 (Spark, Qwen4, 2.15) finished | M5 `accepted_with_debt` (62/64); M6 `bounded_failure` 81/84, only AC-6.14 (`quality`, no debt) new; §2.3. |
| 2026-12-14 | Live trial of the generic batch on `textkit`, `local` backend, oMLX + Qwen4 | `micro-01` blocked (missing approvals), `micro-02` failed (Claude 2.1.293 < 2.1.332), **`micro-03` completed 12/12**; both causes fixed; §8.10. |
| 2026-12-14 | 2.17 implemented: `debt.allow_classes` | Red-then-green tests for the policy, plan validation, acceptance, `run_job` and the CLI; four mutations (propose ignores the option, class check removed, acceptance with default limits, never-list removed) are each caught. Commands to try it in §8.11. |
| 2026-12-14 | Full suite after the live-trial fixes | 2872 passed, 5 skipped (7 new tests: approvals, Claude version, failure class with debt, project job metrics). |
| 2026-12-14 | Full suite after 2.17 (debt classes, container Claude check) | 2891 passed, 5 skipped. |
| 2026-12-14 | **Spark, Qwen4: `qwen4-offline-01`** = resume of batch 32 with the 2.17 code and `debt.allow_classes: ["quality"]` | **`completed_with_debt` (exit 3), 1.5 h.** M1–M5 reused (M4, M5 with debt); M6 **`accepted_with_debt` 81/84**: two rounds of 3 attempts each, every attempt 81/84 with **0 edits**, `turn_budget_no_edits`; same failing set (AC-4.7, AC-5.10, AC-6.14) at the end of both, so debt opened for AC-6.14 (`quality`), the M6 visual gate passed (5 calls, negative control ok). The model did not repair anything: the debt closed the series, it did not make the product correct. |
| 2026-12-14 | **Spark, Qwen3.6: `qwen36-offline-01`** (from scratch, same code and options) | **`blocked` after 35 min.** Wordfreq 15/15 accepted; M1 12/12 accepted by the independent verifier (2 attempts, 7→12); then the **visual gate aborted**: the reviewer's reply for `phone-title` was not a valid verdict ("Every visual check requires a Boolean and a specific bounded observation"), the aggregate stopped at 4 of 5 calls and the runner refused it (`Visual evidence does not match the frozen model and capture`). Fail-closed by design; no product defect shown. The raw reply is not stored. |
| 2026-12-14 | Stand-alone replay of the failing Qwen3.6 visual review (`/tmp/visual-diag`, outside the batch, nothing in it was written) | **Not reproduced.** ~75 native calls with the same prompt, the frozen `visual-host-model.json` and the saved screenshots: phone-title ×~40 (warm cache), the whole 5-call gate sequence ×3, 15 cold-cache calls (stage number varied to bust the prefix cache): **all valid verdicts**. Outputs are not deterministic even at temperature 0 (199–230 completion tokens). Conclusion: the original malformed reply (203 tokens) was a rare, unreproducible model output; its content is unknown because the raw reply is not stored. Side finding: the aggregate report shows a *secondary* error ("Visual verdict schema or stage is invalid") that masks the real one, which is only in the per-image report. |
| 2026-12-14 | **2.18 implemented**: malformed visual replies recorded, and optionally retried (`visual_retries`) | Red-then-green tests at three levels (single review, aggregate, runner/CLI); six mutations (retry on any error, finish_reason made retryable, failed attempts not counted in usage, attempt-count check removed, runner ignoring the plan's retries, runner usage without failed attempts) each caught. Suite: 2938 passed, 5 skipped. |
| 2026-12-15 | **Spark, Qwen3.6: `qwen36-offline-02`** (resume of 01, 2.18, `visual_retries` 2; stopped by the operator in M3 round 4 after 5.4 h) | M1 accepted (4 attempts, 10→12), M2 accepted (6 attempts, 6→24); the first run in which the visual gate passed for Qwen3.6 here. **M3 not closed**: rounds 1–3 ended 29 → 34 → 34 of 41 (`attempt_budget_exhausted`, `attempt_budget_exhausted`, `stagnation`), round 4 interrupted (`uncertain`, connection reset when oMLX was stopped). Analysis: the seed passes AC-3.7 and AC-3.17 only because drones are never moved (`stepTick` does not call `releaseDrones`/`moveDrones`); every real fix exposes drone-movement bugs, loses those two *protected* passes and is rolled back (best checkpoint never improved after r2: 24 of 24 attempts in r2–r3 rejected). Qwen4 wired everything in one coherent edit (31→36 with no regression). Also 4 of 24 M2/M3-r1 attempts ended `load_error` (a syntax error left by an edit), and this run used temperature 1.0 (Qwen3.6's earlier runs used 0.6). |
| 2026-12-15 | **2.19 implemented**: exploratory checkpoint step (`explore_after`, set to 2 for the Qwen3.6 continuation) | Red-then-green engine tests (16: off = unchanged, threshold, equal trade, bad trade, earlier milestone, one per milestone, executor failure, counter reset, validation); seven mutations of the rule each caught; plan/CLI plumbing tested. Suite: 2957 passed, 5 skipped. Script and batch file for the continuation prepared (§8.11 step 4). |
