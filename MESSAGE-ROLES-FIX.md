# Kowalski 2.6 — message-role compatibility and request diagnostics

*8 October 2026 · Target: the delivered 2.5-toolset controller. No model/runtime upgrade.*

## What this error does and does not establish

`400 Invalid Anthropic message role` is raised by Kowalski's incoming message converter. It is not a denial from a file tool, an exhausted GPU allocation, or the earlier token-budget error. The safe-mode banner is a separate statement that Claude customizations are disabled. Reading an explicitly named `PLAN.md` and creating `index.html` with the configured file tools do not require loading skills or `CLAUDE.md` automatically.

The previous converter accepted only `user` and `assistant` inside the `messages` array. Anthropic's current Messages documentation and SDK also support `system` messages within the conversation. That is a concrete compatibility gap in our code. **The pasted failure does not reveal the actual rejected role or request body.** This release corrects the documented text-system case and records the missing structural evidence; it does not claim to have replayed the user's unseen failed request.

The original generic exception was also raised for a non-object message entry. Unknown roles, missing roles and unsupported content remain possible explanations until a request is observed by the new diagnostic. No diagnosis here is inferred from an unrelated earlier native-server log.

## What changes

The bridge now supports **persistent text-only system messages in their documented position** inside `messages`, including after a user turn carrying completed tool results. Their role and chronological position are preserved in the native request. They are not moved to the beginning, changed into user text, or made out of text retrieved from files. Top-level `system` remains supported.

Message conversion is shared by the non-streaming generation endpoint, streaming prevalidation, and `/v1/messages/count_tokens`. The same converted input reaches counting and generation. Normal context checks still apply to the new instructions.

This is deliberately not a claim of full support for every Anthropic beta. The bridge still rejects server tools, mid-conversation tool additions/removals, per-message effort changes, turn-scoped `clear_at: next_user_message`, and unsupported media. `clear_at` omitted or `never` is accepted. A system message cannot appear first, interrupt a tool-use/result pair, or occupy an invalid position. An unsupported field is diagnosed, not silently ignored to get a request through.

Errors now identify the message index and role or block type. The managed session and dashboard retain a bounded structural summary: role sequence, message indices, content-container types, content-block types, and presence of per-message scope/output controls. **No message text, file contents, tool arguments or authorization headers are added to telemetry.** Unknown strings are represented by length/hash rather than copied into diagnostics.

A malformed incoming request is rejected before counting/inference and does not mark generation uncertain or revoke an otherwise valid tool gate. Tool-output failures, native worker errors, unknown model identities and other existing safeguards keep their own handling.

## Permissions and configuration are unchanged

The launcher still uses `--safe-mode --restricted` and the file-tool list from **`llmstack_config.json`**. This patch does not add Bash, grant automatic permission, remove the tool gate, increase context, or re-enable customizations. The launcher implementation remains the 2.5 toolset code; the managed controller/session revision becomes **`2.6-message-roles`**.

The existing 8192/2048 values, counting margin, compaction policy, selected model, checkpoint approval hash, workspace files, credentials, native environments and downloaded weights are preserved. No second configuration is created. The updater never runs pip, a model, or a memory-limit command.

## 1. Apply the focused update

Exit Claude. Stop the running Kowalski process normally in Terminal A with Ctrl+C and wait for shutdown. Keep `PLAN.md`, any existing `index.html` and logs.

Extract `Kowalski_Message_Roles_Fix_2_6.zip` into Downloads, then run:

```bash
"$HOME/LocalAI/kowalski-unified/env/bin/python" "$HOME/Downloads/Kowalski_Message_Roles_Fix_2_6/apply_update.py" "$HOME/LocalAI/kowalski-unified"
```

The update accepts the exact delivered 2.5 source files, or its own already-updated files. It checks hashes, takes the common lifecycle lock, and backs up replacements. It refuses local edits, symlinks, a running session, or corrupted payloads rather than forcing an overwrite. `llmstack_config.json` is explicitly excluded from replacement.

The receipt `MESSAGE-ROLES-UPDATE.sha256` identifies the new files. From the repository root:

```bash
shasum -a 256 -c MESSAGE-ROLES-UPDATE.sha256
```

No reinstall or model download is required.

## 2. Check the installed Claude request format before loading the model

