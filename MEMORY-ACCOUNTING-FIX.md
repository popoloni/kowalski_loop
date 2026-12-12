# Kowalski 2.11 — fix false 16-GiB capacity stops during client launch

*8 October 2026. Controller/resource-accounting correction; no model/runtime/configuration change.*

## What the supplied logs establish

The model and local Headroom route had already passed startup. The session recorded the local route as verified, then completed the three native readiness/tool-gate calls successfully. The failure happened only after the `claude` activity was registered.

At the stopping sample Kowalski observed approximately:

- **6.84 GiB** charged workload;
- **7.08 GiB** peak charged workload;
- **5.16 GiB** remaining inside the `16 GiB - 4 GiB OS reserve` target;
- **5.91 GiB** native-process RSS;
- **6.21 GiB** MLX active+cache observation;
- **0 additional swap growth**.

The sole recorded violation was `memory observation incomplete; no capacity acceptance`. That is not a numeric 16-GiB breach. The old controller turned any transient `psutil` process-enumeration error into an immediate session failure. The old record did not retain the underlying error class, so this patch does **not** claim which child process caused it.

## What changed

The 16-GiB policy itself is unchanged. Numeric breaches still stop immediately.

Process accounting now:

1. validates the recorded manager/activity identities;
2. samples the owned process trees with `psutil`;
3. if a tree/RSS read is incomplete, retries the same roots using one local `ps -axo pid,ppid,rss` snapshot;
4. keeps the larger MLX live+cache observation when it overlaps native RSS;
5. treats a still-incomplete observation as **PENDING**, not accepted;
6. allows at most about **one second** of consecutive incomplete samples (four samples at the configured 250 ms interval);
7. stops if incompleteness persists beyond that grace;
8. still stops immediately on an actual 12-GiB charged-workload breach, native-RSS breach, MLX-allocation breach, excess swap growth, or host-safety-floor breach.

The fallback cannot erase a failed root-identity check. It is only an alternate way to read RSS for an already validated managed process tree.

The dashboard now shows `Accounting: COMPLETE`, `PENDING`, or `INCOMPLETE · STOP`, the sampling method, and bounded observation diagnostics. `dashboard --verify` requires a complete accepted memory observation, not merely the absence of a violation string.

## Apply the patch

Exit Claude and stop Kowalski normally. Then:

```bash
"$HOME/LocalAI/kowalski-unified/env/bin/python" \
  "$HOME/Downloads/Kowalski_Memory_Accounting_Fix_2_11/apply_update.py" \
  "$HOME/LocalAI/kowalski-unified"
```

The updater preserves `llmstack_config.json`, model approvals, the 16-GiB resource policy, model/runtime environments, Headroom configuration, workspace, plans, keys and results.

Do **not** rerun `workflow configure` and do not raise the target RAM.

## Restart and verify

Start normally:

```bash
cd "$HOME/LocalAI/kowalski-unified"
bash bin/launch_kowalski.bash
```

Wait for the route/readiness gates. The session revision is:

```text
2.11-memory-accounting
```

Before launching a client, run:

```bash
bash bin/kowalski.bash dashboard --verify --json
```

A successful snapshot should report a complete accepted memory observation. When a transient fallback is needed, the dashboard may briefly show `PENDING` or `ps-process-table-fallback`; it must not stop merely because one child RSS read raced with process startup.

Then run Claude or the original plan loop normally. The same capacity monitor covers both paths.

## What this fix does not prove

This remains a **capacity-policy simulation on the 64-GB M2 Pro**, not a physical 16-GB M4. Process RSS and MLX allocator counters do not reproduce M4 bandwidth, paging, thermal behavior, or a kernel-enforced 16-GB ceiling. The controller still stops when its conservative charged workload exceeds the fixed target.
