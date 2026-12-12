# Unified Kowalski: validation record


> **Audit build 2.1:** monitoring fixes, backend-specific response replay and a live read-only `dashboard --verify --json` check are documented in [DASHBOARD-AUDIT.md](DASHBOARD-AUDIT.md). The validation figures below are the original 2.0 record; the current audit report records the additional checks.

*7 October 2026 · integration 2.0 · controller package 0.2.0*

## Scope actually executed

**123 model-free tests passed in the final grouped run.** The tests ran on Linux with Python 3.13.5. Python 3.11 syntax compatibility was additionally checked without executing on Python 3.11. Native macOS inference, the real Claude Code executable, and model runs of the downloaded Raschka suite were **not executed here**.

The five final pytest transcripts in `validation/` are the evidence for this count. Deselected counts in the split unified runs are not additional tests. The groups are disjoint.

| Final test group | Passed | What it covers |
|---|---:|---|
| Controller/protocol and selected historical regressions | 97 | 87 existing native integration tests, 9 selected original Kowalski regressions, 1 normal README command test |
| Unified configuration and selection | 14 | Canonical file only, strict schema, exact two models, code-approval hash, normal dispatch, no second initialization, occupied-port refusal |
| Unified lifecycle | 4 | Both model identities through normal startup, shared dashboard/client session, live selection refusal, stale-session header refusal |
| Configuration drift and failure | 4 | Manual configuration edits, restart identity, ignoring old DFlash/foreign-session metrics, a dead native generation worker |
| Claude, evaluation and automatic dashboard | 4 | Isolated Claude environment, a stub Claude process calling the real local gateway through normal interactive startup, synthetic scorer progress/result provenance, actual pseudo-terminal dashboard startup and owned-process shutdown |
| **Total** | **123** | No model weights or real API credentials used |

The 26 new unified tests are in `tests/unified/`. They start actual local HTTP subprocesses and the real Kowalski manager, gateway and dashboard. Only native model preflight/token counting and the model responses are replaced by explicit fixtures. The Claude process is a stub executable; the evaluation task/scorer used by the new session test is synthetic, not a counterfeit Raschka score. The earlier native integration tests also exercise an actual pytest verifier on a benign fixture with a stub editor.

## Important behavior verified

Only `llmstack_config.json` supplies model selection, ports, runtime paths and policy. Normal startup does not enter the old large-machine supervisor. Model selection changes the canonical file and refuses while the service holds its lifecycle lock. Manual file edits cause a configuration mismatch; they do not reconfigure a running model invisibly.

The gateway, dashboard, interactive client and result artifacts agree on the same session ID, configuration path and semantic digest. Requests carrying an old session ID are rejected after restart. Another model or URL cannot be silently substituted. Dashboard rows exclude old DFlash and foreign-session events. Unsupported GPU/power counters remain unavailable.

The pseudo-terminal test starts the actual automatic dashboard child and confirms it receives the owning session ID and canonical config path. The standard stop command terminates that child and the synthetic native backend, leaving no live owned child behind. The worker-death test does not accept a listening HTTP socket as a successful generation service.

No controller test enables networked model inference, changes wired-memory limits, downloads a checkpoint, or installs into the existing model environments.

## Additional checks

The final delivery includes results of Python parsing/compilation, Bash syntax checks, common-configuration validation, local documentation-link checks, HTML rendering and archive hash validation. A synthetic-session dashboard preview is clearly labelled as such; its memory and token values must not be read as Mac/model measurements.

The source keeps original legacy modules and documentation for reference. Historical project configuration examples have been preserved as `.txt` documents under `docs/`, not as additional runtime configuration files. The old native opt-in guides now redirect to the unified guide.

## Historical test-suite limitation

An unfiltered `pytest tests --collect-only` encounters **three legacy collection errors** because `watchdog` is not installed in this container: `test_phase2_modes.py`, `test_phase3_5_loop_strategy.py` and `test_phase3_pluggable_gates.py`. The full collection output is retained as `validation/legacy-collection-limit.txt`.

Those legacy watcher modules are not loaded by the supplied managed-local workflow. The dependency is declared in the optional `legacy` extra. The full historical suite is **not claimed to pass**, and no result is hidden inside the 123-test count. Installing that optional dependency and running the historical tests is a separate step, not a prerequisite for this native two-model controller.

## Reproduce the executed controller checks

After installing the controller with `bin/install_kowalski.bash`, from its repository root:

```bash
env/bin/python -m pytest tests/m4 tests/unified tests/test_phase3_init_wizard.py tests/test_phase4_active_model_detection.py tests/test_readme_commands.py -q
```

This command runs synthetic fixtures, not local-model evaluations. To test the real models, use the normal startup/live tool gate and the explicitly accepted evaluation commands in `UNIFIED-QUICKSTART.md`.

## Live checks still required on the Mac

The original downloaded checkpoints and inference environments are reused, but the new gateway, context accounting and Claude tool budget change the complete workload. Confirm actual native loading, memory pressure, completed tool round trip, a short interactive Claude task, then one coding problem before the whole pack. Do not replace the gate with a saved success flag. Failed readiness, excess context, transport failure or rejected tool output remain failures to investigate.

The external verifier executes candidate Python under its OS user permissions. Claude's restricted file-tool scope is not an OS sandbox for that verifier. Use an isolated account or VM without secrets and review the suite before code execution. No current model score or performance claim follows from these controller tests.
