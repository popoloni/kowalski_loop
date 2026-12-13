"""One persistent configuration: llmstack_config.json.

The normalized dictionary is an in-memory view used by native adapters. Session
snapshots are evidence, never a second configuration or an override source.
"""
from __future__ import annotations
import contextlib
import copy
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
from .m4.common import LocalError, sha256
from .models.official_catalog import official_models

CHOICES = tuple(official_models()) + ("bonsai-ternary", "qwen38-iq2s")
CONFIG_NAME = "llmstack_config.json"
MODE = "managed_local"


def config_path(path=None):
    path = Path(path or CONFIG_NAME).expanduser().absolute()
    if path.name != CONFIG_NAME:
        raise LocalError("Only llmstack_config.json is accepted. Separate M4 configuration files are retired.")
    if path.is_symlink():
        raise LocalError("Refusing symlinked configuration; use the actual llmstack_config.json path.")
    return path.resolve()


def digest(raw):
    return hashlib.sha256(json.dumps(raw, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def read_raw(path=None):
    path = config_path(path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise LocalError(f"Cannot read {path}: {e}") from e
    if not isinstance(raw, dict):
        raise LocalError("Configuration must be a JSON object.")
    return path, raw


def unchanged(cfg):
    if not cfg.get("_config_sha256"):
        return True  # in-memory test fixture, not a managed production session
    try:
        _, raw = read_raw(cfg["_path"])
        return digest(raw) == cfg["_config_sha256"]
    except (LocalError, ValueError):
        return False


def lock_path(path):
    return config_path(path).parent / ".local" / "kowalski-session.lock"


@contextlib.contextmanager
def configuration_lock(path):
    """Shared by selection/config writes and the running service lifecycle."""
    lock = lock_path(path)
    lock.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if lock.is_symlink():
        raise LocalError("Refusing symlinked lifecycle lock.")
    stream = lock.open("a+")
    try:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise LocalError("Kowalski owns this configuration. Stop the current session before selecting a model or editing its settings.", 409) from e
        yield
    finally:
        stream.close()


def default_config(lab=None, llama=None):
    lab = str(Path(lab).expanduser().absolute()) if lab else "~/LocalAI/qwen-bonsai-lab"
    return {
        "schema_version": 2,
        "runtime_mode": MODE,
        "active_model": "bonsai-ternary",
        "dev_root": "./workspace",
        "local_host": "127.0.0.1",
        "inference_port": 8787,
        "gateway_port": 8790,
        "log_dir": "./logs",
        "hardware": {"model": "Mac mini M4", "ram_gb": 16},
        "session": {
            "state_dir": "./.local/kowalski",
            "context_tokens": 4096, "output_tokens": 1024, "token_margin": 128,
            "request_timeout_seconds": 300, "startup_timeout_seconds": 300,
            "auto_probe": True
        },
        "dashboard": {"auto_start": True, "refresh_seconds": 0.5},
        "claude": {"timeout_seconds": 900, "max_turns": 12,
                   "tools": ["Read", "Edit", "Write", "Glob"]},
        "evaluations": {
            "repo": "./local-coding-agent-evals",
            "remote": "https://github.com/popoloni/local-coding-agent-evals.git",
            "ref": "main", "speed_words": [128, 512, 1024],
            "speed_output_tokens": 256, "reasoning_output_tokens": 768,
            "verifier_timeout_seconds": 120
        },
        "models": {
            **official_models(),
            "bonsai-ternary": {
                "type": "mlx_packed", "target": lab + "/models/bonsai-ternary",
                "runtime_python": lab + "/venv-ternary/bin/python",
                "source": "inductiveML/Ternary-Bonsai-27B-mlx-lossless-1.75bpw",
                "checkpoint_code_sha256": None,
                "description": "Packed ternary Bonsai; custom code needs one-time hash-bound approval.",
                "temp": 0.7, "top_p": 0.95, "top_k": 20,
                "prefill_step_size": 128, "prompt_cache_entries": 1
            },
            "qwen38-iq2s": {
                "type": "llamacpp_iq2", "target": lab + "/models/qwen38-iq2s/Qwen3.8-27B-UD-IQ2_S.gguf",
                "runtime_executable": str(llama or "/opt/homebrew/bin/llama-server"),
                "source": "unsloth/Qwen3.8-27B-GGUF / Qwen3.8-27B-UD-IQ2_S.gguf",
                "description": "Selected Qwen3.8 IQ2_S GGUF; no draft or expert offload.",
                "temp": 0.7, "top_p": 0.8, "top_k": 20,
                "presence_penalty": 1.5, "repeat_penalty": 1.0,
                "prefill_step_size": 128, "host_cache_mib": 256
            }
        }
    }


def integer(value, name, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise LocalError(f"{name} must be an integer in {minimum}..{maximum}.")
    return value


def number(value, name, minimum, maximum):
    if type(value) not in (int, float) or not math.isfinite(value) or not minimum <= value <= maximum:
        raise LocalError(f"{name} must be a finite number in {minimum}..{maximum}.")
    return value


def boolean(value, name):
    if type(value) is not bool:
        raise LocalError(f"{name} must be a JSON boolean.")
    return value


def known(obj, keys, name):
    if not isinstance(obj, dict):
        raise LocalError(f"{name} must be an object.")
    unknown = set(obj) - set(keys)
    if unknown:
        raise LocalError(f"Unknown or obsolete {name} settings: {', '.join(sorted(unknown))}. Do not mix the legacy/M4 schemas.")


def normalize(raw, path):
    path = config_path(path)
    if raw.get("schema_version") != 2 or raw.get("runtime_mode") != MODE:
        raise LocalError("Expected schema_version=2 and runtime_mode=managed_local in llmstack_config.json.")
    known(raw, {"schema_version", "runtime_mode", "active_model", "dev_root", "local_host", "inference_port", "gateway_port", "log_dir", "hardware", "session", "dashboard", "claude", "evaluations", "models", "direct", "resources", "headroom", "workflow", "plan_file", "loop_mode", "continuous_queue_file", "continuous_poll_seconds", "watch_queue_file", "watch_root", "watch_poll_seconds", "watch_debounce_seconds", "max_retries", "max_resumes", "agent_format_retries", "size_threshold_bytes", "require_change", "wiring_check", "review_enabled", "verification_plugins", "thinking_mode", "thinking_budget_tokens", "allow_already_done_if_verified", "runlog_file", "retry_policy", "legacy_runtime_python", "configuration_profiles"}, "configuration")
    if raw.get("local_host") != "127.0.0.1":
        raise LocalError("This single-user configuration binds only 127.0.0.1.")
    if not isinstance(raw.get("models"), dict) or not raw["models"] or raw.get("active_model") not in raw["models"]:
        raise LocalError("Select an active_model present in the common model registry.")
    def local(value, name, resolve=True):
        if not isinstance(value, str) or not value.strip():
            raise LocalError(f"{name} must be a nonempty local path.")
        p = Path(value).expanduser()
        if not p.is_absolute(): p = path.parent / p
        return str(p.resolve() if resolve else p.absolute())
    s, d, c, ev = [copy.deepcopy(raw.get(k, {})) for k in ("session", "dashboard", "claude", "evaluations")]
    known(s, {"state_dir", "context_profile", "context_tokens", "output_tokens", "token_margin", "request_timeout_seconds", "startup_timeout_seconds", "auto_probe"}, "session")
    known(d, {"auto_start", "refresh_seconds"}, "dashboard")
    known(c, {"timeout_seconds", "max_turns", "tools", "compaction", "read_max_tokens"}, "claude")
    if c.get("compaction", "auto") not in ("auto", "disabled"):
        raise LocalError("claude.compaction must be auto or disabled.")
    known(ev, {"repo", "remote", "ref", "speed_words", "speed_output_tokens", "reasoning_output_tokens", "verifier_timeout_seconds"}, "evaluations")
    profile = s.get("context_profile", "legacy")
    if profile not in ("legacy", "local-16g", "local-64g"):
        raise LocalError("Unknown session.context_profile.")
    contexts = (4096, 8192, 16384, 32768, 49152, 65536) if profile == "local-64g" else (4096, 8192)
    if type(s.get("context_tokens")) is not int or s["context_tokens"] not in contexts:
        raise LocalError("Context size is not allowed by the explicit context profile.")
    integer(s.get("output_tokens"), "session.output_tokens", 64, 16384 if profile == "local-64g" else 2048)
    integer(s.get("token_margin"), "session.token_margin", 64, 512)
    for k in ("request_timeout_seconds", "startup_timeout_seconds"):
        number(s.get(k), "session."+k, 10, 3600)
    boolean(s.get("auto_probe"), "session.auto_probe")
    boolean(d.get("auto_start"), "dashboard.auto_start")
    number(d.get("refresh_seconds"), "dashboard.refresh_seconds", 0.2, 10)
    number(c.get("timeout_seconds"), "claude.timeout_seconds", 10, 3600)
    integer(c.get("max_turns"), "claude.max_turns", 1, 60)
    if "read_max_tokens" in c and (type(c["read_max_tokens"]) is not int or c["read_max_tokens"] <= 0):
        raise LocalError("claude.read_max_tokens must be a positive integer when configured.")
    tools = c.get("tools")
    if not isinstance(tools, list) or not tools or len(tools)!=len(set(tools)) or not set(tools)<= {"Read","Edit","Write","Glob","Grep"}:
        raise LocalError("Claude tools must be a unique nonempty subset of Read,Edit,Write,Glob,Grep.")
    if ev.get("remote") != "https://github.com/popoloni/local-coding-agent-evals.git":
        raise LocalError("Evaluation source must remain the reviewed popoloni fork.")
    if not isinstance(ev.get("ref"), str) or not re.fullmatch(r"[A-Za-z0-9_./-]+", ev["ref"]) or ev["ref"].startswith("-") or ".." in ev["ref"]:
        raise LocalError("Invalid evaluation revision.")
    words = ev.get("speed_words")
    if not isinstance(words, list) or not 1 <= len(words) <= 10:
        raise LocalError("evaluations.speed_words needs 1..10 sizes.")
    for n in words: integer(n, "speed_words", 1, 2048)
    for k in ("speed_output_tokens", "reasoning_output_tokens"):
        integer(ev.get(k), "evaluations."+k, 32, s["output_tokens"])
    number(ev.get("verifier_timeout_seconds"), "evaluations.verifier_timeout_seconds", 10, 600)
    direct = copy.deepcopy(raw.get("direct", {}))
    if direct:
        known(direct, {"enabled", "task", "attempts_per_stage", "region_max_bytes", "artifact_max_bytes", "browser_timeout_seconds", "run_timeout_seconds", "temperature", "native_rss_limit_gib", "min_available_gib", "max_swap_growth_gib"}, "direct")
        boolean(direct.get("enabled"), "direct.enabled")
        if direct.get("task") != "pacman-mvp-v1": raise LocalError("The reviewed direct task is pacman-mvp-v1.")
        integer(direct.get("attempts_per_stage"), "direct.attempts_per_stage", 1, 2)
        integer(direct.get("region_max_bytes"), "direct.region_max_bytes", 1024, 8192)
        integer(direct.get("artifact_max_bytes"), "direct.artifact_max_bytes", 8192, 65536)
        number(direct.get("browser_timeout_seconds"), "direct.browser_timeout_seconds", 10, 120)
        number(direct.get("run_timeout_seconds"), "direct.run_timeout_seconds", 120, 7200)
        number(direct.get("temperature"), "direct.temperature", 0, 1)
        number(direct.get("native_rss_limit_gib"), "direct.native_rss_limit_gib", 4, 12)
        number(direct.get("min_available_gib"), "direct.min_available_gib", 1, 8)
        number(direct.get("max_swap_growth_gib"), "direct.max_swap_growth_gib", 0, 1)
    cfg = copy.deepcopy(raw)
    cfg["direct"] = direct
    cfg.update(s)
    cfg["backend_port"] = integer(raw.get("inference_port"), "inference_port", 1024, 65535)
    cfg["gateway_port"] = integer(raw.get("gateway_port"), "gateway_port", 1024, 65535)
    if cfg["gateway_port"] == cfg["backend_port"]: raise LocalError("Ports must differ.")
    cfg["state_dir"] = local(s.get("state_dir"), "session.state_dir")
    cfg["log_dir"] = local(raw.get("log_dir"), "log_dir")
    cfg["dev_root"] = local(raw.get("dev_root"), "dev_root")
    cfg["eval_repo"] = local(ev.get("repo"), "evaluations.repo")
    cfg["eval_remote"] = ev["remote"]
    cfg["eval_ref"] = ev["ref"]
    if raw.get("legacy_runtime_python"):
        cfg["legacy_runtime_python"] = local(raw["legacy_runtime_python"], "legacy_runtime_python", resolve=False)
    else:
        cfg["legacy_runtime_python"] = None
    cfg["claude_timeout_seconds"] = c["timeout_seconds"]
    cfg["claude_max_turns"] = c["max_turns"]
    cfg["claude_tools"] = tools
    cfg["claude_compaction"] = c.get("compaction", "auto")
    if "read_max_tokens" in c:
        cfg["claude_read_max_tokens"] = c["read_max_tokens"]
    from .workflows.config import normalize_model, normalize_workflow
    for name, model in cfg["models"].items():
        normalize_model(name, model, raw, cfg, local, known, number, integer)
    selected = cfg["models"][cfg["active_model"]]
    if selected["type"] == "omlx":
        from urllib.parse import urlsplit
        cfg["backend_port"] = urlsplit(selected["base_url"]).port or 80
        if cfg["backend_port"] == cfg["gateway_port"]:
            raise LocalError("oMLX and Kowalski gateway ports must differ.")
    normalize_workflow(raw, cfg, path, local, known, number, integer, boolean)
    if cfg['workflow']['startup'] == 'loop' and not cfg['auto_probe']:
        raise LocalError('Automatic loop startup requires session.auto_probe=true; the loop starts only after the startup probe succeeds.')
    from .context_budget import validate_context_policy
    validate_context_policy(cfg)
    from .profiles import validate_profiles, active_profile
    validate_profiles(raw, path)
    cfg['_active_profile'] = active_profile(raw)
    cfg["_path"] = str(path)
    cfg["config_path"] = str(path)
    cfg["_config_sha256"] = digest(raw)
    return cfg


def load_config(path=None):
    path, raw = read_raw(path)
    return normalize(raw, path)


def write_config(path, raw, *, exclusive=False):
    path = config_path(path)
    normalize(raw, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if exclusive:
        with path.open("x", encoding="utf-8") as f: json.dump(raw,f,indent=2); f.write("\n")
        return
    fd, temp = tempfile.mkstemp(prefix=".config-", dir=path.parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as f:
            json.dump(raw,f,indent=2);f.write("\n");f.flush();os.fsync(f.fileno())
        os.replace(temp,path)
    finally:
        if os.path.exists(temp): os.unlink(temp)


def select_model(path, name, *, accept_code=False):
    with configuration_lock(path):
        path, raw = read_raw(path)
        cfg = normalize(raw,path)
        from .profiles import KEY, snapshot, prepare_snapshot, active_profile, _commit
        proposed = snapshot(raw)
        label = active_profile(raw)
        store = raw.get(KEY, {})
        profiles = store.get('profiles', {})
        if name != raw['active_model']:
            label = None
            matches = [key for key, value in profiles.items() if value['active_model'] == name]
            if len(matches) > 1:
                raise LocalError('Several full profiles select this model. Use llmstack profile use <name> to choose explicitly.')
            if matches:
                label = matches[0]
                proposed = copy.deepcopy(profiles[label])
            else:
                previous = store.get('previous')
                if previous and previous['snapshot']['active_model'] == name:
                    proposed = copy.deepcopy(previous['snapshot'])
                    if profiles.get(previous['profile']) == proposed:
                        label = previous['profile']
                else:
                    if name not in cfg['models']:
                        raise LocalError('Choose a model present in llmstack_config.json or in one saved full profile.')
                    if 'omlx' in (cfg['models'][raw['active_model']]['type'], cfg['models'][name]['type']):
                        raise LocalError('Switching to or from oMLX needs a complete saved profile. Use llmstack profile use or profile back; model-only switching would retain incompatible global settings.')
                    proposed['active_model'] = name
        selected_cfg = normalize(proposed, path)
        if accept_code:
            if selected_cfg["models"][name]["type"] != "mlx_packed": raise LocalError("Custom-code approval is only for packed Bonsai.")
            custom = Path(selected_cfg["models"][name]["target"]) / "ternel_packed_model.py"
            if not custom.is_file() or custom.is_symlink(): raise LocalError("Cannot approve missing or symlinked checkpoint code.")
            proposed["models"][name]["checkpoint_code_sha256"] = sha256(custom)
            label = None  # approval changes the saved snapshot, never rewrite it implicitly
        changed = prepare_snapshot(raw, proposed, active_profile=label)
        _commit(path, raw, changed, apply=True, action='model-use')
    return load_config(path)



def inspect_legacy_runtime(path=None, runtime_python=None):
    """Inspect one existing legacy Kowalski virtualenv without modifying config."""
    import subprocess
    path=config_path(path)
    candidate=Path(runtime_python or "").expanduser()
    if not candidate.is_absolute(): candidate=(path.parent/candidate).absolute()
    report={"runtime_python":str(candidate),"python":candidate.is_file(),"dflash":False,"turboquant":False,"mlx":False}
    if not candidate.is_file():
        report["passed"]=False;report["error"]="Python executable not found.";return report
    report["dflash"]=(candidate.parent/"dflash").is_file()
    report["turboquant"]=(candidate.parent/"turboquant-serve").is_file()
    try:
        r=subprocess.run([str(candidate),"-I","-c","import mlx_lm"],capture_output=True,text=True,timeout=20)
        report["mlx"]=r.returncode==0
        if r.returncode: report["mlx_error"]=(r.stderr or r.stdout)[-800:]
    except (OSError,subprocess.SubprocessError) as e:
        report["mlx_error"]=str(e)
    report["passed"]=bool(report["dflash"] and report["turboquant"] and report["mlx"])
    report["capabilities"]={"dflash":report["dflash"],"turboquant":report["turboquant"],"mlx":report["mlx"]}
    return report


def bind_legacy_runtime(path=None, runtime_python=None, *, apply=False):
    """Bind the restored catalog to an existing legacy virtualenv without editing model specs."""
    path=config_path(path)
    with configuration_lock(path):
        _,raw=read_raw(path)
        report=inspect_legacy_runtime(path,runtime_python)
        if not report.get("passed"):
            raise LocalError("Legacy runtime is incomplete: "+json.dumps(report.get("capabilities",{}),sort_keys=True)+". No package was installed.")
        report["configuration"]=str(path);report["applied"]=bool(apply)
        report["catalog_unchanged"]=True
        if apply:
            from .profiles import snapshot, prepare_snapshot, _commit
            proposed = snapshot(raw)
            proposed["legacy_runtime_python"] = report["runtime_python"]
            _commit(path, raw, prepare_snapshot(raw, proposed), apply=True, action='bind-legacy-runtime')
        return report

def restore_official_models(path=None, *, apply=False, replace_conflicts=False):
    """Compare/merge the verified July-2026 catalog into the common config.

    Existing non-catalog models (including the two 16-GiB candidates) are
    preserved. Conflicting aliases are never overwritten unless explicitly
    requested.
    """
    path=config_path(path)
    with configuration_lock(path):
        _,raw=read_raw(path)
        original = copy.deepcopy(raw)
        catalog=official_models()
        models=raw.setdefault('models',{})
        added=[];identical=[];conflicts=[];replaced=[]
        for name,spec in catalog.items():
            if name not in models:
                added.append(name)
                if apply:models[name]=copy.deepcopy(spec)
            elif models[name]==spec:
                identical.append(name)
            else:
                conflicts.append(name)
                if apply and replace_conflicts:
                    models[name]=copy.deepcopy(spec);replaced.append(name)
        if apply:
            # Validate the complete result before replacing the user's file.
            from .profiles import prepare_snapshot, _commit
            _commit(path, original, prepare_snapshot(original, raw), apply=True, action='restore-official-models')
        return {
            'configuration':str(path),
            'catalog_models':list(catalog),
            'added':added,
            'identical':identical,
            'conflicts':conflicts,
            'replaced':replaced,
            'applied':bool(apply),
            'replace_conflicts':bool(replace_conflicts),
            'preserved_non_catalog':[k for k in models if k not in catalog],
        }
