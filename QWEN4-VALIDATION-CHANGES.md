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
