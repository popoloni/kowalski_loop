# Kowalski 2.11 memory-accounting validation

The correction was tested without loading a model.

Completed checks:

- **26 Headroom-route tests** passed, confirming the 2.10 local routing fix remains intact.
- **7 resource-budget tests** passed, including:
  - the original whole-process-tree charge;
  - a transient `psutil.AccessDenied` recovered through the local process-table fallback;
  - bounded incomplete-observation grace;
  - immediate failure for a real numeric target breach;
  - preservation of root-identity failures rather than hiding them with the fallback.
- **4 dashboard/session regression tests** passed for context rejection, verification, stale readiness, and native-process exit.
- `python -m compileall -q llmstack` completed successfully.
- **5 updater checks** passed: first apply, idempotent re-apply, configuration preservation, refusal of an unrecognized local source edit, and refusal while the lifecycle lock is held.

The exact uploaded failure was also reviewed: startup and the tool gate completed, the Headroom route was verified, and the controller then stopped on `memory observation incomplete; no capacity acceptance` while the numeric charged workload remained below the configured 12-GiB workload envelope. No model benchmark or new Mac inference was performed as part of this validation.

The correction does **not** weaken the 16-GiB target. Numeric breaches remain immediate stops; persistent incomplete accounting still stops after the bounded grace period.
