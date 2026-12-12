# Kowalski 2.2 — fix Bonsai input-token accounting

*7 October 2026. Controller correction, not a model/runtime upgrade.*

## What your diagnostic establishes

The short readiness call completed. The following tool request returned `finish_reason: tool_calls`, a matching native model ID, and no reported reasoning. Kowalski then rejected it with `Backend prompt count exceeds tokenizer estimate plus margin`. This is a token-accounting failure in the controller, not evidence of insufficient RAM or an invalid checkpoint. The saved diagnostic does not itself establish that every tool name, argument and tool-result check passed.

The supplied 2.1 counter used `len(tokenizer.apply_chat_template(...))` without selecting an explicit return type. In Transformers 5, `apply_chat_template` defaults to a `BatchEncoding` mapping. `len()` on that mapping counts fields such as `input_ids` and `attention_mask`, not the tokens in `input_ids`. MLX-LM 0.31.3's `TokenizerWrapper` explicitly sets `return_dict=False`. This made the two counting paths inconsistent.

The exact old estimate was not retained in your failed-request record. A synthetic reproduction of the API shape gives `2` fields versus `307` input tokens: the 19-token readiness request falls inside a 128-token allowance, while the 307-token request does not. The included read-only diagnostic will show the actual counts and return types from your installed tokenizer and compare its complete token-ID sequence with the installed MLX-LM tokenization method.

Primary source: [Transformers 5 `apply_chat_template`](https://github.com/huggingface/transformers/blob/v5.0.0/src/transformers/tokenization_utils_base.py), [MLX-LM 0.31.3 `TokenizerWrapper`](https://github.com/ml-explore/mlx-lm/blob/v0.31.3/mlx_lm/tokenizer_utils.py), and [MLX-LM server tokenization](https://github.com/ml-explore/mlx-lm/blob/v0.31.3/mlx_lm/server.py). These explain the interface difference; no external source is substituted for the user's failure record.

## What changed

The counter requests `return_dict=False`, validates the returned integer token sequence, and extracts `input_ids` if a mapping is nevertheless returned. It refuses malformed or multi-request outputs rather than interpreting their length as tokens. It retains tool definitions, normalizes tool history on a copy, and receives the same allowed template options as native generation. An MLX-specific Python template override is rejected instead of silently counted using a different Jinja path.

Failed requests now retain the estimated count, backend count, difference and unchanged margin. The error message includes those values, and the dashboard places the error and count comparison at the beginning of its diagnostics panel. A narrow terminal no longer needs to display a long model path before showing why Claude was blocked.

**Unchanged:** `llmstack_config.json`, model selection, checkpoint approval, all model weights, native environments and launch commands, context/output budgets, `token_margin`, tool validation, uncertainty/restart policy, and Claude permissions. The llama.cpp counter is unchanged. This patch does not grant readiness or convert a failed tool test into a pass.

## Apply to the existing audit build 2.1

1. Stop Kowalski normally in Terminal A with **Ctrl+C**. Wait for the process to exit. Do not repeatedly submit a Claude launch against the failed session.
2. Extract `Kowalski_Token_Count_Fix_2_2.zip` into Downloads. It contains `Kowalski_Token_Count_Fix_2_2/apply_update.py`.
3. Run:

```bash
"$HOME/LocalAI/kowalski-unified/env/bin/python" "$HOME/Downloads/Kowalski_Token_Count_Fix_2_2/apply_update.py" "$HOME/LocalAI/kowalski-unified"
```

The updater requires the previously delivered 2.1 source hashes, backs up replaced files, preserves the common configuration and refuses unrecognized local edits. A running session holding the lifecycle lock prevents the update. The downloaded checkpoint and runtime environment remain outside the patch. Nothing invokes pip, sudo, or a model download. Repeat application is safe when all payload files already match.

Do not overwrite your customized `llmstack_config.json` with the default from a full source ZIP. The patch never includes it.

## Check the actual local tokenizer before generating

From Terminal B or the now-idle Terminal A:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
env/bin/python -m llmstack.tools.check_bonsai_tokens
```

This reads the Bonsai path and runtime from `llmstack_config.json`. Inside that existing native environment it loads **only tokenizer assets**, and invokes the installed MLX-LM tokenization method for three synthetic inputs: readiness, a tool request and a tool-result history. It creates no generation thread, loads no model weights, calls no external tool and submits no HTTP inference. It does import the installed runtime's tokenizer/server modules; it does not load the checkpoint's custom model Python or enable remote-code trust for tokenization.

A successful diagnostic prints `"passed": true`, and for each case `"native_tokens_match": true`. It also shows `legacy_len_result`, `default_result_type`, `input_tokens` and `native_input_tokens`. Those are real local values, not hard-coded counts. A dictionary-shaped default may show two fields; the fixed and native counts must match. The diagnostic compares complete token-ID sequences, not just lengths.

**Stop if it fails.** Preserve its message. Do not increase `token_margin`, change trust flags or reinstall MLX to hide a remaining mismatch. This diagnostic is intentionally limited to the pinned MLX-LM 0.31.3 path. It does not prove model tool capability or set the startup gate.

## Restart normally and rerun the real gate

In Terminal A:

```bash
bash bin/launch_kowalski.bash
```

Wait for the fresh session's **READY** state and **Tool gate PASS**. Startup must still complete a real answer, structured tool call and synthetic tool-result round trip. The previous failed session is not repaired in place or marked successful.

In Terminal B:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
bash bin/kowalski.bash dashboard --verify --json
```

After verification succeeds:

```bash
bash bin/launch_claude.bash
```

The fresh session record identifies `controller_revision: 2.2-token-count`. Errors, if any, now include both count values. A later rejection for tool content, context size or another cause remains a separate failure to investigate, not a reason to bypass the gate.

## Validation actually performed

**235 model-free tests passed:** 97 core/selected regression tests, 26 unified lifecycle tests, 73 previous backend/dashboard audit tests and 39 new token-counter/diagnostic regressions. The new tests reproduce the Transformers 5 dictionary return shape, check tools/history/template options, pass a synthetic complete startup round trip with correct counts, retain rejection of genuinely divergent counts and oversized prompts, and render the error at 80-, 100- and 160-column widths.

Tokenizer IDs and model replies in these new tests are explicitly synthetic. Transformers/tokenizer model assets and MLX are unavailable in this test container, so no actual Bonsai tokenizer, Metal inference, live Claude Code or model benchmark ran here. The read-only command above performs the actual tokenizer/server parity check on the user's Mac; real startup then tests the model.

Eight separate overlay-updater tests also passed, covering configuration preservation, backups/idempotence, running-session refusal, local edits, corrupt payloads, symlinks, rollback and unsafe paths.

The existing legacy full-suite limitation remains: optional `watchdog` modules are not included in the executed managed-workflow test selection. No historical full-suite success is inferred from the 235 count.

Executed transcripts are under `validation/token-count/`. The source update receipt is `TOKEN-COUNT-UPDATE.sha256`; the original full-distribution manifest is retained unchanged by the overlay and is historical for replaced files.
