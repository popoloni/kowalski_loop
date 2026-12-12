# Kowalski 2.3 — Claude context and compaction recovery

*7 October 2026. A controller correction and an explicit small-task configuration change; no new model performance claim.*

## What the supplied dashboard establishes

The startup tool gate passed. Three later generations reached 1,024 output tokens. A follow-up was rejected because `3570 + 1024 + 128 = 4722 > 4096`. That is a real configured token-budget overflow, not the earlier tokenizer bug. The previous input of 2,497 tokens could fit, but its output still ended at the configured ceiling. The saved display does not contain the answer text: useful-but-overlong output and repetitive output cannot be distinguished from these counters alone.

The dashboard reports 64 GiB installed, about 30.45 GiB available, zero swap and 6.04 GiB native-process RSS at this snapshot. This does not prove memory fitness for larger workloads, but it does not show an out-of-memory failure. The original 16 GB lab profile is a software policy; it does not automatically expand when run on a larger Mac.

Claude's prompt includes its system instructions, tools and conversation, not merely the visible request for a game. Compaction is another model request and cannot be relied on to rescue an already over-budget request in a 4K local harness.

## What this correction does

The native gateway now returns HTTP 400 with `invalid_request_error` for token-budget rejection; HTTP 413 is retained for the actual byte-size limit. In the buffered SSE route the error remains an SSE error after HTTP 200, not a new HTTP status retroactively sent. This removes our use of a byte-size error for token overflow. It is consistent with the misleading “attached media” message observed, but no live Claude UI validation was run here.

Pre-inference rejects occurring after tokenization now increment the dashboard's rejection counter. Failed and truncated replies remain failed or truncated; no answer is made successful by stripping content or increasing a margin.

A new optional `claude.compaction` key in **llmstack_config.json** accepts `auto` or `disabled`. Omission preserves the previous automatic policy. The proposed recovery explicitly selects `disabled`: the launcher derives `DISABLE_COMPACT=1` from the common configuration, disabling both automatic and manual compaction for this bounded workflow. Existing shell compaction overrides are not used as a second policy source. This is not a substitute for context capacity; use new conversations or `/clear` between short milestones. No prompt is silently truncated or summarized by the gateway.

The configuration helper changes only:

- `session.context_tokens`: 8,192
- `session.output_tokens`: 2,048
- `claude.compaction`: `disabled`

It preserves the 128-token margin, model selection, checkpoint approval, existing timeouts, tool restrictions, runtime paths and ports. The helper defaults to a read-only plan; `--apply` acquires the same lifecycle lock as startup, validates the whole file, saves a timestamped byte-for-byte backup, and atomically replaces the common configuration. It refuses while Kowalski is running.

8K/2K is a proposed controlled next test, not a measured capacity certificate or a promise to build an entire game in one response. The actual allowed rendered input at a full 2K output reserve is `8192 - 2048 - 128 = 6016` tokens. A 6,017-token input remains rejected.

## Apply to your current 2.2 checkout

1. Interrupt the current Claude request, then exit Claude. Stop Kowalski in Terminal A with Ctrl+C and wait for the manager and native process to exit. Do not keep submitting `/compact` into the same failing session. Keep existing workspace files and logs.
2. Extract `Kowalski_Context_Recovery_2_3.zip` into Downloads. Apply the code patch:

```bash
"$HOME/LocalAI/kowalski-unified/env/bin/python" "$HOME/Downloads/Kowalski_Context_Recovery_2_3/apply_update.py" "$HOME/LocalAI/kowalski-unified"
```

The patch preserves **llmstack_config.json** unchanged. It validates old/new code hashes, backs up replaced files and refuses unknown local edits. It runs no installer, native inference, model download or memory adjustment.

