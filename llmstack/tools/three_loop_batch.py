"""Generic front end of the three-loop batch runner: describe a batch once, then init / start / resume / status / doctor / discover / docker.

A batch file (JSON, see docs in LOCAL-THREE-LOOP_README.md) names the runs root, the project (any threeloop.json project) or the
Spark validation profile, where the jobs execute (a Docker container or this machine's venv) and the local model. This tool turns it
into the plan that llmstack.tools.run_three_loop_validation freezes and runs. It never edits a candidate and never stops or
restarts oMLX; it only reads, writes plans and starts the worker.

    python -m llmstack.tools.three_loop_batch start BATCH.json [--resume-from BATCH] [options]
"""
from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys

from llmstack.m4.common import LocalError, write_json

REPO = Path(__file__).resolve().parents[2]
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,60}")
LABEL = re.compile(r"[a-z0-9][a-z0-9-]{0,30}")

RECORDER = """#!/bin/zsh
# Journals the exact command, then runs it (used by the three-loop batch runner).
set -eu
if (( $# != 1 )); then
  print -u2 'Usage: record-command.sh "exact shell command"'
  exit 2
fi
log_dir=${0:A:h}
zmodload zsh/system
: >> "$log_dir/COMMANDS.lock"
zsystem flock -f journal_lock "$log_dir/COMMANDS.lock"
{
  printf '\\n# UTC %s | cwd: %s\\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$PWD"
  printf '%s\\n' "$1"
} >> "$log_dir/COMMANDS.txt"
zsystem flock -u "$journal_lock"
/bin/zsh -c "$1"
"""

# Recommended options; a batch file's "options" and the command-line flags override them, in that order.
OPTION_DEFAULTS = {
    "max_rounds": 3, "round_seed": "best_checkpoint", "l3_carry": True, "read_lines": 40, "debt": True,
    "engine_options": {"attempt_digest": True, "symbol_index": True, "learn_from_failures": True, "noop_limit": 3,
                       "rotate_work_items": True, "tool_aware_lessons": True},
}
SAMPLING = {"temp": 0.7, "top_p": 0.95, "top_k": 20, "min_p": 0.0, "presence_penalty": 0.0, "repeat_penalty": 1.0,
            "frequency_penalty": 0.0}
RESOURCES = {"enabled": True, "target_ram_gib": 64, "os_reserve_gib": 8, "native_limit_gib": 50, "mlx_memory_gib": 46,
             "mlx_cache_mib": 512, "poll_seconds": 0.25, "max_swap_growth_gib": 1, "min_host_available_gib": 4,
             "native_limit_tolerance_percent": 10}
TOP = {"root", "profile", "project", "execution", "python", "name_prefix", "model", "headroom", "resources", "options"}
MODEL = {"label", "api_model", "target", "tokenizer_path", "api_key_file", "base_url", "text_only", "sampling", "thinking",
         "thinking_budget_tokens", "context_tokens", "output_tokens", "max_turns", "source", "description"}


# ---- the batch file --------------------------------------------------------------------------------------------------------------

def load_batch(path) -> dict:
    path = Path(path)
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        raise LocalError(f"Cannot read the batch file {path}: {error}") from None
    return validate_batch(raw, base=path.parent)


def slug(text, limit) -> str:
    return re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9-]+", "-", str(text).lower())).strip("-")[:limit].strip("-")


def absolute(value, what, *, base: Path, must_exist=False) -> str:
    if not isinstance(value, str) or not value:
        raise LocalError(f"{what} must be a path.")
    path = Path(value).expanduser()
    path = path if path.is_absolute() else (base / path)
    path = Path(os.path.abspath(path))
    if must_exist and not path.exists():
        raise LocalError(f"{what} does not exist: {path}")
    return str(path)


