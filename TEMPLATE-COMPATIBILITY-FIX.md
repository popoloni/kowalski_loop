# Kowalski 2.7 — match Claude capabilities to the native chat template

*8 October 2026 · Targeted update for the delivered 2.6 installation. No model inference performed for this patch.*

## Diagnosis from your two attached logs

Bonsai completed all three startup requests, with counted/native input lengths of **19, 307 and 382 tokens**, and passed the tool gate. The later Claude task was not submitted to the model. The gateway log contains **one separate output-schema rejection followed by eight tokenizer failures**, all marked `submitted: false`.

The final traceback line—not the middle of the stack shown in the narrow dashboard—is:

```text
jinja2.exceptions.TemplateError: System message must be at the beginning.
```

The earlier 2.6 converter could preserve an Anthropic mid-conversation `system` role, but **acceptance by the API parser did not establish that the selected model could render it**. The published Bonsai Jinja template explicitly rejects a system message after the first position. Sending that history to the tokenizer could not work. Returning 503 then misrepresented this deterministic incompatibility as a temporary outage, prompting the repeated attempts. This is a controller integration error, not evidence of a corrupt checkpoint, insufficient RAM, or denied file-write permission.

The supplied telemetry does not retain the failing request content or exact role sequence. It establishes the template exception, not the contents of the later instruction. [Log-derived audit](validation/capability/uploaded-log-audit.json).

## Correction: negotiate the supported request instead of rewriting it

The managed gateway now declares the supported message-layout subset for its two native adapters: one optional initial system message, then ordinary user/assistant/tool history. A later system message is rejected **before tokenization and before inference** with a clear HTTP **400 `invalid_request_error`**, retaining the recognizable system-position error wording. The controller does not promote, merge, move, demote or delete those later instructions. It does not edit the checkpoint's Jinja template or assume that a template patch would preserve the model's trained behavior.

Claude's official gateway guide documents recovery from a mid-conversation system-message rejection: the client disables that capability for the conversation and reformulates its request. This is different from retrying the same failed inference. **The local diagnostic below requires an actual supported follow-up request before reporting success.** A capability rejection by itself is not counted as a pass. If your client does not recover, the test fails and retains the structural evidence; no model is invoked.

The logged output-schema rejection is a separate issue. The launcher now explicitly sets the documented **`CLAUDE_CODE_DISABLE_STRUCTURED_OUTPUTS=1`** in its child environment. Claude 2.1.288 or later supports that switch; your reported 2.1.293 meets that requirement. The switch stops the client requesting `output_config.format`. The gateway continues to reject a schema request that nevertheless arrives: it never silently drops a requested guarantee or claims unconstrained JSON is constrained output. Normal typed file tools and their argument schemas are retained.

For remaining Jinja errors, the tokenizer subprocess returns a concise, content-free classification. Recognized deterministic template errors become 400, not the retryable 503 seen in this incident. Genuine tokenizer environment failures still report an environment failure; worker timeouts and uncertain inference keep their separate safeguards.

### What stays unchanged

`llmstack_config.json` remains the only configuration source. This update leaves that file unchanged, including model selection, the 8192/2048 limits, the counting margin, compaction policy, ports, workspace and Bonsai approval. It does not install packages, download weights, alter the model's tokenizer/template files, change macOS settings, grant extra tools, bypass permissions, or change any workspace file. Safe mode and restricted file scope remain in place. The live startup tool gate remains mandatory.

No startup or benchmark success is pre-populated. The 2.7 change is a protocol-boundary fix, not a new model-capability result.

## 1. Stop the current attempt, then install the update

Interrupt Claude's retry loop and exit Claude. Stop Kowalski normally with **Ctrl+C in Terminal A** and wait for it to exit. Keep PLAN.md, index.html and existing logs.

Extract **Kowalski_Template_Compatibility_Fix_2_7.zip** into Downloads, producing `~/Downloads/Kowalski_Template_Compatibility_Fix_2_7/`. Then run:

```bash
"$HOME/LocalAI/kowalski-unified/env/bin/python" "$HOME/Downloads/Kowalski_Template_Compatibility_Fix_2_7/apply_update.py" "$HOME/LocalAI/kowalski-unified"
```

The updater validates the known 2.6 source files, acquires the usual lifecycle lock, and backs up every replaced file. It refuses unknown edits, corrupt payloads and symlinks instead of forcing an overwrite. Repeat application is harmless. A refusal needs inspection; do not edit the manifest to bypass it. No pip command is required.

The installer writes `TEMPLATE-COMPATIBILITY-UPDATE.sha256` as a receipt, not as another configuration. From the repository root, verify the payload:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
shasum -a 256 -c TEMPLATE-COMPATIBILITY-UPDATE.sha256
```

## 2. Test the installed Claude CLI against the actual Bonsai tokenizer

**Keep the model server stopped for this step.** Run:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
env/bin/python -m llmstack.tools.check_claude_tools --native-template --timeout 120
```

This diagnostic uses your installed Claude CLI, the common configuration, and your local Bonsai tokenizer assets. It temporarily points Claude at an authenticated loopback responder in an empty temporary workspace. That responder returns fixed text only. It never returns a `tool_use` instruction, starts a model, touches PLAN.md, or changes the real session's readiness.

