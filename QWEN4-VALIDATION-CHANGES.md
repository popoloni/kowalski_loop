# Qwen4 Spark validation changes (merged 2026-12-12)

Merged into this tree from the former runs/.../work/qwen4-only-source. Replaced files are backed up in
.update-backups/before-qwen4-validation-merge-*. Every change is opt-in through the batch plan or a config key; old plans behave as before.

- m4/protocol.py, m4/gateway.py: a completed reply with no text and no tool call is retried once (EmptyCompletionError);
  only the latest turn's reasoning is resent to the native model (reasoning_history = latest | all).
- three_loop/reference/prompts.py, three_loop/engine.py, three_loop/reference/config.py: optional agent.embed_spec (full SPEC.md in the prompt)
  and agent.workspace_map (files, scripts loaded by index.html, unloaded scripts); no new start-up requirement; absent keys leave config digests unchanged.
  Engine does not start an attempt with less than 20 minutes of run time left (ends the milestone cleanly as duration_budget_low).
- context_budget.py, managed_config.py: 65536-token context allowed in the local-64g profile.
- tools/check_spark_visual.py: verdict Booleans accept true/yes/1 and false/no/0/null; profile qwen4-installed-current-v1 records the installed Qwen4 settings instead of comparing them.
- tools/run_three_loop_validation.py: single-model plans, reuse of an accepted Wordfreq run (reuse_wordfreq), recovery rounds (max_rounds),
  best-product seeding between rounds (round_seed) and between batches (resume_from), turn cap 12-20, context 49152/65536,
  larger Spark budgets, Docker container check, relay clean-up after a start-up failure, .DS_Store ignored in the frozen inventory.
- examples/three-loop/spark-run-2d/prepare_stage.py: spec embedded for every stage, workspace map, integration and renderer rules.

## 2.13 (controller revision 2.13-l3-carry)

See the "2.13" section of examples/three-loop/spark-run-2d/README.md for every new plan and config key and its default.
New: three_loop/l3_library.py (cross-run L3 library), three_loop/run_metrics.py and tools/summarize_three_loop_runs.py
(measurement), engine seed/recheck/failure learning/attempt digest/no-op handling, honoured progress limits, checkpoint
seeding with full integrity checks, max_turns up to 60 (managed_config cap raised from 48), read_lines, engine_options.
Test-suite changes needed by earlier Qwen4 edits: the offline runner fixture stubs check_container, test doubles accept the
extended run_job signature, the Spark Spark budgets are 400 calls / 12M tokens / 14400 s, the common configuration accepts
65536-token contexts and up to 60 turns, and prepare_stage prompt aids are opt-in (prompt_aids) so 2.12 output is unchanged.

## 2.14 (controller revision 2.14-technical-debt)

Optional technical debt (plan key `debt`: false/absent = off; true or an object with max_per_stage=2, max_total=3, min_stage=M3 as defaults): a stage that stays at a few failing criteria for 2 consecutive rounds closes
as `accepted_with_debt` after the normal visual gate, the criteria are carried to the next stage (`progress.debt_ids`) and the
batch can only end as `completed_with_debt`, never `completed`. See the "2.14" section of
examples/three-loop/spark-run-2d/README.md. New: three_loop/debt.py (policy). Changed: engine (waiver of declared debt), runner
(`accepted(debt=)`, inheritance between stages, resume, statuses, exit code 3), prepare_stage (`previous_debt`), summarizer and
metrics (`accepted_with_debt`). Worker exit code is 0 only for `completed`.

## 2.15 (controller revision 2.15-work-item-rotation)

Work-item rotation (an attempt that gains nothing sets its work item aside), tool-aware lesson wording, failure learning skipped
when no attempt edited anything, and an experimental embedded workspace source; see the "2.15" section of
examples/three-loop/spark-run-2d/README.md. The 8-attempt cap per milestone (ledger.validate_limits) is deliberately unchanged;
more attempts come from `max_rounds` (up to 5).

Also in 2.15: oMLX reports a failure that happens after its JSON keepalive has sent HTTP 200 as an error object in the body
(`{"error": {"code": "invalid_tool_call" | "incomplete_tool_call", ...}}`, see omlx/server.py `_ToolCallGenerationError`). The adapter
used to read such a body as a response with the wrong `model` (502) and the gateway then poisoned the session and left the native
budget reservation pending, which blocked the whole batch (batch 31, attempt 8, the first `invalid_tool_call` in every oMLX log).
It is now a `CompletedRejection` (llmstack/m4/common.py; `EmptyCompletionError` is a subclass): the budget is settled (the reserved
output is charged), the session stays usable and the gateway resubmits the same request exactly once (event
`completed_rejection_retry`); a second one in a row is fatal as before. Any other error object keeps its message and is still an
unclassified failure that poisons the session.