def validate_batch(raw, *, base: Path) -> dict:
    if not isinstance(raw, dict):
        raise LocalError("The batch file must be a JSON object.")
    raw = {key: value for key, value in raw.items() if not key.startswith("_")}  # "_note" style comments are ignored
    if set(raw) - TOP:
        raise LocalError("Unknown key in the batch file; allowed: " + ", ".join(sorted(TOP)) + ".")
    cfg = copy.deepcopy(raw)
    cfg["root"] = absolute(cfg.get("root"), "root", base=base)
    cfg["profile"] = cfg.get("profile", "project")
    if cfg["profile"] not in ("project", "spark"):
        raise LocalError("profile must be project (any threeloop.json project) or spark (the Wordfreq + Spark Run 2D validation).")
    if cfg["profile"] == "project":
        cfg["project"] = absolute(cfg.get("project"), "project (the project's threeloop.json)", base=base, must_exist=True)
        if Path(cfg["project"]).is_dir():
            cfg["project"] = str(Path(cfg["project"]) / "threeloop.json")
        if not Path(cfg["project"]).is_file():
            raise LocalError(f"project must be a threeloop.json file or its folder: {cfg['project']}")
    elif "project" in cfg:
        raise LocalError("project belongs to the project profile; the spark profile uses the examples in this repository.")
    execution = cfg.setdefault("execution", {"backend": "local"})
    if (not isinstance(execution, dict) or execution.get("backend") not in ("local", "docker")
            or set(execution) - {"backend", "container", "container_python", "env"}):
        raise LocalError("execution must be {backend: local|docker, container?, container_python?, env?}.")
    if execution["backend"] == "docker" and not (isinstance(execution.get("container"), str) and execution["container"]):
        raise LocalError("execution.container (the name of a running container) is required for the docker backend.")
    if cfg["profile"] == "spark" and execution["backend"] != "docker":
        raise LocalError("The spark profile runs in its Docker container (execution.backend: docker).")
    default_python = REPO / "env/bin/python"
    cfg["python"] = absolute(cfg.get("python", str(default_python if default_python.exists() else sys.executable)), "python", base=base)
    model = cfg.get("model")
    model = {key: value for key, value in model.items() if not key.startswith("_")} if isinstance(model, dict) else model
    if not isinstance(model, dict) or set(model) - MODEL:
        raise LocalError("model must be an object; allowed keys: " + ", ".join(sorted(MODEL)) + ".")
    model = cfg["model"] = {key: value for key, value in model.items() if not key.startswith("_")}
    for key in ("api_model", "target", "api_key_file"):
        if not isinstance(model.get(key), str) or not model[key]:
            raise LocalError(f"model.{key} is required (run `three_loop_batch discover` to print a ready model block).")
    model["label"] = model.get("label") or slug(model["api_model"], 31) or "model"
    if not LABEL.fullmatch(model["label"]):
        raise LocalError("model.label is lowercase letters, digits and hyphens, at most 31 characters.")
    for key in ("target", "tokenizer_path", "api_key_file"):
        if model.get(key) is not None:
            model[key] = absolute(model[key], f"model.{key}", base=base)
    model.setdefault("thinking", "on")
    if model["thinking"] not in ("on", "off"):
        raise LocalError("model.thinking must be on or off.")
    model.setdefault("thinking_budget_tokens", 4096 if model["thinking"] == "on" else 0)
    model.setdefault("context_tokens", 65536)
    model.setdefault("output_tokens", 8192)
    model.setdefault("max_turns", 20)
    if not isinstance(cfg.get("options", {}), dict):
        raise LocalError("options must be an object.")
    cfg.setdefault("options", {})
    cfg["name_prefix"] = cfg.get("name_prefix") or (Path(cfg["project"]).parent.name if cfg["profile"] == "project" else model["label"])
    cfg["name_prefix"] = slug(cfg["name_prefix"], 40) or "batch"
    return cfg


# ---- the plan ----------------------------------------------------------------------------------------------------------------------

def model_profiles(cfg) -> dict:
    """{label, config, host_model}: the controller-side managed config and the host-side oMLX profile for the batch's model."""
    from llmstack.managed_config import default_config
    model, backend = cfg["model"], cfg["execution"]["backend"]
    sampling = {**SAMPLING, **(model.get("sampling") or {})}
    host = {"type": "omlx", "ownership": "external", "base_url": model.get("base_url", "http://127.0.0.1:8000/v1"),
            "api_model": model["api_model"], "target": model["target"], "tokenizer_path": model.get("tokenizer_path", model["target"]),
            "auth": "bearer", "api_key_file": model["api_key_file"], "token_count_contract": "tokenize-v1",
            "text_only": bool(model.get("text_only", False)), **sampling}
    if cfg["profile"] == "spark" and model["label"] == "qwen4":
        host["visual_profile"] = {"revision": "qwen4-installed-current-v1", "model_id": model["api_model"]}
    host.update(thinking_mode=model["thinking"], thinking_budget_tokens=model["thinking_budget_tokens"])
    entry = {key: value for key, value in host.items() if key not in ("thinking_mode", "thinking_budget_tokens", "visual_profile")}
    entry.update(source=model.get("source", model["api_model"]), description=model.get("description", "Local oMLX model for a three-loop batch."))
    if backend == "docker":
        entry.update(transport="host-relay-v1", base_url="http://host.docker.internal:8766/v1", api_key_file="/run/secrets/relay.key")
    resources = {**RESOURCES, **(cfg.get("resources") or {})}
    config = default_config()
    config.update(active_model=model["label"], thinking_mode=model["thinking"], thinking_budget_tokens=model["thinking_budget_tokens"],
                  models={model["label"]: entry}, resources=resources, workflow={"startup": "serve", "workspace_approved": True,
                                                       "allow_verification_code": True, "allow_agent_edits": True},
                  headroom=headroom_section(cfg))
    config["session"].update(context_tokens=model["context_tokens"], output_tokens=model["output_tokens"], token_margin=128,
                             request_timeout_seconds=900, startup_timeout_seconds=300, auto_probe=False,
                             context_profile="local-64g" if resources.get("target_ram_gib", 0) >= 48 else "local-16g")
    config["claude"].update(timeout_seconds=1800, max_turns=model["max_turns"], compaction="disabled", read_max_tokens=1500)
    return {"label": model["label"], "config": config, "host_model": host}


