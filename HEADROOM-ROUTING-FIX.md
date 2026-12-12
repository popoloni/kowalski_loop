# Kowalski 2.10 — keep Headroom on the verified local route

*8 October 2026. Source correction for the delivered 2.9 integration. No model benchmark or actual-Mac run is implied.*

## The failure and its cause

The reported startup probe returned a LiteLLM/OpenAI authentication error. Claude then correctly refused to attach because the tool round trip had not passed. This is a routing failure, not a verdict on Bonsai's tool capability, context size, or 16 GiB capacity policy. Do not provide a real OpenAI/Anthropic API key to make the error disappear.

The delivered `llmstack/workflows/headroom.py` set `HEADROOM_BACKEND=openai`. In the reviewed Headroom provider registry, a backend other than `anthropic` selects an optional translated provider backend; `openai` selects LiteLLM/OpenAI. That constructor does not use the separately configured direct-proxy target in the same way. Our `OPENAI_TARGET_API_URL` setting was therefore insufficient. The previous test proxy blindly forwarded to that URL and did not implement the provider-selection distinction, which is why that test missed the defect.

The corrected route explicitly selects `--backend anthropic`, Headroom's name for its direct/no-LiteLLM backend, together with `--openai-api-url http://127.0.0.1:<guard_port>`. The *request* is still OpenAI-compatible chat; `anthropic` here does not mean an external Anthropic destination. The only configured upstream is Kowalski's private post-compression guard. The actual ports are read from `llmstack_config.json`.

The earlier local-only assurance was too broad. The error is consistent with the wrong provider-authentication path, but the pasted error alone does not establish exactly which requests or payloads reached an external service. Stop the old session and retain its logs. Its generated Headroom-hop credential is local and ephemeral, not a purchased provider credential; fresh hop credentials are generated on restart. No unrelated cloud credential is needed for this correction.

