"""Additive configuration for the original loop; no second config file."""
from __future__ import annotations
import copy
import re
from pathlib import Path
from llmstack.m4.common import LocalError

LEGACY_TYPES = {"mlx", "dflash", "turboquant"}
TYPES = LEGACY_TYPES | {"mlx_packed", "llamacpp_iq2", "omlx"}


def _hub_ref(value):
    if not isinstance(value, str):
        return False
    v=value.strip()
    if not v or v.startswith(("/", "./", "../", "~/")):
        return False
    # The restored official registry uses org/repository identifiers. Managed
    # startup resolves them from the local Hugging Face cache only.
    return v.count("/")==1 and all(part and part not in (".", "..") for part in v.split("/"))


def normalize_model(name, model, raw, cfg, local, known, number, integer):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}", name):
        raise LocalError("Invalid model alias.")
    common = {"type", "target", "source", "description", "runtime_python", "runtime_executable", "checkpoint_code_sha256", "temp", "top_p", "top_k", "prefill_step_size", "prompt_cache_entries", "host_cache_mib", "presence_penalty", "repeat_penalty", "ram_required_gb", "context_window", "max_tokens", "draft", "verify_mode", "chat_template_args", "cache_max_entries", "cache_max_bytes", "max_snapshot_tokens", "prompt_concurrency", "kv_k_bits", "kv_v_bits", "kv_min_tokens", "best_for", "stability_profile", "stability_overrides", "tokenizer_path", "api_model", "server_module", "server_entrypoint"}
    if model.get("type") == "omlx":
        common |= {"ownership", "base_url", "auth", "api_key_file", "token_count_contract", "transport", "text_only", "min_p", "frequency_penalty", "thinking_mode", "thinking_budget_tokens"}
    known(model, common, "models."+name)
    typ = model.get("type")
    if typ not in TYPES: raise LocalError("Unsupported registered backend: " + str(typ))
    # The two new 16-GiB adapters remain explicit local paths. The restored
    # official mlx/dflash/turboquant catalog may retain its original Hub IDs;
    # active-model preflight resolves those IDs from the local cache and never
    # downloads them implicitly.
    target=model.get("target")
    if typ == 'omlx' and model.get('transport') == 'host-relay-v1':
        model.setdefault('source', name)
    elif typ in LEGACY_TYPES and _hub_ref(target):
        model["target"] = target.strip()
        model.setdefault("source", model["target"])
    else:
        model["target"] = local(target, name+".target")
        model.setdefault("source", name)
    for k, default, lo, hi in (("temp", .7, 0, 2),("top_p", .95, .01, 1)):
        model.setdefault(k, default); number(model[k], name+"."+k, lo, hi)
    model.setdefault("top_k", 20);integer(model["top_k"],name+".top_k",0 if typ == 'omlx' else 1,100)
    model.setdefault("prefill_step_size",128);integer(model["prefill_step_size"],name+".prefill_step_size",32,8192)
    if typ == "omlx":
        from llmstack.omlx import validate_model
        from llmstack.generation_policy import sampler_defaults, SAMPLERS
        for wire_key, value in sampler_defaults(model).items():
            model[SAMPLERS[wire_key][0]] = value
        # The common mode is authoritative; separate host-model configurations
        # carry these same fields so the relay can attest their equality.
        for key, default in (("thinking_mode", "off"), ("thinking_budget_tokens", 0)):
            if key in model and model[key] != raw.get(key, default):
                raise LocalError('Model reasoning settings must match the common configuration.')
            model[key] = raw.get(key, default)
        model['max_tokens'] = cfg['output_tokens']
        if model.get('transport') != 'host-relay-v1':
            model["tokenizer_path"] = local(model.get("tokenizer_path", model["target"]), name+".tokenizer_path")
        if model.get("api_key_file"):
            model["api_key_file"] = local(model["api_key_file"], name+".api_key_file")
        model.update(validate_model(model))
    elif typ == "llamacpp_iq2":
        model["runtime_executable"] = local(model.get("runtime_executable"), "runtime_executable", resolve=False)
        for k, default, lo, hi in (("presence_penalty",1.5,0,2),("repeat_penalty",1.,1,2)):
            model.setdefault(k,default);number(model[k],k,lo,hi)
        model.setdefault("host_cache_mib",256);integer(model["host_cache_mib"],"host_cache_mib",0,512)
        model["api_model"] = model.get("api_model", name)
    else:
        if model.get("runtime_python"):
            model["runtime_python"] = local(model.get("runtime_python"),name+".runtime_python",resolve=False)
        elif typ not in LEGACY_TYPES:
            model["runtime_python"] = local(model.get("runtime_python"),name+".runtime_python",resolve=False)
        model.setdefault("prompt_cache_entries",1);integer(model["prompt_cache_entries"],"prompt_cache_entries",1,2)
        model["api_model"] = model.get("api_model",model["target"])
        if model.get("tokenizer_path"):
            tok=model["tokenizer_path"]
            model["tokenizer_path"] = tok.strip() if typ in LEGACY_TYPES and _hub_ref(tok) else local(tok,name+".tokenizer_path")
        if typ == "mlx_packed":
            approval=model.get("checkpoint_code_sha256")
            if approval is not None and (not isinstance(approval,str) or not re.fullmatch("[0-9a-f]{64}",approval)):
                raise LocalError("Checkpoint approval must be null or a SHA-256 hash.")
    if model.get("draft"):
        draft=model["draft"]
        model["draft"] = draft.strip() if typ in LEGACY_TYPES and _hub_ref(draft) else local(draft, name+".draft")
    if "ram_required_gb" in model:number(model["ram_required_gb"],name+".ram_required_gb",1,1024)
    model.update(serve_host=raw["local_host"],serve_port=cfg["backend_port"],context_window=cfg["context_tokens"],max_tokens=cfg["output_tokens"])