**New in 2.7:** every accepted captured request is passed through the configured Bonsai tokenizer and compared with the installed MLX-LM 0.31.3 tokenization method. This exercises the actual local Jinja template, including the available tools and message shape—not just our Python schema converter. The native method is invoked without constructing a model or a generation worker. The captured text is processed locally in memory; reports retain structural metadata, token counts and hashes, not prompts, file contents or tool arguments.

The current `--native-template` path is for the Bonsai adapter. It deliberately refuses to pretend it can perform an equivalent offline check of llama.cpp; that backend exposes live tokenization endpoints instead.

Proceed only when the report has:

```json
{
  "after_safe": {
    "passed": true,
    "protocol_passed": true,
    "native_template_checked": true
  }
}
```

The configured tool inventory should include Read, Edit, Write and Glob unless you deliberately selected a smaller subset. Each accepted `protocol_checks` entry must contain `native_template_check.native_tokens_match: true`. A capability-rejection entry can appear before a later accepted request. It is preserved as rejected, not relabelled successful. A report containing only rejected requests fails.

**If the test fails, stop here.** Inspect `capture_errors`, `protocol_checks` and `capability_negotiations`. Do not start another game attempt, increase memory, move system instructions yourself, or remove safe mode. This is a headless diagnostic: later interactive requests can introduce additional shapes, so a passing capture is not a complete Claude session certification.

## 3. Start the managed model and reconnect Claude

In Terminal A:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
bash bin/launch_kowalski.bash
```

Wait for READY and a fresh tool-gate pass. The controller revision will be `2.7-capability-negotiation`.

Then, in Terminal B:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
bash bin/launch_claude.bash
```

Start a fresh conversation, not the retrying one. First request only: **Read PLAN.md and summarize the first milestone in under 80 words; do not modify files.** After that completes, request the first small implementation with the available file tools. Preserve any existing index.html and inspect it before changing it. The normal safe-mode warning remains expected; this update does not relax the file permissions.

A capability negotiation can show one explicit 400 followed by a supported request. It must not be represented as eight temporary 503 retries. If an interactive request still fails after the diagnostic passed, exit Claude and inspect the saved record:

```bash
env/bin/python -m llmstack.tools.show_protocol_failure
```

That command is read-only. The relevant evidence is `last_protocol_error.error`, `last_protocol_error.request_shape`, its endpoint, and `error_is_current`. It does not submit inference or execute a tool. Do not increase token budgets to address an unsupported message layout.

## Validation and remaining limits

**417 model-free controller/regression tests passed in six completed disjoint runs; three backend-inapplicable test parameterizations were skipped.** The runs retain all existing context, tool, native-identity, session and dashboard checks. New tests cover the observed template failure, pre-inference capability rejection on both API paths, preservation of instruction order, unchanged tool-result history, client-side structured-output opt-out, and an actual loopback HTTP rejection followed by a supported request.

The old 2.6 tests that asserted later system messages were accepted by native backends were corrected: they tested only a schema converter with a stub token counter, not the actual model template. The source-format converter still preserves valid Anthropic histories as an intermediate representation; the backend capability gate must reject histories it cannot faithfully serve. This difference is now tested instead of assumed.

A small Jinja fixture reproduces the published/observed single-prefix restriction, but it is explicitly **not the complete Bonsai template**. The on-Mac diagnostic above supplies that missing end-to-end tokenizer check against your actual installation. Historical-response replays remain historical, not new generation.

The earlier unfiltered combined test command exceeded the execution time limit; its partial output is included but excluded from the count. The original legacy watchdog-dependent suite remains outside this managed-controller test selection. The update installer has a separate test transcript and is additionally exercised against a reconstructed 2.6 checkout with customized configuration and workspace files.

**No live Claude executable, Bonsai/Metal inference or coding benchmark ran in this container.** Successful capability negotiation by your installed interactive CLI must still be observed. This patch neither claims a completed game nor replaces model/task evaluation with a test-count headline.

### Evidence and primary interface references

- [Uploaded-log audit](validation/capability/uploaded-log-audit.json): filenames/hashes and event counts; raw personal logs are not redistributed.
- [Executed controller tests](validation/capability/core-final.txt), [dashboard unit tests](validation/capability/audit-unit-final.txt), [dashboard process tests](validation/capability/audit-process-final.txt), [unified unit tests](validation/capability/unified-unit-final.txt), [lifecycle tests](validation/capability/unified-lifecycle-final.txt), and [client/dashboard tests](validation/capability/unified-clients-final.txt).
- [Bonsai published chat template](https://huggingface.co/inductiveML/Ternary-Bonsai-27B-mlx-lossless-1.75bpw/raw/main/chat_template.jinja): the later-system rejection.
- [Claude Code gateway compatibility guide](https://code.claude.com/docs/en/llm-gateway-protocol): capability-rejection recovery, error semantics, and the structured-output opt-out introduced in 2.1.288.
- [MLX-LM 0.31.3 server](https://raw.githubusercontent.com/ml-explore/mlx-lm/v0.31.3/mlx_lm/server.py): the installed tokenizer normalization and rendering contract used by the local parity check.

Specifications were rechecked on 8 October 2026. API capability does not imply model-template compatibility.