Primary sources: [Headroom provider selection](https://raw.githubusercontent.com/chopratejas/headroom/main/headroom/providers/registry.py), [proxy CLI](https://raw.githubusercontent.com/chopratejas/headroom/main/headroom/cli/proxy.py), [direct OpenAI forwarding](https://raw.githubusercontent.com/chopratejas/headroom/main/headroom/proxy/handlers/openai.py), [proxy authentication and offline behavior](https://raw.githubusercontent.com/headroomlabs-ai/headroom/main/docs/content/docs/proxy.mdx). These explain the reviewed interface; the local diagnostic below tests the installed version rather than assuming it matches every current upstream detail.

## What changes

Headroom remains in the path for both the original direct executor and Claude/agent executor. Nothing silently bypasses compression or substitutes a cloud model. Configuration, model selection, plan files, original Supervisor/retry behavior, memory limits, checkpoint approval and Claude permissions stay unchanged.

The launcher removes inherited provider destinations/credentials and explicitly supplies local-only forwarding arguments. Proxy authentication and private-upstream authentication use two different random tokens, with `X-Headroom-Proxy-Token` separate from `Authorization`. This avoids Headroom stripping the proxy credential from the upstream header. No token is placed in the recorded command or dashboard.

A route handshake now sends a synthetic, non-sensitive request through the **installed Headroom process** to an authenticated private guard. The guard returns an unpredictable one-use receipt without calling the model. A healthy `/health` endpoint alone is not enough. Normal startup requires the route receipt, then its usual actual text/tool readiness tests.

For real requests, one private-guard admission is allowed per outer call. A hidden Headroom retry cannot start a second native generation. A response must correspond to this guard's response, not an old semantic-cache reply; `--no-cache` disables Headroom's semantic response cache, not the model's KV/prefix cache or its compression transforms. The known `max_tokens` → `max_completion_tokens` forwarding rewrite is normalized back only with an unchanged output allowance. Changes to model identity, output budget or advertised tool names are rejected.

The existing dashboard reports the private upstream URL, local-route verification and separate routing-error count. Zero model responses remains correct when a route failure happens before native inference. Missing native timing counters remain unavailable.

### Outbound-connection protection and its boundary

Before importing Headroom, its own Python interpreter installs a Python networking audit and HTTPX per-request/redirect check. IP connections are limited to the configured private guard; listening is limited to the configured loopback proxy port. External DNS, remote addresses, another local server, redirects outside that route, and spawned subprocess escape paths are rejected. Uvicorn uses standard asyncio, and Headroom's macOS re-exec tuning is disabled so it cannot silently escape that guard. Anonymous beacons, updates/telemetry and learned compressor downloads are explicitly disabled.

**This is defense in depth, not an operating-system network sandbox or a security proof for arbitrary native extensions.** Installed Headroom/HTTPX compatibility is checked on your Mac before another model attempt. Missing assets or an attempted disallowed startup operation are diagnostic failures, not a reason to disable the guard or enable downloads during inference. No new dependency is installed by this patch.

## 1. Stop, then apply the patch

Exit Claude. Stop Kowalski normally with Ctrl+C and wait for its owned processes to exit. Keep the current configuration, workspaces and logs.

Extract `Kowalski_Headroom_Routing_Fix_2_10.zip` into Downloads, then run:

```bash
"$HOME/LocalAI/kowalski-unified/env/bin/python" "$HOME/Downloads/Kowalski_Headroom_Routing_Fix_2_10/apply_update.py" "$HOME/LocalAI/kowalski-unified"
```

The updater checks the delivered 2.9 source, creates backups and refuses unrecognized local edits. It does not change `llmstack_config.json`, its Bonsai approval, the fixed 16 GiB policy, native Python environments, model files, gateway key, Headroom installation, plans, workspaces or results. Repeated application is idempotent. No reinstall or model download is required.

Do **not** rerun `workflow configure`: that would reset unrelated workflow defaults. Do not replace your custom configuration with a sample file.

## 2. Verify the installed Headroom without a model

While Kowalski is stopped:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
env/bin/python -m llmstack.tools.check_headroom_route
```

The checker reads your common configuration, runs its actual Headroom executable under the local-route guard, and temporarily uses only the configured proxy and guard ports. It does not import a model runtime, load weights, invoke Claude, execute a file tool, submit a real generation, or mark the live tool gate successful. It closes the temporary owned processes and writes a new diagnostic file.

Proceed only when it prints:

```json
{
  "passed": true,
  "route_verified": true,
  "native_inference": false,
  "processes_stopped": true
}
```

The report also includes the `report_path`, the effective upstream, protected launch command, `preflight_log`, `process_log` and `egress_log` paths. Some log files exist only if that stage was reached or an outbound attempt was blocked. A failure must not be treated as a pass just because the proxy has started listening. In particular, do not run the model or supply a cloud key after an authentication or route error.

This is a routing/authentication test. It does not measure compression quality, native model performance or 16 GiB hardware equivalence.

## 3. Start Kowalski normally

In Terminal A:

```bash
bash bin/launch_kowalski.bash
```

The session identifies `2.10-headroom-local-route`. It must show the local route as VERIFIED and complete the appropriate real startup gate. In interactive serving mode, wait for READY and Tool gate PASS before starting Claude. In the already-configured unattended plan mode, the original workflow starts the plan automatically after its required gate; do not start an overlapping client.

For an interactive serving session, in Terminal B:

```bash
cd "$HOME/LocalAI/kowalski-unified" &&
bash bin/kowalski.bash dashboard --verify --json
```

Only after verification passes:

```bash
bash bin/launch_claude.bash
```

Both models still use the same common configuration and the same Headroom/guard chain. There is no second configuration or alternative model/URL to synchronize. The M2 Pro remains the actual host; the 16 GiB capacity-policy limits remain in force, without claiming emulation of M4 compute, bandwidth or paging.

## Validation and limits

See `ROUTING-VALIDATION.md` and `validation/headroom-route/` for completed tests and exact scope. The routing fixtures explicitly model provider selection and distinct proxy/upstream authentication. They include actual local HTTP subprocesses, an ASGI/Uvicorn/HTTPX path, no-inference one-use guard verification, response-identity validation, unchanged token allowances, and rejection of external networking before a connection is made.

No live Bonsai/Qwen inference, real Claude process, installed Headroom compression engine, M2/M4 benchmark or operating-system network sandbox ran in this container. The required installed-Headroom diagnostic addresses that untested external boundary before you submit another real prompt. All numeric test counts refer to controller tests, not model performance or coding results.