Run the improved diagnostic:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
env/bin/python -m llmstack.tools.check_claude_tools
```

This launches **your installed Claude executable** in a temporary empty workspace against an authenticated loopback test responder. It returns fixed text only; it does not use the real model gateway, return a tool-use instruction, modify the real workspace, or set live readiness. It is not a complete network audit of the third-party CLI.

The previous version checked tool names but did not validate the message envelope. This version passes captured requests through the **same converter as the live gateway** before replying. The report must show both:

```json
{
  "passed": true,
  "after_safe": {
    "passed": true,
    "protocol_passed": true
  }
}
```

That excerpt contains only the fields to inspect, not a predetermined output. For your configured four tools, the advertised set should include `Read`, `Edit`, `Write` and `Glob`; Claude's separately documented `EndConversation` control is handled by the diagnostic. A deliberately smaller configured list is not expanded.

Inspect `after_safe.protocol_checks` for the captured role sequences and `capture_errors` for precise rejected-format details. The JSON is saved at a timestamped path printed by the command. If this check fails, **stop before another model attempt** and retain that report. Do not fix it by renaming every unfamiliar role or stripping content.

This is a **headless request-format/tool-advertisement check**, not proof that an interactive session, file permissions, model generation or game implementation succeeds. Interactive Claude may submit additional shapes later, which the live diagnostic below records.

## 3. Restart normally

In Terminal A:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
bash bin/launch_kowalski.bash
```

Wait for the live startup tool round trip to pass and the dashboard to report READY. In Terminal B:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
bash bin/launch_claude.bash
```

Start a fresh conversation. First request only:

```text
Read PLAN.md and summarize its first MVP milestone in at most 80 words.
Do not modify any file yet.
```

Only after that completes, ask for the small first implementation. Approve only the intended workspace file change. Do not report browser success until you actually open and inspect the result. This release fixes request translation; it does not supply or pre-test your game.

## 4. If a request is still rejected

Exit Claude and leave Kowalski running long enough to inspect the saved diagnostic:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
env/bin/python -m llmstack.tools.show_protocol_failure
```

This reads local session metadata only. It performs no HTTP call, tokenization, inference, tool execution, readiness change or config write. The useful fields are `last_protocol_error.error`, `last_protocol_error.endpoint`, `last_protocol_error.request_shape`, and `error_is_current`.

A successful later request clears the current format-error indicator while preserving the historical rejected request summary. Old incidents cannot reveal role values that were never recorded. If the format is outside this patch's supported subset, the new evidence identifies what needs implementation instead of another speculative permission change.

## Validation and limitations

**383 model-free controller tests passed in completed, disjoint runs**, including 48 new message-role tests and 36 existing CLI-tool diagnostic tests. Other groups cover the prior controller/protocol, token counting, tool failures, 18 historical response replays, session lifecycle, dashboard, and synthetic Claude/evaluation clients. Two earlier combined runs exceeded the execution time limit; their partial output is retained but not counted. All their test groups were subsequently completed separately.

The new tests exercise both Bonsai and Qwen adapter identities through real local HTTP/SSE and token-count endpoints with synthetic native responses; role order is preserved; malformed roles and unsupported system content cause no inference; metadata contains no prompt text; context limits still reject oversized input. The older tool-advertisement fixtures now include a valid `messages` array because that diagnostic validates the full request, not just tools.

The updater has eight separate tests for config preservation, idempotence, local-edit refusal, lifecycle-lock ownership, corrupt payloads, symlinks, path traversal and rollback. Package application is also checked against the reconstructed 2.5 tree with a customized config and existing workspace sentinel.

**No actual Claude CLI, Bonsai/Qwen model, MLX/Metal inference or physical-Mac test ran in this container.** The current request's role is not known from the screenshot. The on-Mac capture and live checks are required; successful synthetic tests are not substituted for them. Native model compliance with mid-conversation instructions is not established by preserving the protocol field.

## Sources and implementation evidence

Primary API documentation checked on 8 October 2026:

- [Anthropic: mid-conversation system messages](https://platform.claude.com/docs/en/build-with-claude/mid-conversation-system-messages): system role, placement, text semantics and separate beta features.
- [Anthropic Python SDK MessageParam](https://raw.githubusercontent.com/anthropics/anthropic-sdk-python/main/src/anthropic/types/message_param.py): declared `user`, `assistant`, `system` role enumeration.
- [Claude Code CLI reference](https://code.claude.com/docs/en/cli-reference): safe mode, restricted file scope and tool selection.

The prior delivered converter, modified source, regression tests and execution transcripts are the evidence for the custom-controller changes. The uploaded earlier native log does not contain the new failed request body and is not used to infer its role.