def headroom_section(cfg) -> dict:
    value = dict(cfg.get("headroom") or {})
    if not value.get("executable"):
        return {}  # an empty section means no Headroom; the managed config rejects a half-filled one
    return {"enabled": value.get("enabled", True), "executable": value["executable"], "port": value.get("port", 8789),
            "guard_port": value.get("guard_port", 8788), "code_aware": value.get("code_aware", True)}


def merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in over.items():
        out[key] = merge(out[key], value) if isinstance(out.get(key), dict) and isinstance(value, dict) else value
    return out


def build_plan(cfg, name, *, flags=None) -> dict:
    """The plan for one batch. flags: command-line overrides of the batch file's options (None = not given)."""
    if not NAME.fullmatch(name):
        raise LocalError("The batch name is lowercase letters, digits and hyphens, at most 61 characters.")
    options = merge(OPTION_DEFAULTS, cfg["options"])
    options = merge(options, {key: value for key, value in (flags or {}).items() if value is not None})
    root = Path(cfg["root"])
    plan = {"name": name, "root": cfg["root"], "source": str(REPO), "python": cfg["python"], "recorder": str(root / "record-command.sh"),
            "profile": cfg["profile"], "execution": dict(cfg["execution"]), "models": [model_profiles(cfg)]}
    if cfg["execution"]["backend"] == "docker":
        plan["container"] = cfg["execution"]["container"]
    if cfg["profile"] == "project":
        plan["project"] = {"config": cfg["project"]}
    for key in ("max_rounds", "round_seed", "l3_carry", "read_lines", "budget"):
        if key in options:
            plan[key] = options[key]
    if options.get("visual_retries"):
        plan["visual_retries"] = options["visual_retries"]   # 0 is "off" and leaves the plan exactly as before
    if options.get("l3_library"):
        plan["l3_library"] = options["l3_library"]
    if options.get("debt"):
        plan["debt"] = options["debt"]
    if options.get("resume_from"):
        plan["resume_from"] = {"batch": options["resume_from"]}
    if cfg["profile"] == "spark":
        if options.get("reuse_wordfreq"):
            plan["reuse_wordfreq"] = {cfg["model"]["label"]: {"batch": options["reuse_wordfreq"]}}
        if options.get("prompt_aids", True):
            plan["prompt_aids"] = True
    engine = dict(options.get("engine_options") or {})
    if cfg["profile"] == "project":
        spec_ok = embed_spec_fits(cfg["project"])
        engine.setdefault("workspace_map", True)
        if spec_ok:
            engine.setdefault("embed_spec", True)
    if engine:
        plan["engine_options"] = engine
    plan["models"][0]["config"]["claude"]["max_turns"] = options.get("max_turns", cfg["model"]["max_turns"])
    return plan


def embed_spec_fits(project_config: str) -> bool:
    """The specification is put in every prompt only when it is small enough for a local model's window (40,000 bytes)."""
    try:
        raw = json.loads(Path(project_config).read_text())
        spec = Path(project_config).parent / raw.get("spec", "SPEC.md")
        return spec.is_file() and spec.stat().st_size <= 40_000
    except (OSError, ValueError):
        return False