3. Inspect the proposed configuration change:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
env/bin/python -m llmstack.tools.set_context_budget --context 8192 --output 2048 --compaction disabled
```

4. Apply it explicitly while stopped:

```bash
env/bin/python -m llmstack.tools.set_context_budget --context 8192 --output 2048 --compaction disabled --apply
```

Read the report's `backup` path. It contains the original file including your Bonsai approval. The helper does not recreate that approval or touch any model environment. Only one persistent configuration is read at runtime.

5. Restart Kowalski in Terminal A:

```bash
bash bin/launch_kowalski.bash
```

The dashboard must show `8192 / 2048` and the real startup tool gate must pass. The new session revision is `2.3-context-budget`. A failed gate remains a reason to stop.

6. Start a **fresh** Claude conversation in Terminal B:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
bash bin/launch_claude.bash
```

Do not resume the old truncated conversation. With the recovery policy, `/compact` is disabled. `/clear` or a fresh conversation discards chat history, not workspace files; retain progress in a short file or prompt. Keep permission prompts and restricted mode in place.

## A bounded first task, before the complete game

For the first check, use an ordinary prompt, not `/plan` or Auto mode:

```text
Plan a Pac-Man-style browser game in one index.html using inline CSS and JavaScript.
Return only five numbered MVP milestones, under 180 words in total.
Every milestone must leave a playable version. For each, state what I should test manually.
Do not inspect files, call tools, write files, or generate code yet.
Stop after the plan.
```

Require a complete final answer with `stop`, not a response ending at the output ceiling. A short plan that still loops is a model/template quality issue to inspect, not a reason to keep raising limits.

For the next step, make one file edit rather than request the full game:

```text
Implement only MVP step 1 in index.html: a small fixed maze, a player moved by the arrow keys,
and wall collisions. Inline all CSS and JavaScript. No external assets, libraries, sound,
ghosts, or later features. Keep this first version under 80 lines and do not overwrite an
existing file without inspecting it. Stop after this working slice and a brief manual test note.
```

Open the file in a browser yourself; this harness does not run browser verification. Add pellets/score, then one ghost, then win/lose/restart as separate checked edits. Before context accumulates, start a fresh conversation and identify the next milestone and the exact file/ranges needed. A single deliverable file does not require generating the entire file in every reply. Existing 2,048-output-token and 8,192-context ceilings still apply.

## Rollback and future capacity

No memory or dependency rollback is needed. To return to the earlier limits and automatic compaction policy, stop both clients and server, then run:

```bash
env/bin/python -m llmstack.tools.set_context_budget --context 4096 --output 1024 --compaction auto --apply
```

This explicitly returns to the old policy; it does not claim that compaction will become viable at 4K. For exact file restoration, use the backup path reported by the helper while stopped. The controller still accepts only the reviewed 4K/8K context choices and up to 2K output. A 16K/32K configuration requires a separate controller/runtime and workload evaluation, not changing an unvalidated integer in this release.

## Validation and limitations

The new tests reproduce the supplied 2,497/1,024 truncation shape and 3,570-token overflow, test the exact 8K boundary, preserve model approvals and configuration backups, refuse live edits, derive compaction behavior from the common config, and exercise real local HTTP and SSE error delivery with synthetic responses. Native model inference, a real Claude CLI run, rendering a model-generated game and Mac memory use were not executed.

See `validation/context-budget/` for executed tests. A combined broader regression invocation and a separate full audit attempt hit the execution time limit; their partial output is retained and not counted as completed. The successfully completed groups are reported in the accompanying validation note. The full historical suite is not claimed to pass.

## Official reference points

- [Claude Code context accounting](https://code.claude.com/docs/en/how-claude-code-works#the-context-window): tools, instructions, file contents and conversation all consume context.
- [Claude Code environment variables](https://code.claude.com/docs/en/env-vars): context/output controls and `DISABLE_COMPACT`, including its effect on manual compaction.
- [Custom-model window behavior](https://code.claude.com/docs/en/model-config#correct-the-window-for-a-gateway-or-custom-model-id): model-name resolution can affect client assumptions; the server's actual tokenizer guard remains authoritative.
- [Claude API errors](https://platform.claude.com/docs/en/api/errors): 413 is a request byte-size limit, not a substitute for a token-budget error.

The observed numbers above are from the user's current pasted dashboard, not new benchmarks or a measured memory forecast.
