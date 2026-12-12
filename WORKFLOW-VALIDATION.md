# Workflow restoration 2.9 — executed validation

8 October 2026. Tests run on Linux/Python 3.13.5, not macOS. No model weights, real Claude Code, or real Headroom installation were executed.

## Completed, non-overlapping controller groups

| Group | Passed | Skipped | Transcript |
|---|---:|---:|---|
| Existing protocol/token/tool/capability and selected historical regressions | 318 | 3 | `validation/workflows/regression-core.txt` |
| Existing dashboard/audit and unified lifecycle | 99 | 0 | `validation/workflows/regression-lifecycle.txt` |
| Previous direct-benchmark regressions | 45 | 8 | `validation/workflows/regression-direct.txt` |
| New original-workflow integration | 30 | 0 | `validation/workflows/workflows-release.txt` |
| Original loop-strategy and pluggable-gate regressions | 27 | 0 | `validation/workflows/original-strategy-gates.txt` |
| **Total** | **519** | **11** | |

The final new-workflow transcript contains exactly 30 tests. A previous run repeated the README-command check; that duplicate is not counted. Backend-inapplicable cases account for three skips; eight previous browser cases skip in the root/default-browser environment. The separate sandboxed Chromium run below is real browser execution, not an invented substitute for those skipped tests.

## What the new integration tests exercise

Real components: the original `Supervisor.run`, original executor-selection rule, Git repository/checkpoint/rollback/commit, original verification subprocess, normal managed startup, public gateway, authenticated post-proxy guard, session lifecycle, resource watcher and existing dashboard reader.

Explicit test doubles: native model responses and native token counting; the Claude executable is a fixture editor; Headroom is a local passthrough fixture rather than the real compressor. These tests establish control-path behavior, not model capability or actual compression.

Both Bonsai and Qwen identities are exercised through direct failure → rollback → agent success and agent completed-tool failure → direct success. Two further tests start the plan automatically through normal startup. A third ordinary MLX/4-bit alias exercises the same loop without a two-model-name branch. Existing DFlash/MLX/TurboQuant adapter types remain registerable and the 16 GiB rule refuses declared 48 GiB requirements.

A synthetic 64 GiB host with 13 GiB charged workload and the fixed 4 GiB OS reserve fails the 16 GiB policy even with abundant free host memory. Another test invokes the real resource watcher and confirms an observed breach stops the owned native process. A verifier-process test confirms the health callback stops that owned subprocess. These are sampled-policy tests, not proof of kernel enforcement.

Headroom counters are validated as optional per-session numeric data. Foreign model/log paths, negative/Boolean values and missing measurements cannot become invented compression savings. Real Headroom counter fields are sourced from its implementation, but actual compression performance remains unmeasured. The live dashboard verifier also checks the configured Headroom PID/create time, ports, health response, and the target-policy record.

## Browser verifier

`validation/workflows/browser-verifier-results.json` contains five passing cumulative stages on a hand-written reference fixture and one deliberately wrong-score rejection. The fixture is explicitly marked synthetic, not model-generated. This ran as the non-root user with `/usr/bin/chromium`, `chromium_sandbox=True`, an offline fresh context, intercepted network access and an `about:blank?test=1` document. No `--no-sandbox` fallback was used.

Manual gameplay review remains pending. The browser checks are not claims that Bonsai or Qwen produced an accepted Pac-Man application.

## Updater checks

Nine tests passed: unchanged configuration/environment, backup/idempotence, refusal of local edits, corrupted payload, active lifecycle lock, symlink targets and protected configuration, rollback on write failure, plus the actual complete overlay against both reconstructed 2.7 and 2.8 sources with customized configuration and an existing plan. Later-added documentation files are revalidated by the final manifest/extraction checks.

## Historical full collection

An unfiltered collection finds 530 tests plus one module-level collection error: `tests/test_phase2_modes.py` imports `watchdog`, which is not installed in this environment. The original optional watcher dependency is not simulated or hidden. Full watch-mode execution is not claimed. The plan/continuous/supervised constructors and original strategy/gate tests ran separately.

## Live acceptance still required

On the M2 Pro host, review the real Headroom executable, configure the fixed target policy, then start each native backend. Observe the real startup gates and resource reports before a new plan. Real MLX allocation guidance, macOS RSS/Metal accounting, actual Headroom compression, live Claude tools, long-running plans and full Raschka model scores remain unmeasured here.

Timing on this host is M2 Pro timing under a 16 GiB target policy. It is never reported as measured M4 performance or a hard-isolated physical 16 GiB system.
