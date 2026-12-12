# Kowalski 2.4 — reject unknown tools without declaring the model dead

*7 October 2026. Targeted correction for the unified 2.3 controller. No model inference was performed to build this patch.*

## What the reported failure establishes

The user reports that Claude Code created `PLAN.md`, read a file, and then could not implement the first milestone. The dashboard identifies **“Backend selected an unadvertised tool”**, matching counted and native input lengths of **1,284 tokens**, an **8,192 / 2,048** context/output configuration, and later 503 rejections. This is a tool-response validation incident, not the previous context rejection: `1284 + 2048 + 128 = 3460`, below 8192.

The supplied native log contains **92 POST /v1/chat/completions access entries**, all with HTTP 200, plus prompt-processing and cache progress. It contains no response bodies, selected tool names, advertised tool definitions, Python traceback or ERROR entry. HTTP 200 access lines are not 92 completed coding tasks. The last progress lines run through 22:55:01 local server time; they do not identify the rejected tool. The log's prompt-progress counts must not be assumed to equal full request counts when prefixes are reused.

The old protocol converter used one message for two checks: the returned call must have `type="function"` and its name must be in the tools advertised in that request. The original attachment cannot tell us which check failed, which name was returned, or whether the cause was model behavior, a name mismatch, or an adapter discrepancy. In particular, this patch does not assert that the tool was Bash, Write, or a planning-control tool.

A second, confirmed controller problem amplified the incident. The old converter returned 502 for an unadvertised name. The gateway interpreted any post-submission 5xx as uncertain generation, invalidated the session and answered subsequent requests with 503. Claude retries and `/clear` could not change that server-side state. The gateway did correctly prevent the rejected call from being forwarded for execution.

## What changes — and what does not

**Completed, otherwise structurally valid responses that select an unadvertised tool name are rejected with HTTP 422.** For Anthropic streaming, the adapter emits an `invalid_request_error` event, not a successful `tool_use` block. The entire response is withheld: a valid call alongside an invalid call is not partly forwarded. The gateway never repairs case, invents an alias, extends the allowed tool list, or fabricates a tool result.

The agent gate is explicitly closed and the session becomes **NOT_READY**, with `tool_contract_blocked=true` and `generation_state_uncertain=false`. Ordinary inference is refused while this hold is active. The gateway does not retry. Repeated client requests hit the hold without generating again. The non-streaming 422 includes `x-should-retry: false` as a client hint; the inference hold remains authoritative even when a client ignores it.

Recovery requires exiting Claude, reviewing the recorded names and deliberately running the existing `probe` command. Only a complete, successful readiness / structured call / synthetic result round trip clears the hold. A failed probe does not clear it. This probe executes no actual file tool, and its success does not prove the coding task will succeed.

**Transport failures, native-worker death, wrong-model responses, token-count discrepancies, malformed tool structures/types, truncated tool calls and unexpected reasoning retain the existing fail-closed behavior.** They are not converted into recoverable model choices. The special 422 path requires a completed finish reason, valid native usage and completed context/model checks.

Names-only evidence is now retained before response validation: advertised names, selected names, selected types, number of calls, and any unadvertised names. The last such rejection is retained in `last_tool_error`. It survives later denied requests and a successful recovery probe as historical evidence. The dashboard displays those names while the hold is active. No prompts, file contents, argument values or tool schemas are added to telemetry. Malformed names/control characters are represented by bounded descriptors and hashes; unusually large name lists are explicitly limited. Treat logs as local data and review them before sharing.

The patch changes no common configuration values. It preserves **`llmstack_config.json`**, model selection, hash-bound checkpoint approval, the 8192/2048 settings you chose, token margin, compaction policy, native environments, model weights, the restricted Claude harness, and existing workspace files. No second configuration, shell permission, tool alias, automatic model switch, pip installation or memory override is introduced.

## Apply once to the existing 2.3 installation

Interrupt any repeating Claude request and exit that Claude client. Stop the old Kowalski process in Terminal A with **Ctrl+C** and wait for its native process to exit. Preserve `PLAN.md`, any existing `index.html`, and the incident logs.

Extract `Kowalski_Tool_Contract_Fix_2_4.zip` into Downloads. It contains a directory of the same name. Run:

```bash
"$HOME/LocalAI/kowalski-unified/env/bin/python" "$HOME/Downloads/Kowalski_Tool_Contract_Fix_2_4/apply_update.py" "$HOME/LocalAI/kowalski-unified"
```

The updater checks the specific original 2.3 files, validates payload hashes, backs up replacements and refuses unrecognized local edits or an active lifecycle lock. It does not replace your configuration, touch your model directory, change an environment or delete a workspace. Applying it twice is harmless. Do not force an overwrite when it refuses a local edit.

