# Direct-mode patch 2.8: validation and evidence limits

8 October 2026. This is an implementation test report, not a model benchmark.

## Completed test groups

| Group | Passed | Skipped | Evidence |
|---|---:|---:|---|
| Existing core, backend/dashboard and selected historical regression tests | 170 | 0 | `validation/direct/core-regression-final.txt` |
| Existing tokenizer, context, tool-contract, Claude-toolset, message-role and capability tests | 221 | 3 | `validation/direct/protocol-completed.txt` |
| Existing unified lifecycle, session, client and dashboard tests | 26 | 0 | `validation/direct/unified-completed.txt` |
| New direct-runner, task, configuration, memory and browser tests | 53 | 0 | `validation/direct/direct-final.txt` |
| **Total distinct controller tests** | **470** | **3** | Groups are disjoint. The later README rerun is not counted twice. |

The three skips are the existing backend-inapplicable capability cases. Tests run on Linux/Python 3.13.5; Python 3.11 syntax is separately parsed. Full legacy watcher-suite success is not claimed: it retains its optional `watchdog` dependency and separate historical workflow.

Earlier combined invocations exceeded the execution limit. Their partial progress is not counted as completed. The finished, smaller-group transcripts above are the evidence for the totals.

## What the new tests really execute

Both model identities pass through the real normal startup dispatcher, managed session, authenticated gateway, direct runner, shared telemetry and existing dashboard. Native preflight, tokenizer counting and generated code are explicit test doubles; no model weights are loaded. The five code snippets come from `tests/direct/reference/`, not from Bonsai or Qwen.

The end-to-end tests use an actual sandboxed Chromium process and the actual cumulative verifier for all five milestones. Independent browser tests accept the benign scene/movement/pellet/ghost/control fixtures and reject an intentionally broken movement implementation. Validation used Playwright 1.57.0 with system Chromium 144.0.7559.96, as a non-root Linux user. The shipped Mac install command downloads Playwright's matching Chromium; that Mac installation was not executed here.

The new tests also cover no-tool direct admission; preservation of context limits; refusal of a generated tool call; one bounded repair of a completed invalid output; stopping on truncation or wrong-model identity; retention of the prior accepted milestone after a later failure; early refusal when browser verification is unavailable; immutable artifact paths; common-config preview/apply/lock behavior; actual-RAM classification and observed RSS/availability/swap thresholds.

## Reproduce the new tests

The pure controller cases need the existing pytest installation. Browser tests additionally need an unprivileged sandbox-capable Chromium environment. The validation-specific tests identify `/usr/bin/chromium` on Linux and otherwise explicitly skip those browser cases; they do not weaken the production browser sandbox to make a test pass.

```bash
env/bin/python -m pytest tests/direct -q
```

For the actual installed Mac browser, use the production diagnostic:

```bash
bash bin/kowalski.bash direct doctor
```

Then use the direct run commands in `DIRECT-PACMAN.md`. Those are the model experiments, with explicit generated-JavaScript execution consent and real token accounting.

## What has not been established

No native MLX/Metal inference, llama.cpp model generation, physical 16 GiB capacity experiment, live Claude process or new Raschka model result ran while preparing this patch. No pre-populated model score is shipped. The test fixture demonstrates that a valid region sequence can become a working small game and pass the fixed verifier. It does not demonstrate that either selected model will produce that sequence.

The task is deliberately narrower than unrestricted repository development: the host provides an HTML/CSS envelope and a state/interface contract, and the model generates five regions. Successful automated browser checks remain separate from human gameplay review, instruction generalization and security evaluation.

Observed process RSS is not whole-system or GPU/unified memory. The direct sampler is a soft scheduling guard, not an allocation cap. A successful 64 GiB development-host run cannot be published as a 16 GiB success.

## Patch installation checks

Eight updater tests passed: configuration/workspace preservation, idempotence, local-edit refusal, live-lock refusal, symlinked configuration, corrupt payload, rollback after an injected write failure, and protection against a manifest that attempts to overwrite the common configuration. A full reconstructed 2.7 installation also accepted the patch and the explicit direct configuration change while preserving model approvals and the old workspace files.