def normalize_workflow(raw,cfg,path,local,known,number,integer,boolean):
    w=copy.deepcopy(raw.get("workflow",{}))
    known(w,{"startup", "engine", "three_loop", "task_timeout_seconds", "allow_verification_code", "allow_agent_edits", "stop_server_on_complete", "workspace_approved"},"workflow")
    w.setdefault("startup","serve")
    if w["startup"] not in ("serve","loop"):raise LocalError("workflow.startup must be serve or loop.")
    w.setdefault("engine", "supervisor")
    if w["engine"] not in ("supervisor", "three_loop"):
        raise LocalError("workflow.engine must be supervisor or three_loop.")
    if w["engine"] == "three_loop":
        policy = w.get("three_loop")
        keys = {"project_config", "run_dir", "max_run_seconds", "max_native_calls", "max_total_tokens", "max_attempts"}
        known(policy, keys, "workflow.three_loop")
        if set(policy) != keys:
            raise LocalError("workflow.three_loop requires explicit project_config, run_dir and all four run budgets.")
        for key in ("project_config", "run_dir"):
            policy[key] = local(policy[key], "workflow.three_loop." + key)
        integer(policy["max_run_seconds"], "workflow.three_loop.max_run_seconds", 1, 86400)
        integer(policy["max_native_calls"], "workflow.three_loop.max_native_calls", 1, 10000)
        integer(policy["max_total_tokens"], "workflow.three_loop.max_total_tokens", 1, 100000000)
        integer(policy["max_attempts"], "workflow.three_loop.max_attempts", 1, 8)
    elif "three_loop" in w:
        raise LocalError("workflow.three_loop is only valid when workflow.engine is three_loop.")
    for key in ("allow_verification_code","allow_agent_edits","stop_server_on_complete","workspace_approved"):
        w.setdefault(key,False);boolean(w[key],"workflow."+key)
    w.setdefault("task_timeout_seconds",900);number(w["task_timeout_seconds"],"workflow.task_timeout_seconds",30,7200)
    w["restored"] = "workflow" in raw
    cfg["workflow"]=w
    defaults={"loop_mode":"plan","max_retries":3,"max_resumes":0,"agent_format_retries":0,"size_threshold_bytes":12000,
              "require_change":True,"wiring_check":True,"review_enabled":False,"verification_plugins":{},"thinking_mode":"off","allow_already_done_if_verified":True,
              "continuous_poll_seconds":2,"watch_poll_seconds":2,"watch_debounce_seconds":.5}
    for k,v in defaults.items():cfg[k]=copy.deepcopy(raw.get(k,v))
    if cfg["loop_mode"] not in ("plan","continuous","watch","supervised"):raise LocalError("Unknown original loop_mode.")
    if w["engine"] == "three_loop" and cfg["loop_mode"] != "plan":
        raise LocalError("The three_loop engine runs ordered milestones; loop_mode must be plan.")
    for k in ("max_retries","max_resumes","agent_format_retries"):integer(cfg[k],k,0 if k!="max_retries" else 1,10)
    integer(cfg["size_threshold_bytes"],"size_threshold_bytes",256,65536)
    for k in ("require_change","wiring_check","review_enabled","allow_already_done_if_verified"):boolean(cfg[k],k)
    # LLM review stays an optional, source-documented advisory gate. The managed
    # experiment uses deterministic verification instead of its legacy fail-open call.
    # The original advisory review semantics are retained, including fail-open errors.
    from llmstack.generation_policy import reasoning_policy
    cfg['thinking_budget_tokens'] = raw.get('thinking_budget_tokens', 0)
    reasoning_policy(dict(cfg['models'][cfg['active_model']], thinking_mode=cfg['thinking_mode'],
                          thinking_budget_tokens=cfg['thinking_budget_tokens']), output_tokens=cfg['output_tokens'])
    if w["restored"] and not raw.get("resources", {}).get("enabled"):
        raise LocalError("Restored workflow requires an explicit enabled target-capacity resource policy.")
    from llmstack.config import normalize_verification_plugins
    cfg["verification_plugins"]=normalize_verification_plugins(cfg["verification_plugins"])
    for k in ("plan_file","runlog_file","continuous_queue_file","watch_queue_file","watch_root"):
        if raw.get(k):cfg[k]=local(raw[k],k)
    cfg.setdefault("plan_file",str(path.parent/"experiments"/"pacman-loop"/"plan.json"))
    cfg.setdefault("runlog_file",str(Path(cfg["log_dir"])/"kowalski_runlog.jsonl"))
    cfg.setdefault("continuous_queue_file",str(path.parent/"task_queue.json"))
    cfg.setdefault("watch_queue_file",cfg["continuous_queue_file"])
    cfg.setdefault("watch_root",cfg["dev_root"])
    cfg["retry_policy"]=normalize_retry(raw.get("retry_policy",{}))
    r=copy.deepcopy(raw.get("resources",{}))
    if r:
        known(r,{"enabled","target_ram_gib","os_reserve_gib","native_limit_gib","native_limit_tolerance_percent","mlx_memory_gib","mlx_cache_mib","poll_seconds","max_swap_growth_gib","min_host_available_gib"},"resources")
        boolean(r.get("enabled"),"resources.enabled")
        number(r.get("target_ram_gib"),"target_ram_gib",4,1024)
        number(r.get("os_reserve_gib"),"os_reserve_gib",2,64)
        number(r.get("native_limit_gib"),"native_limit_gib",1,512)
        number(r.get("native_limit_tolerance_percent", 0), "native_limit_tolerance_percent", 0, 10)
        number(r.get("mlx_memory_gib"),"mlx_memory_gib",1,512)
        integer(r.get("mlx_cache_mib"),"mlx_cache_mib",0,512)
        number(r.get("poll_seconds"),"resources.poll_seconds",.05,1)
        number(r.get("max_swap_growth_gib"),"max_swap_growth_gib",0,1)
        number(r.get("min_host_available_gib"),"min_host_available_gib",1,8)
        if not r["mlx_memory_gib"]<=r["native_limit_gib"]<r["target_ram_gib"]-r["os_reserve_gib"]:
            raise LocalError("Resource budget must leave capacity for controller, Claude, Headroom and verifier, plus the OS reserve.")
    cfg["resources"]=r
    h=copy.deepcopy(raw.get("headroom",{}))
    if h:
        known(h,{"enabled","executable","port","guard_port","code_aware"},"headroom")
        boolean(h.get("enabled"),"headroom.enabled");boolean(h.get("code_aware",True),"headroom.code_aware")
        h["executable"]=local(h.get("executable"),"headroom.executable",resolve=False)
        for k in ("port","guard_port"):integer(h.get(k),"headroom."+k,1024,65535)
        if len({h["port"],h["guard_port"],cfg["gateway_port"],cfg["backend_port"]})!=4:raise LocalError("Headroom and guard ports must be distinct from gateway/native ports.")
    cfg["headroom"]=h


def normalize_retry(raw):
    if not isinstance(raw,dict) or set(raw)-{"direct_to_agent","agent_to_direct","outcomes","max_switches"}:
        raise LocalError("retry_policy needs direct_to_agent, agent_to_direct, outcomes, max_switches.")
    result={"direct_to_agent":True,"agent_to_direct":True,"outcomes":["VERIFY_FAILED","BAD_OUTPUT","FORMAT_ERROR","OUTPUT_LIMIT"],"max_switches":1}
    result.update(raw)
    if any(type(result[k]) is not bool for k in ("direct_to_agent","agent_to_direct")):raise LocalError("Retry switches must be booleans.")
    if type(result["max_switches"]) is not int or not 0<=result["max_switches"]<=3:raise LocalError("max_switches must be 0..3.")
    allowed={"VERIFY_FAILED","BAD_OUTPUT","FORMAT_ERROR","OUTPUT_LIMIT","CONTEXT_LIMIT"}
    if not isinstance(result["outcomes"],list) or not set(result["outcomes"])<=allowed:raise LocalError("Only completed, recoverable failures may switch executor; timeout/memory/transport may not.")
    return result
