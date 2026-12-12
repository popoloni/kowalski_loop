# Kowalski 2.13 — restore the original model catalog

This revision restores the model registry from the verified July 2026 Kowalski `llmstack_config.json` while retaining the two later compact candidates.

The restored official aliases are:

- `dflash-qwen27b-dense` — `mlx-community/Qwen3.6-27B-4bit` + `z-lab/Qwen3.6-27B-DFlash`
- `dflash-ornith35b-moe` — `mlx-community/Ornith-1.0-35B-4bit` + `z-lab/Qwen3.6-35B-A3B-DFlash`
- `dflash-qwen35b-moe` — `mlx-community/Qwen3.6-35B-A3B-4bit` + `z-lab/Qwen3.6-35B-A3B-DFlash`
- `dflash-gemma4-12b` — `mlx-community/gemma-4-12B-it-4bit` + `z-lab/gemma4-12B-it-DFlash`
- `mlx-gemma4-12b` — `mlx-community/gemma-4-12b-coder-fable5-composer2.5-4bit`
- `mlx-ornith35b` — `mlx-community/Ornith-1.0-35B-4bit`
- `turboquant-qwen35b-moe` — `manjunathshiva/Qwen3.6-35B-A3B-tq3-g32`

The compact candidates remain:

- `bonsai-ternary`
- `qwen38-iq2s`

No Empero model is present in this revision.

## Why the catalog changed

The earlier managed integration reduced the persistent registry to the two compact models. That was too destructive: the original framework was explicitly multi-backend and already contained Qwen3.6-35B-A3B, Qwen3.6-27B, Ornith, Gemma and TurboQuant entries. 2.13 restores those aliases rather than replacing them with new names or variants.

In particular, `dflash-qwen35b-moe` is restored to the original `mlx-community/Qwen3.6-35B-A3B-4bit`; it is not the later OptiQ replacement that appeared in an intermediate default registry.

## Local-only behavior in managed mode

The original catalog uses Hugging Face repository IDs. Managed 2.13 keeps those IDs in `llmstack_config.json`, but it does **not** download a model at startup. When one of the restored aliases is selected, Kowalski resolves the repository ID against the local Hugging Face cache. If the required target or DFlash draft is absent, preflight fails with an explicit message.

Likewise, Kowalski does not install or upgrade DFlash, MLX-LM or TurboQuant automatically. For a restored backend it tries, in order:

1. `models.<alias>.runtime_python` when explicitly configured;
2. `KOWALSKI_LEGACY_RUNTIME_PYTHON` when explicitly exported;
3. the current Kowalski Python when it already contains the required backend;
4. the repository `env/bin/python`;
5. the original documented `~/local-llm-workspace/env/bin/python`.

Every candidate is checked for the actual backend before it is used. If none is compatible, preflight stops and asks for an explicit `runtime_python` path.

## Restore an existing 2.12 installation

The 2.13 update merges only missing original aliases into `models`. It preserves the active model, resource policy, Headroom settings, workflow state, Bonsai approval, Qwen3.8 path and any non-catalog custom models. A conflicting existing alias is not overwritten unless `--replace-conflicts` is explicitly requested.

After installing 2.13 you can inspect the catalog with:

```bash
bash bin/kowalski.bash model list
```

You can also re-run the catalog comparison without modifying the file:

```bash
bash bin/kowalski.bash model restore-official
```

and apply missing entries deliberately with:

```bash
bash bin/kowalski.bash model restore-official --apply
```

## Resource profiles are separate from the registry

Restoring a model does not imply that it fits the active memory policy. For example, the original configuration declares `dflash-qwen35b-moe` with `ram_required_gb: 56`. A 16-GiB target profile therefore rejects it before startup. Select a 64-GiB resource profile while Kowalski is stopped if you want to run the larger original models.

The two compact entries remain available for the 16-GiB experiments. Model registry restoration and memory-policy selection are deliberately separate operations.