def ensure_layout(cfg) -> None:
    root = Path(cfg["root"])
    for folder in ("work", "fixtures", "state", "plans"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    recorder = root / "record-command.sh"
    if not recorder.exists():
        recorder.write_text(RECORDER)
        recorder.chmod(0o755)
    if cfg["execution"]["backend"] == "docker":
        (root / "work" / "home").mkdir(exist_ok=True)  # HOME of the container user (Claude CLI keeps its state there)
        secret = root / "client-secret"
        secret.mkdir(mode=0o700, exist_ok=True)
        key = secret / "relay.key"
        if not key.exists():
            fd = os.open(key, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w") as stream:
                stream.write(secrets.token_hex(32) + "\n")


def next_name(cfg) -> str:
    taken = {path.name for path in (Path(cfg["root"]) / "work").glob(cfg["name_prefix"] + "-*")}
    number = 1
    while f"{cfg['name_prefix']}-{number:02d}" in taken or (Path(cfg["root"]) / "plans" / f"{cfg['name_prefix']}-{number:02d}.json").exists():
        number += 1
    return f"{cfg['name_prefix']}-{number:02d}"


def write_plan(cfg, plan) -> Path:
    destination = Path(cfg["root"]) / "plans" / f"{plan['name']}.json"
    if (Path(cfg["root"]) / "work" / plan["name"]).exists():
        raise LocalError("That batch already exists; old evidence is never reused or reset. Choose a fresh name.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(plan, stream, indent=2)
        stream.write("\n")
    return destination


def run_worker(plan, plan_path) -> int:
    environment = {**os.environ, "PYTHONPATH": plan["source"], "PYTHONDONTWRITEBYTECODE": "1", "HF_HUB_OFFLINE": "1",
                   "TRANSFORMERS_OFFLINE": "1"}
    manifest = Path(plan["root"]) / "work" / plan["name"] / "manifest.json"
    for action, path in (("prepare", plan_path), ("run", manifest)):
        argv = [plan["python"], "-m", "llmstack.tools.run_three_loop_validation", action, str(path)]
        result = subprocess.run(["/bin/zsh", plan["recorder"], shlex.join(argv)], cwd=plan["root"], env=environment)
        if result.returncode:
            return result.returncode
    return 0


# ---- status ---------------------------------------------------------------------------------------------------------------------------

ADVICE = (
    ("Host relay port 8766 is already occupied", "A relay of an earlier batch still listens on 8766: check its host-state-<job>/relay-state.json "
     "(status idle, no operation) and stop that process, then resume."),
    ("Managed session is unowned, busy, or uncertain", "A native request did not conclude. Stop the orphan relay/session (see `doctor`), restart "
     "oMLX deliberately if its relay state is `uncertain`, then resume from this batch."),
    ("Generation state is uncertain", "Same as above: restart the session deliberately, then resume from this batch."),
    ("Managed server exited during startup", "The execution environment did not start: check Docker (docker ps) or the venv/claude (`doctor`)."),
    ("Docker container", "Start Docker, then the project container (docker start <name>)."),
    ("Native process changed", "oMLX was restarted after `prepare`; start a fresh batch."),
    ("Native settings changed", "oMLX settings changed after `prepare`; start a fresh batch."),
    ("Acceptance inputs do not match", "An evidence mismatch: do not edit frozen folders; start a fresh batch with the current controller."),
    ("Frozen controller or fixture source changed", "A frozen file was modified: never edit work/<batch>/source; start a fresh batch."),
)


def status_text(root: Path, name: str | None) -> str:
    work = root / "work"
    names = [name] if name else sorted((p.parent.name for p in work.glob("*/result.json") if not p.parent.name.startswith("controller-")),
                                       key=lambda n: (work / n / "result.json").stat().st_mtime)[-1:]
    if not names:
        return "No batch found under " + str(work)
    result_path = work / names[0] / "result.json"
    if not result_path.is_file():
        return f"{names[0]}: no result.json yet (prepared but not run, or still starting)."
    data = json.loads(result_path.read_text())
    lines = [f"batch {names[0]}: {data.get('status')}  (controller {data.get('controller_revision')}, settings {data.get('settings')})"]
    last = data.get("last_stage") or {}
    if last:
        lines.append(f"  last job: {Path(last.get('work', '')).name} (stage {last.get('stage')}, round {last.get('round')})")
    if data.get("error"):
        lines.append(f"  error: {data['error']}")
    for model, jobs in (data.get("project_jobs") or {}).items():
        for job in jobs:
            lines.append(f"  [{model}] job {job['round']}: {job['status']} at {job.get('milestone') or '-'} failing {len(job.get('failing') or [])}"
                         + ("  (debt opened)" if job.get("link_opened") else ""))
    for model, outcome in (data.get("project") or {}).items():
        lines.append(f"  [{model}] project: {outcome['status']} ({outcome.get('passed')}/{outcome.get('total')})")
    for model, rows in (data.get("spark") or {}).items():
        lines.append(f"  [{model}] " + ", ".join(f"{row['stage']}:{row['status']}" for row in rows))
    text = " ".join(str(data.get(key) or "") for key in ("error", "reason"))
    for needle, advice in ADVICE:
        if needle in text:
            lines.append("  next: " + advice)
            break
    else:
        if data.get("status") in ("bounded_failure",):
            lines.append("  next: resume from this batch (`start --resume-from " + names[0] + "`), possibly with more rounds or debt enabled.")
        elif data.get("status") in ("completed_with_debt",):
            lines.append("  next: criteria are still open as debt; repay them or accept the result as completed_with_debt.")
    return "\n".join(lines)


# ---- doctor ---------------------------------------------------------------------------------------------------------------------------

def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def omlx_key(model) -> str | None:
    try:
        return Path(model["api_key_file"]).read_text().strip()
    except OSError:
        return None


def check_omlx(cfg) -> tuple[bool, str]:
    import urllib.error
    import urllib.request
    model = cfg["model"]
    base = model.get("base_url", "http://127.0.0.1:8000/v1")
    key = omlx_key(model)
    if key is None:
        return False, f"model.api_key_file is not readable: {model['api_key_file']}"
    try:
        request = urllib.request.Request(base.rstrip("/") + "/models", headers={"Authorization": "Bearer " + key})
        with urllib.request.urlopen(request, timeout=8) as response:
            ids = [item.get("id") for item in json.loads(response.read()).get("data", [])]
    except (OSError, ValueError, urllib.error.URLError) as error:
        return False, f"oMLX is not reachable at {base}: {error}"
    if model["api_model"] not in ids:
        return False, f"oMLX does not list {model['api_model']} (it lists {len(ids)} models)"
    return True, f"oMLX at {base} lists {model['api_model']}"


def batch_processes() -> tuple[list[str], list[str]]:
    """(running batch workers, relay or session processes), described as "pid N: command"."""
    workers, others = [], []
    try:
        import psutil
    except ImportError:
        return workers, others
    for process in psutil.process_iter(["pid", "cmdline"]):
        try:
            command = " ".join(process.info["cmdline"] or [])
        except (psutil.Error, OSError, TypeError):
            continue
        if "record-command.sh" in command or not command:
            continue  # the zsh journal wrappers duplicate the process they start
        label = f"pid {process.info['pid']}: {command[:140]}"
        if "llmstack.tools.run_three_loop_validation" in command and " _worker " in command:
            workers.append(label)
        elif "llmstack.omlx_host" in command or "-m llmstack serve" in command or "-m llmstack loop" in command:
            others.append(label)
    return workers, others


MIN_CLAUDE = (2, 1, 332)  # the verified client: the configured Read limits (llmstack/m4/claude.py) refuse anything older


def claude_verdict(where: str, text: str) -> tuple[bool, str]:
    found = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    if not found or tuple(map(int, found.groups())) < MIN_CLAUDE:
        return False, (f"{where} is {found.group(0) if found else 'of unknown version'}; the loop needs >= 2.1.332 "
                       "(local backend: install it in a private folder and put it first in execution.env.PATH, see the guide; "
                       "docker backend: rebuild or update the image)")
    return True, f"{where} ({found.group(0)})"


def container_claude_version(container: str) -> str:
    out = subprocess.run(["docker", "exec", container, "claude", "--version"], capture_output=True, text=True, timeout=60)
    return out.stdout + out.stderr


def check_claude(cfg) -> tuple[bool, str]:
    """The `claude` the jobs will find: on the PATH given in execution.env if any, else on this one; it must be recent enough."""
    path = (cfg["execution"].get("env") or {}).get("PATH")
    claude = shutil.which("claude", path=path)
    if not claude:
        return False, "install Claude Code >= 2.1.332 (see INSTALL.md)"
    out = subprocess.run([claude, "--version"], capture_output=True, text=True, timeout=30, env={**os.environ, **({"PATH": path} if path else {})})
    return claude_verdict(claude, out.stdout + out.stderr)


def doctor(cfg) -> list[tuple[str, bool | None, str]]:
    """(check, ok, detail); ok None means informational."""
    rows: list[tuple[str, bool | None, str]] = []
    backend = cfg["execution"]["backend"]
    python = Path(cfg["python"])
    rows.append(("python", python.exists(), f"{python}"))
    if python.exists():
        probe = subprocess.run([str(python), "-c", "import llmstack, psutil, rich; print('ok')"], capture_output=True, text=True,
                               env={**os.environ, "PYTHONPATH": str(REPO)})
        rows.append(("python packages (llmstack, psutil, rich)", probe.returncode == 0, probe.stderr.strip()[-200:] or "importable"))
    if backend == "local":
        rows.append(("claude CLI on PATH", *check_claude(cfg)))
    else:
        container = cfg["execution"]["container"]
        inspect = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", container], capture_output=True, text=True) \
            if shutil.which("docker") else None
        rows.append(("docker container running", bool(inspect and inspect.stdout.strip() == "true"),
                     container if inspect else "docker is not installed or not running"))
        if inspect and inspect.stdout.strip() == "true":
            tools = subprocess.run(["docker", "exec", container, "sh", "-c", "which python claude node; python --version"],
                                   capture_output=True, text=True)
            has_both = "claude" in tools.stdout and "python" in tools.stdout
            rows.append(("container has python and claude", has_both, tools.stdout.strip().replace("\n", " | ")))
            if has_both:
                rows.append(("claude in the container", *claude_verdict("the container's claude", container_claude_version(container))))
        rows.append(("relay port 8766 free", port_free(8766), "a listener here is an orphan relay of an earlier batch"))
    ok, detail = check_omlx(cfg)
    rows.append(("oMLX", ok, detail))
    target = Path(cfg["model"]["target"])
    rows.append(("model assets", target.exists(), str(target)))
    for port, what in ((8790, "gateway"), (8787, "inference")):
        rows.append((f"port {port} free ({what})", port_free(port), "another Kowalski session may be using it"))
    if cfg["profile"] == "project":
        project = Path(cfg["project"])
        try:
            from llmstack.three_loop.reference import config as project_config
            from llmstack.three_loop.reference import spec as project_spec
            loaded = project_config.load(project)
            milestones = project_spec.load(loaded)
            rows.append(("project config and SPEC", True, f"{len(milestones)} milestones: "
                         + ", ".join(f"{m.id} ({len(m.criteria)} criteria)" for m in milestones)))
            tests = loaded.tests
            rows.append(("hidden tests folder", tests.is_dir(), str(tests)))
            if any("node" in str(part) for part in loaded["verify"]["command"]) and backend == "local":
                rows.append(("node for the verifier", shutil.which("node") is not None, shutil.which("node") or "node is not on PATH"))
        except (ValueError, OSError) as error:
            rows.append(("project config and SPEC", False, str(error)))
    workers, others = batch_processes()
    rows.append(("another batch is running", not workers, "none" if not workers else "; ".join(workers) + "  (wait for it: two batches cannot share oMLX)"))
    rows.append(("orphan relay/session processes", None if not others else (False if not workers else None),
                 "none" if not others else "; ".join(others) + ("  (they belong to the running batch)" if workers
                                                                else "  (no batch is running: stop them deliberately before a new batch)")))
    return rows


def print_doctor(rows) -> int:
    failed = 0
    for check, ok, detail in rows:
        mark = "info" if ok is None else ("ok  " if ok else "FAIL")
        failed += ok is False
        print(f"[{mark}] {check}: {detail}")
    return 1 if failed else 0


# ---- discover and docker ---------------------------------------------------------------------------------------------------------------

def discover(args) -> int:
    """Print a ready `model` block for an installed oMLX model (reads ~/.omlx/settings.json; writes a key file only with --write-key)."""
    import urllib.error
    import urllib.request
    settings = Path.home() / ".omlx/settings.json"
    key = os.environ.get("OMLX_API_KEY")
    if key is None and settings.is_file():
        try:
            key = json.loads(settings.read_text())["auth"]["api_key"]
        except (OSError, ValueError, KeyError):
            key = None
    if not key:
        raise LocalError("No oMLX API key: set OMLX_API_KEY or configure ~/.omlx/settings.json (auth.api_key).")
    base = args.url.rstrip("/")
    try:
        request = urllib.request.Request(base + "/models", headers={"Authorization": "Bearer " + key})
        with urllib.request.urlopen(request, timeout=10) as response:
            ids = [item["id"] for item in json.loads(response.read())["data"]]
    except (OSError, ValueError, KeyError, urllib.error.URLError) as error:
        raise LocalError(f"oMLX is not reachable at {base}: {error}") from None
    chosen = args.model or (ids[0] if len(ids) == 1 else None)
    if chosen is None:
        print("oMLX lists these models; rerun with --model ID:\n  " + "\n  ".join(ids))
        return 0
    if chosen not in ids:
        raise LocalError(f"{chosen} is not listed by oMLX.")
    snapshots = sorted((Path.home() / ".cache/huggingface/hub" / f"models--{chosen}").glob("snapshots/*"))
    key_file = Path(args.key_file).expanduser().absolute()
    if args.write_key:
        key_file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(key_file, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(key + "\n")
    block = {"api_model": chosen, "target": str(snapshots[-1]) if snapshots else "<path of the model snapshot>",
             "api_key_file": str(key_file), "base_url": base,
             "label": slug(chosen, 31)}
    print(json.dumps({"model": block}, indent=2))
    if not args.write_key:
        print(f"# the key file {key_file} was not written; add --write-key to create it (mode 600) from the oMLX settings", file=sys.stderr)
    if not snapshots:
        print("# no Hugging Face snapshot was found for this id; set model.target by hand", file=sys.stderr)
    return 0


def docker_commands(cfg, image: str) -> dict:
    root = Path(cfg["root"])
    container = cfg["execution"].get("container", "three-loop")
    uid, gid = os.getuid(), os.getgid()
    build = ["docker", "build", "-f", str(REPO / "docker/three-loop/Dockerfile"), "--build-arg", f"UID={uid}", "--build-arg", f"GID={gid}",
             "-t", image, str(REPO / "docker/three-loop")]
    run = ["docker", "run", "-d", "--name", container, "--user", f"{uid}:{gid}", "--cap-drop", "ALL", "--memory", "4g",
           "--add-host", "host.docker.internal:host-gateway", "-v", f"{root / 'work'}:/work", "-v", f"{root / 'fixtures'}:/fixtures",
           "-v", f"{root / 'state'}:/state", "-v", f"{root / 'client-secret'}:/run/secrets:ro", "-e", "HOME=/work/home", image]
    return {"build": build, "run": run}


# ---- command line --------------------------------------------------------------------------------------------------------------------------

def add_option_flags(parser, resume=True):
    parser.add_argument("--name", help="Batch name (default: <prefix>-NN, the next unused)")
    if resume:
        parser.add_argument("--resume-from", metavar="BATCH", help="Continue an earlier batch: re-verify what it accepted and restart from its best checkpoint")
    parser.add_argument("--max-rounds", type=int, choices=range(1, 6), metavar="1-5")
    parser.add_argument("--round-seed", choices=("best_checkpoint", "predecessor", "best", "fresh"))
    parser.add_argument("--l3-carry", choices=("on", "off"))
    parser.add_argument("--l3-library", metavar="DIR")
    parser.add_argument("--read-lines", type=int, choices=range(10, 401), metavar="10-400")
    parser.add_argument("--max-turns", type=int, choices=range(1, 61), metavar="1-60")
    parser.add_argument("--debt", choices=("on", "off"))
    parser.add_argument("--debt-max-per-stage", type=int, choices=range(1, 6), metavar="1-5")
    parser.add_argument("--debt-max-total", type=int, choices=range(1, 11), metavar="1-10")
    parser.add_argument("--debt-min-stage", metavar="MILESTONE")
    parser.add_argument("--debt-allow-class", action="append", choices=("quality", "real-play"), metavar="CLASS",
                        help="2.17: also let criteria of this class become technical debt (quality or real-play; repeatable)")
    parser.add_argument("--reuse-wordfreq", metavar="BATCH", help="spark profile: reuse an accepted Wordfreq run")
    parser.add_argument("--visual-retries", type=int, choices=range(0, 4), metavar="0-3",
                        help="spark profile: extra attempts per screenshot when the visual reviewer's complete reply is not a valid verdict "
                             "(0 = none; every malformed reply is recorded either way)")
    for flag in ("attempt-digest", "symbol-index", "learn-from-failures", "rotate-work-items", "tool-aware-lessons", "embed-workspace",
                 "workspace-map", "embed-spec"):
        parser.add_argument("--" + flag, choices=("on", "off"))
    parser.add_argument("--noop-limit", type=int, choices=range(1, 10), metavar="1-9")
    parser.add_argument("--explore-after", type=int, choices=range(2, 10), metavar="2-9",
                        help="after this many attempts in a row without improvement, one candidate that gains at least as many criteria "
                             "as it loses (within the current milestone) becomes the new base; default off")
    parser.add_argument("--embed-workspace-max-chars", type=int, choices=range(20000, 150001), metavar="20000-150000")
    parser.add_argument("--prompt-aids", choices=("on", "off"), help="spark profile only")


def flags_from(args) -> dict:
    flags: dict = {}
    on = lambda value: None if value is None else value == "on"
    simple = {"max_rounds": args.max_rounds, "round_seed": args.round_seed, "read_lines": args.read_lines, "max_turns": args.max_turns,
              "resume_from": args.resume_from, "reuse_wordfreq": args.reuse_wordfreq, "l3_library": args.l3_library,
              "l3_carry": on(args.l3_carry), "prompt_aids": on(args.prompt_aids), "visual_retries": args.visual_retries}
    flags.update({key: value for key, value in simple.items() if value is not None})
    if args.debt == "off":
        flags["debt"] = False
    elif args.debt == "on" or args.debt_max_per_stage or args.debt_max_total or args.debt_min_stage or args.debt_allow_class:
        overrides = {key: value for key, value in (("max_per_stage", args.debt_max_per_stage), ("max_total", args.debt_max_total),
                                                   ("min_stage", args.debt_min_stage), ("allow_classes", args.debt_allow_class)) if value}
        flags["debt"] = overrides or True
    engine = {key: on(getattr(args, key)) for key in ("attempt_digest", "symbol_index", "learn_from_failures", "rotate_work_items",
                                                      "tool_aware_lessons", "embed_workspace", "workspace_map", "embed_spec")}
    engine.update(noop_limit=args.noop_limit, embed_workspace_max_chars=args.embed_workspace_max_chars, explore_after=args.explore_after)
    engine = {key: value for key, value in engine.items() if value is not None}
    if engine:
        flags["engine_options"] = engine
    return flags


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="three_loop_batch", description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (("init", "write the plan for a new batch, without running anything"),
                            ("start", "write the plan, freeze the batch and run it (waits for the worker)")):
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("batch_file", type=Path)
        add_option_flags(sub)
    sub = commands.add_parser("resume", help="start a new batch that continues an earlier one (same as start --resume-from)")
    sub.add_argument("batch_file", type=Path)
    sub.add_argument("--from", dest="resume_from", metavar="BATCH", required=True)
    add_option_flags(sub, resume=False)
    sub = commands.add_parser("status", help="summarize a batch (default: the most recent) and suggest the next step")
    sub.add_argument("batch_file", type=Path)
    sub.add_argument("--name")
    sub = commands.add_parser("doctor", help="read-only checks of the environment, the model server, the project and leftovers")
    sub.add_argument("batch_file", type=Path)
    sub = commands.add_parser("discover", help="print a ready `model` block for an installed oMLX model")
    sub.add_argument("--url", default="http://127.0.0.1:8000/v1")
    sub.add_argument("--model")
    sub.add_argument("--key-file", default="~/.config/three-loop/omlx.key")
    sub.add_argument("--write-key", action="store_true")
    sub = commands.add_parser("docker", help="print (or with --apply run) the commands that build and start the batch container")
    sub.add_argument("batch_file", type=Path)
    sub.add_argument("--image", default="three-loop:local")
    sub.add_argument("--apply", choices=("build", "run"))
    args = parser.parse_args(argv)
    caller = os.environ.get("THREE_LOOP_CALLER_DIR")  # set by bin/three_loop_batch.bash, which starts from the repository root
    if caller and Path(caller).is_dir():
        os.chdir(caller)
    try:
        if args.command == "discover":
            return discover(args)
        cfg = load_batch(args.batch_file)
        if args.command == "status":
            print(status_text(Path(cfg["root"]), args.name))
            return 0
        if args.command == "doctor":
            return print_doctor(doctor(cfg))
        if args.command == "docker":
            if cfg["execution"]["backend"] != "docker":
                raise LocalError("This batch file uses the local backend; no container is needed.")
            commands_ = docker_commands(cfg, args.image)
            if args.apply:
                return subprocess.run(commands_[args.apply]).returncode
            for label in ("build", "run"):
                print(f"# {label}\n{shlex.join(commands_[label])}\n")
            return 0
        if args.command in ("start", "resume"):
            workers, _ = batch_processes()
            if workers:
                raise LocalError("A batch worker is already running (" + workers[0] + "). Two batches cannot share the model server: wait for it to finish.")
        ensure_layout(cfg)
        if args.command == "resume":
            args.command = "start"
        flags = flags_from(args)
        plan = build_plan(cfg, args.name or next_name(cfg), flags=flags)
        path = write_plan(cfg, plan)
        print(json.dumps({"plan": str(path), "name": plan["name"], "native_calls": 0}))
        return 0 if args.command == "init" else run_worker(plan, path)
    except LocalError as error:
        print(f"three_loop_batch: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
