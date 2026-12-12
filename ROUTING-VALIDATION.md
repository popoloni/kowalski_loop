# Headroom local-route correction: executed validation

*8 October 2026 · 2.10-headroom-local-route · Linux controller tests, not model benchmarks.*

## Final completed run

**473 controller/regression tests passed, with 3 backend-inapplicable skips.** This includes **26 new routing tests**; the earlier standalone 26-test invocation is not added again. The completed command and output are recorded in `validation/headroom-route/controller-final.txt`.

```text
python -m pytest tests/workflows tests/unified tests/audit tests/m4 
  tests/token_count tests/tool_contract tests/message_roles tests/claude_tools 
  tests/capability tests/headroom_route tests/test_phase3_init_wizard.py 
  tests/test_phase4_active_model_detection.py tests/test_readme_commands.py -q
```

The original workflow regression group passed, including model interchangeability, normal startup, shared dashboard/session, original Supervisor execution, direct/agent switching and fixed target-memory policy. Only the scopes named in the command were executed; this is not an unfiltered full historical-project test claim.

## New routing checks

The tests exercise separate proxy and upstream credentials; explicit direct/no-LiteLLM backend selection; actual local HTTP subprocesses and the real private guard; both selected model paths; refusal to accept health-only or forged replies; one-use admission that prevents a second native generation; preservation of output caps and tool inventories; and the equivalent Headroom output-field rename.

An additional synthetic ASGI/Uvicorn/HTTPX server runs under the real network guard and forwards through the private HTTP callback. It is explicitly **not** the installed Headroom compression engine. Tests also block external DNS, remote IP connections, a different local port, HTTPX redirects and asynchronous requests outside the route, and spawned subprocesses. Those attempts are rejected before their disallowed connection is made.

The 2.9 synthetic proxy did not model provider selection. The corrected fixture rejects an `openai` backend choice and requires distinct proxy/upstream auth, so the old routing assumption can no longer pass merely because a target environment variable exists.

Routing errors have their own session counter. A failed route handshake does not fabricate native usage, response counts, a model/tool pass, or a generation benchmark. Test data contains fixed text and synthetic tool responses, not real user prompts or cloud credentials.

## Update checks

**Eight updater tests passed.** They cover customized configuration and checkpoint-approval preservation, workspace/key/environment/log preservation, idempotent application, local-edit refusal, active-session lock refusal, payload corruption, symlinked source/config refusal, and rollback after a simulated write error. The source patch does not call pip, reinstall Headroom/MLX, download weights, or change memory settings.

All changed Python files parse with Python 3.11 syntax. All five Bash command blocks in the recovery guide pass `bash -n`. The 2.9 common configuration is byte-identical in the build tree. The fixed-resource implementation, retry policy and Claude restrictions are unchanged. Payload hashes and the extracted final ZIP are verified independently.

## What has not been run

No installed Headroom compression engine, actual Claude CLI, native MLX/Metal or llama.cpp inference, physical-Mac memory observation, or Pac-Man/Raschka model run was executed here. The no-model `check_headroom_route` command must therefore run against the user's real Headroom installation before any further model request. A successful local-route check proves that tested request path and authentication, not compressor accuracy or a model's tool capability. Actual startup readiness follows separately.

The Python/HTTPX outbound guard is not an OS network sandbox, and no OS firewall or 16 GB hard-memory isolation is claimed. The user's 64 GB M2 Pro remains a larger host subject to an unchanged 16 GiB capacity policy; neither compute nor paging behavior is emulated.

## Evidence files

- `controller-final.txt`: the single final 473-pass run.
- `tests-final.txt`: the separate 26-test routing run (already contained in the 473).
- `updater-tests.txt`: eight installation/rollback checks.
- `static-checks.json`: syntax and configuration comparison.

These are controller-validation artifacts. They contain no pre-populated model success result.
