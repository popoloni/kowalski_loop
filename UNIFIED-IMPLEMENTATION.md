# Unified implementation map


> **Audit build 2.1:** monitoring fixes, backend-specific response replay and a live read-only `dashboard --verify --json` check are documented in [DASHBOARD-AUDIT.md](DASHBOARD-AUDIT.md). The validation figures below are the original 2.0 record; the current audit report records the additional checks.

*7 October 2026 · integration 2.0*

## One source, not synchronized copies

`llmstack_config.json` is the only accepted persistent configuration for managed sessions. `llmstack/managed_config.py` validates it, expands paths relative to its own directory, and derives an in-memory adapter view. Unknown/obsolete managed keys are rejected instead of merging old large-machine defaults. There is no runtime load or generation of `llmstack_m4_16gb.json`.

The existing `llmstack.config.load_config()` recognizes this schema before applying legacy presets. Normal `run`, `serve`, `model`, `dashboard`, `interactive`, `claude`, `eval`, `status`, `probe`, `chat`, `stop` and `fetch-evals` commands dispatch through it. Historical legacy functionality remains in the source for explicit legacy configurations; it is not used for the supplied two-model file. Internal `llmstack/m4/` module names are code organization, not a separate configuration or required user command.

Selection and the session lifecycle use the same advisory lock associated with the canonical file. A model selection writes that file atomically and is refused while the service owns it. JSON hashing ignores formatting/key order but tracks semantic changes. A manual edit mid-session does not reload a different model or change limits under a client: later requests fail and the dashboard identifies the mismatch.

## Normal startup owns the whole session

`bin/launch_kowalski.bash` still starts `llmstack.cli run`. `managed_control.dispatch()` routes the common config to the native session manager. It preflights the exact selected runtime, starts one process, publishes loading/probing/ready/error state, hosts the authenticated gateway, runs the synthetic tool round trip and starts the existing dashboard in a terminal by default. No CCR, Headroom, draft model, memory override or automatic model fallback is launched for the shortlist.

`SessionState` atomically publishes the current session record and writes a session-specific telemetry stream. Stop/shutdown only signal owned children. Port checks allow TCP TIME_WAIT reuse without enabling SO_REUSEPORT or accepting an active listener. Worker tracebacks and native-process exits invalidate readiness; an HTTP 200 model catalogue cannot hide a dead worker.

## Existing dashboard, selected session

`llmstack/tools/dflash_dashboard.py` has a native-session monitor and rendering branch in the existing dashboard entry point. `launch_dashboard.bash` and the automatic startup both execute that module. It reads the canonical file, verifies which session it is observing, and filters request/evaluation telemetry by session ID. It never populates native panels with old DFlash/Headroom logs.

Native decode rates are taken only from reported counters. System available memory, swap and native PID/create-time-matched RSS are observed separately. GPU memory, power and thermal metrics are unavailable rather than inferred. The same dashboard exposes `--json` and `--once` snapshots. A separately launched dashboard follows new sessions; an automatically launched one is pinned to its owner's session.

## Claude and evaluation attach, not start

`managed_control.attach()` verifies the live gateway against the local session record, canonical config path, semantic digest and selected model. A CLI operation pins the session ID. `X-Kowalski-Session` accompanies requests, including Claude's documented custom-header environment variable. The gateway rejects requests from an old session after restart. One client-operation lock prevents overlapping interactive/evaluation runs; one inference lock protects native generation.

`llmstack interactive`/`launch_claude.bash` derive model, URL, key, context, output and workspace from that common configuration. The original compact restricted Claude harness is retained. The local protocol adapter supports text and genuine client tool-use/result structures with exact token admission; it does not invent tool calls from prose, enable hidden shell tools or provide a cloud fallback. Its backend request is non-streaming: SSE heartbeat/event framing must not be reported as incremental generation or client TTFT.

Evaluation wrappers now use the same running session and selected model. The source-controlled fork is fetched only by explicit command. Original task/scoring definitions remain in the fork; local transport, small sweep limits, restricted Claude harness and external pytest verification are declared variations. Per-task progress reaches the dashboard and run artifacts include the session ID and common-config digest. Native environment dependencies and model weights are not installed by the controller.

## Trust and residual limitations

Packed Bonsai invokes custom checkpoint Python/Metal. A one-time approval hashes the reviewed loader into the common config; startup requires that hash or explicit renewed approval. This is traceability, not code auditing. Do not use untrusted shared accounts or expose loopback ports through tunnels. The native port is loopback-only and is not a per-user isolation boundary.

Claude's restricted file scope is not an OS sandbox for model-modified Python executed by the benchmark's verifier. A disposable account/VM without secrets remains required for that stage. The gateway's credential is a local secret, not an Anthropic account credential. Offline library settings are not a full telemetry audit of third-party software. Perform an end-to-end disconnected test only after fetching required assets.

Automatic startup cannot prove a model's capability. The live tool gate can fail; the 4K admission budget can reject a large Claude payload. Those cases are surfaced rather than silently made permissive. Existing plan/matrix scripts for the old large-machine stack are not claimed to be benchmark-equivalent to this bounded managed path.

## Primary runtime references

The implementation is grounded in the supplied Kowalski archive and its prior native adapters. External interfaces rechecked on 7 October 2026:

- [Claude Code CLI reference](https://code.claude.com/docs/en/cli-reference): bare/restricted operation and file-tool selection.
- [Claude Code environment variables](https://code.claude.com/docs/en/env-vars): local base URL, model-role mapping and newline-separated custom headers.
- [The user's Raschka evaluation fork](https://github.com/popoloni/local-coding-agent-evals) and [coding problem definitions](https://github.com/popoloni/local-coding-agent-evals/blob/main/agent-problem-pack/scripts/pack_tools.py).
- [Reasoning scorer](https://github.com/popoloni/local-coding-agent-evals/blob/main/hard-tool-reasoning-benchmark/llmstack_hard_reasoning_bench.py).

No benchmark capability or performance result is added merely because the integration code is present.