## 2.16 (controller revision 2.16-generic-batch)

The batch runner is generic: `plan.profile` is `spark` (unchanged) or `project` (any threeloop.json project: one job per round covers every
milestone; rounds, best-checkpoint seeding, resume and technical debt follow the milestone that stalled), and `plan.execution` selects the
`docker` backend (container + host relay, the historical behaviour) or `local` (the venv's python from the frozen controller copy, host
paths, direct oMLX, no relay). New: llmstack/tools/three_loop_batch.py and bin/three_loop_batch.bash (init, start, resume, status, doctor,
discover, docker), docker/three-loop/Dockerfile (template), examples/three-loop/micro-textkit (with batch.example.json) and the Spark
batch.example.json. Changed: run_three_loop_validation.py (profiles, backends, project job loop, resume_project_state, debt chain
verification for project jobs, plan.budget), three_loop/runner.py (runtime.json records the direct listener identity), run_metrics.py
(milestone parameter). The operator guide is LOCAL-THREE-LOOP_README.md.

## 2.19 (controller revision 2.19-exploration)

progress.explore_after (optional integer >= 2; plan engine_options.explore_after; CLI --explore-after): after N attempts in a row without improvement, one candidate per milestone job that
gains at least as many criteria as it loses, whose losses all belong to the current milestone and whose executor ended cleanly, becomes the new checkpoint (state: `explorations`, history
`explored`, event `checkpoint_explored`). Absent = no change in behaviour, prompts, digests or state. Motivated by qwen36-offline-02 (M3): vacuous passes protected the unwired state.

## 2.18 (controller revision 2.18-visual-retries)

check_spark_visual.check records every complete-but-malformed visual reply (`malformed_attempts`: bounded raw text, hash, usage) and, with `malformed_retries` > 0 (plan key `visual_retries`,
0-3, spark profile, default 0), sends the same request again up to that many extra times; only a malformed verdict is retried (never transport failures, incomplete replies, settings drift, or a valid
negative verdict). check_spark_capture.review accounts for every attempt (`native_post_attempts`, usage, `max_native_calls` = 5 x (1+N), `malformed_retries_allowed/used`) and reports the real
error instead of "schema or stage is invalid". The runner passes `--malformed-retries` only when N > 0 and re-derives the accounting at acceptance. CLI: `--visual-retries`, `options.visual_retries`.

## 2.17 (controller revision 2.17-debt-classes)

plan.debt.allow_classes (default []; only `quality` and `real-play` may be named, `visual`, `hook-contract` and `dom` never): criteria of an allowed class may become technical
debt under every other existing rule. three_loop/debt.py (limits_from validates, propose honours it), batch CLI flag --debt-allow-class, validate_plan message. Acceptance
re-derives debt with the plan's limits, so a resume must repeat the option to re-verify such a debt. The engine is unchanged (it waives by id): prompts and digests are identical
with the option off or on. `doctor` also checks the Claude client inside the docker container (>= 2.1.332).

### 2.16 follow-ups after the first live runs (2026-12-14)

- three_loop_batch.py: the generated config now carries workflow.workspace_approved / allow_verification_code / allow_agent_edits (the loop refused to start without them);
  `doctor` checks that the `claude` found on the jobs' PATH (execution.env.PATH when given) is >= 2.1.332, the version the configured Read limits require.
- run_metrics.failure_class ignores criteria waived as technical debt (inherited debt was reported as "regression"); a completed project job is measured per attempted
  milestone (`<job>:<milestone>` in result.json metrics) instead of producing empty metrics.
- m4/protocol.py (openai_to_anthropic): without thinking, any reasoning field is "Unexpected reasoning"; the representation check applies only with thinking on
  (fixes two audit tests that already failed on the base code).
- Docs: LOCAL-THREE-LOOP_README.md (English) and LOCAL-THREE-LOOP_LEGGIMI.md (Italian) gained section 1.1 (flows and backends), the batch 32 analysis (2.3), the micro-project trial (8.10)
  and error rows 19-21.
