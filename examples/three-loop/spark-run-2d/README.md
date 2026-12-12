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