The old failed session must be restarted once after installation; the patch does not edit old session evidence to manufacture readiness.

## Start a fresh managed session, then retry one small step

In Terminal A:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
bash bin/launch_kowalski.bash
```

Wait for the live startup gate to pass. The new session revision is `2.4-tool-contract`; keep the **8192 / 2048** limits unchanged for this diagnosis. In Terminal B:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
bash bin/launch_claude.bash
```

Start a fresh conversation. First isolate reading and interpretation:

```text
Read PLAN.md using the advertised Read tool. Summarize only the first
MVP milestone in at most 80 words. Do not create or modify any file yet.
Do not use planning-mode, shell, task or delegation tools.
```

After a correct, complete summary, request just that slice:

```text
Implement only that first MVP milestone in index.html. Use only the
file tools advertised in this session, with their exact names and schemas.
Use Write to create a new file, or Read and Edit when index.html already exists.
Do not modify PLAN.md. Do not add future milestones, external libraries,
images, sound or tests. Keep the first version small and stop after saving it.
Report that browser behavior has not been tested by you.
```

These prompts are proposed task scoping, not a guarantee against another incorrect tool selection. Review the generated file and open it yourself before asking for the next milestone. Do not repeatedly enlarge output/context limits for an unknown-tool error.

## If the new run rejects another tool

Stop the automatic retries and exit Claude, but leave Kowalski and its native process in Terminal A. Read the names-only record from Terminal B:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
env/bin/python -m llmstack.tools.show_tool_failure
```

This reads the local session record selected by `llmstack_config.json`. It performs no network request, inference, tool execution or readiness change. The report includes `selected_tool_names`, `advertised_tool_names`, `selected_tool_types`, and the original failure. An older 2.3 record cannot recover names that were never logged. A saved record is not a live-health verification.

Do not add the selected name to the allowed tools just to pass this check. Decide whether the problem is a misspelling/case difference, an unavailable capability or a mapping error. No automatic aliasing is implemented.

After reviewing the evidence and making a deliberate decision to retry:

```bash
bash bin/kowalski.bash probe
```

Only if the real probe passes, start Claude again:

```bash
bash bin/launch_claude.bash
```

The probe is refused while another managed Claude/evaluation activity remains active. Exit the client rather than deleting locks or resetting session flags. If the failure is instead a timeout, worker failure or malformed protocol, follow that error's restart requirement; the recoverable hold does not override it.

## Validation and limits

**299 model-free controller tests passed** in three disjoint runs: 200 core/token-count/context/selected legacy and tool-contract checks (including 47 new checks), 73 backend audit/replay checks, and 26 unified lifecycle checks. The prior audit test that forbade tool-name logging was explicitly updated for the new names-only diagnostic policy, while still forbidding argument/content logging. The source correction has been tested with synthetic tool responses for both adapters, including Read → synthetic result → Write, complete rejection of mixed valid/invalid calls, and explicit probe recovery. Eight updater tests also passed. A synthetic Read/Write-style name mismatch is not a reproduction of the user's missing payload. No real model, Claude Code client, PLAN.md contents or browser game was executed here. The patch fixes confirmed error classification and missing diagnostics; it does **not** prove that Bonsai will produce a valid Write/Edit call on the next attempt.

Reproduce the new synthetic tests from the updated repository:

```bash
env/bin/python -m pytest tests/tool_contract -q
```

The separate `validation/` directory in the update ZIP contains actual executed transcripts and a source-difference patch. The original attached log is not republished. The controller's previous logs remain historical evidence, not configuration.

## References

The controlling evidence is the user's pasted dashboard and the supplied `bonsai-ternary-13e92d12bdb042a08871bdec5e83c968-backend.log`, together with the delivered 2.3 source. External protocol references consulted on 7 October 2026:

- [Anthropic tool definitions and tool choice](https://platform.claude.com/docs/en/agents-and-tools/tool-use/define-tools): tools have explicit names and schemas; this bridge checks the supplied names without adding capabilities.
- [Anthropic API errors](https://platform.claude.com/docs/en/api/errors): 4xx errors use `invalid_request_error` for content issues; a completed rejected tool response is distinct from transport/server unavailability. The 422 hold is Kowalski's policy, not a claim that Anthropic implements this same recovery state machine.
- [MLX-LM 0.31.3 server source](https://raw.githubusercontent.com/ml-explore/mlx-lm/v0.31.3/mlx_lm/server.py): the native tool-call/usage response is received and post-validated; an HTTP access-log status alone does not reveal its contents.
