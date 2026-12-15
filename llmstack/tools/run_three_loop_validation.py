"""Frozen, serial local validation: both Wordfreq runs, then Spark M1 through M6.

The public run command forks one worker and waits for it. The worker owns every
bounded three-loop invocation and stage promotion. It never edits a candidate,
changes native settings, retries a failed command, or restarts external oMLX.
"""
from __future__ import annotations

import argparse
import ast
import copy
import fcntl
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time

from llmstack.m4.common import LocalError, write_json
from llmstack.managed_state import CONTROLLER_REVISION
from llmstack.three_loop.l3_library import L3Library
from llmstack.three_loop import debt as debt_policy
from llmstack.three_loop import run_metrics

REVISION = "local-three-loop-validation-v1"
IGNORE = {"__pycache__", ".pytest_cache", ".git", "node_modules"}
STAGES = tuple(f"M{i}" for i in range(1, 7))
PROFILES = ("spark", "project")
PROJECT_STAGE = "project"  # the single stage of the project profile: one job covers every milestone of the project
BACKENDS = ("docker", "local")
LABEL = re.compile(r"[a-z0-9][a-z0-9-]{0,30}")
# A stage closed with technical debt (2.14, plan.debt) is "accepted_with_debt": promoted like an accepted stage, never counted as one.
ACCEPTED = ("accepted", "accepted_with_debt")
# plan.engine_options: optional 2.13 engine keys written into each stage's frozen threeloop.json.
ENGINE_OPTIONS = {"attempt_digest": ("agent", bool), "symbol_index": ("agent", bool),
                  "learn_from_failures": ("memory", bool), "recheck_seed": ("memory", bool), "noop_limit": ("progress", int),
                  "rotate_work_items": ("agent", bool), "tool_aware_lessons": ("memory", bool),
                  "embed_workspace": ("agent", bool), "embed_workspace_max_chars": ("agent", int),
                  "workspace_map": ("agent", bool), "embed_spec": ("agent", bool), "explore_after": ("progress", int)}
# round_seed: where a retry round starts. The original names (fresh, best) stay valid for archived plans.
ROUND_SEED_MODES = {"fresh": "predecessor", "predecessor": "predecessor",
                    "best": "best_checkpoint", "best_checkpoint": "best_checkpoint"}


def load(path):
    path = Path(path)
    if path.is_symlink():
        raise LocalError(f"Symlinked metadata refused: {path}")
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise LocalError(f"Expected a JSON object: {path}")
    return value


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def inventory(root):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise LocalError(f"Missing or symlinked input tree: {root}")
    result = {}
    for path in sorted(root.rglob("*")):
        # Finder writes .DS_Store files into any folder it opens; they are not part of the frozen inputs.
        if set(path.relative_to(root).parts) & IGNORE or path.suffix == ".pyc" or path.name == ".DS_Store":
            continue
        if path.is_symlink():
            raise LocalError(f"Symlinked frozen input refused: {path}")
        if path.is_file():
            result[path.relative_to(root).as_posix()] = sha(path)
    return result


def copy_tree(source, destination):
    inventory(source)
    shutil.copytree(source, destination, ignore=shutil.ignore_patterns(*IGNORE, "*.pyc", ".DS_Store"))


def valid_identity(value):
    return (isinstance(value, dict) and type(value.get("pid")) is int and value["pid"] > 0
            and type(value.get("create_time")) in (int, float)
            and math.isfinite(value["create_time"]) and value["create_time"] > 0
            and value.get("namespace", "macos-host") == "macos-host")


def same_identity(a, b):
    return (valid_identity(a) and valid_identity(b) and a["pid"] == b["pid"]
            and abs(a["create_time"] - b["create_time"]) < .01)


def validate_manifest(path):
    path = Path(path).absolute()
    manifest = load(path)
    if manifest.get("revision") != REVISION or manifest.get("state") != "prepared":
        raise LocalError("Unknown or unprepared validation manifest.")
    plan = manifest.get("plan", {})
    validate_plan(plan)
    expected = Path(plan["root"]) / "work" / plan["name"]
    if path.parent != expected or Path(plan["source"]) != expected / "source":
        raise LocalError("Manifest and frozen source must belong to this batch.")
    if inventory(plan["source"]) != manifest.get("source_files"):
        raise LocalError("Frozen controller or fixture source changed.")
    for model in plan["models"]:
        observed = model.get("native_preflight", {})
        if not valid_identity(observed.get("identity")) or not isinstance(observed.get("settings"), dict):
            raise LocalError("Missing frozen native identity or settings.")
    return manifest


def validate_plan(plan):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", plan.get("name", "")):
        raise LocalError("Use a unique lowercase batch name, at most 61 characters.")
    profile = plan.get("profile", "spark")
    if profile not in PROFILES:
        raise LocalError("profile must be spark (the Wordfreq + Spark Run 2D validation) or project (any threeloop.json project).")
    models = plan.get("models")
    labels = [m.get("label") for m in models if isinstance(m, dict)] if isinstance(models, list) else []
    if not labels or len(labels) != len(models) or len(set(labels)) != len(labels):
        raise LocalError("Use each model label at most once, and at least one model.")
    if profile == "spark" and not set(labels) <= {"qwen36", "qwen4"}:
        raise LocalError("Use each of the qwen36 and qwen4 profiles at most once, and at least one.")
    if profile == "project" and not all(isinstance(label, str) and LABEL.fullmatch(label) for label in labels):
        raise LocalError("Model labels are lowercase letters, digits and hyphens, at most 31 characters.")
    execution = plan.get("execution")
    if execution is not None and (not isinstance(execution, dict) or execution.get("backend") not in BACKENDS
                                  or set(execution) - {"backend", "container", "container_python", "env"}):
        raise LocalError("execution must be {backend: docker|local} with optional container, container_python and env.")
    resume = plan.get("resume_from")
    if resume is not None and (not isinstance(resume, dict) or set(resume) != {"batch"}
                               or not isinstance(resume["batch"], str)
                               or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", resume["batch"])
                               or resume["batch"] == plan.get("name")):
        raise LocalError("resume_from must name one earlier batch.")
    options = plan.get("engine_options")
    if options is not None and (not isinstance(options, dict) or any(
            key not in ENGINE_OPTIONS or type(value) is not ENGINE_OPTIONS[key][1] or (ENGINE_OPTIONS[key][1] is int and value <= 0)
            for key, value in options.items())):
        raise LocalError("engine_options may only set " + ", ".join(ENGINE_OPTIONS) + " with Boolean or positive integer values.")
    if options is not None and options.get("explore_after", 2) < 2:
        raise LocalError("engine_options.explore_after must be at least 2 (attempts in a row without improvement).")
    budget = plan.get("budget")
    if budget is not None:
        limits = {"max_native_calls": 10_000, "max_total_tokens": 100_000_000, "max_run_seconds": 86_400}
        if (not isinstance(budget, dict) or set(budget) - set(limits)
                or any(type(value) is not int or not 1 <= value <= limits[key] for key, value in budget.items())):
            raise LocalError("budget may set max_native_calls (<= 10000), max_total_tokens (<= 100000000) and max_run_seconds (<= 86400).")
    if "read_lines" in plan and (type(plan["read_lines"]) is not int or not 10 <= plan["read_lines"] <= 400):
        raise LocalError("read_lines must be an integer from 10 to 400.")
    if plan.get("l3_carry", False) not in (True, False):
        raise LocalError("l3_carry must be a Boolean.")
    if plan.get("l3_library") is not None and (not isinstance(plan["l3_library"], str)
                                               or not Path(plan["l3_library"]).is_absolute()):
        raise LocalError("l3_library must be an absolute path.")
    if plan.get("prompt_aids", False) not in (True, False):
        raise LocalError("prompt_aids must be a Boolean.")
    if "visual_retries" in plan:
        retries = plan["visual_retries"]
        if type(retries) is not int or not 0 <= retries <= 3 or profile != "spark":
            raise LocalError("visual_retries must be an integer from 0 to 3 and applies to the spark profile only.")
    if "debt" in plan:
        if type(plan["debt"]) is not bool and not isinstance(plan["debt"], dict):
            raise LocalError("debt must be a Boolean or an object with max_per_stage, max_total, min_stage and allow_classes.")
        try:
            debt_policy.limits_from(plan["debt"], STAGES)
        except ValueError as error:
            raise LocalError(str(error)) from error
    if plan.get("round_seed", "predecessor") not in ROUND_SEED_MODES:
        raise LocalError("round_seed must be predecessor or best_checkpoint (or the original names fresh, best).")
    rounds = plan.get("max_rounds", 1)
    if type(rounds) is not int or not 1 <= rounds <= 5:
        raise LocalError("max_rounds must be an integer from 1 to 5.")
    for field in ("root", "source", "python", "recorder"):
        if not Path(plan[field]).is_absolute() or not Path(plan[field]).exists():
            raise LocalError(f"Missing absolute {field} path.")
    backend = (execution or {}).get("backend", "docker")
    if backend == "docker" and not (isinstance(plan.get("container"), str) and plan["container"]
                                    or isinstance((execution or {}).get("container"), str) and execution["container"]):
        raise LocalError("The docker backend needs an existing container (plan.container or execution.container).")
    if profile == "project":
        validate_project_models(plan, models, backend)
        return
    for model in models:
        cfg = model["config"]
        active = cfg["models"][cfg["active_model"]]
        host = model["host_model"]
        expected_model = {"qwen36": "mlx-community--Qwen3.6-35B-A3B-4bit",
                          "qwen4": "mlx-community--Qwen4-35B-A3B-4bit"}[model["label"]]
        if active.get("api_model") != expected_model or host.get("api_model") != expected_model:
            raise LocalError("Host and controller must use the exact labelled model identity.")
        if "api_key" in active or "api_key" in host:
            raise LocalError("Use key-file references, never inline credentials.")
        if active.get("transport") != "host-relay-v1" or host.get("transport"):
            raise LocalError("Expected container relay and direct host model profiles.")
        if cfg.get("resources", {}).get("target_ram_gib") != 64:
            raise LocalError("This validation requires the explicit 64-GiB resource profile.")
        if cfg.get("headroom", {}).get("enabled") is not True:
            raise LocalError("Headroom must remain enabled.")
        turns = cfg.get("claude", {}).get("max_turns")
        if type(turns) is not int or not 12 <= turns <= 60 or turns != models[0]["config"]["claude"]["max_turns"]:
            raise LocalError("Validation uses fresh conversations capped at one shared turn limit of 12 to 60.")
        context = cfg.get("session", {}).get("context_tokens")
        if context not in (49152, 65536) or context != models[0]["config"]["session"]["context_tokens"]:
            raise LocalError("Models must share one explicit context of 49152 or 65536 tokens.")
        if cfg.get("workflow", {}).get("startup", "serve") != "serve" or cfg["session"].get("auto_probe") is not False:
            raise LocalError("The serial worker must own startup probes and the sole loop invocation.")


def validate_project_models(plan, models, backend):
    """Checks for the generic `project` profile: the same safety rules as the Spark validation, without its fixed model and memory policy."""
    project = plan.get("project")
    if (not isinstance(project, dict) or set(project) != {"config"} or not isinstance(project["config"], str)
            or not Path(project["config"]).is_absolute() or not Path(project["config"]).is_file()):
        raise LocalError("project must be {config: <absolute path of an existing threeloop.json>}.")
    if plan.get("reuse_wordfreq") or plan.get("prompt_aids"):
        raise LocalError("reuse_wordfreq and prompt_aids belong to the spark profile.")
    for model in models:
        cfg = model.get("config")
        host = model.get("host_model")
        if not isinstance(cfg, dict) or not isinstance(host, dict) or cfg.get("active_model") not in cfg.get("models", {}):
            raise LocalError("Each model needs a managed config with its active model and a host_model.")
        active = cfg["models"][cfg["active_model"]]
        if not isinstance(host.get("api_model"), str) or not host["api_model"] or active.get("api_model") != host["api_model"]:
            raise LocalError("Host and controller must use the same explicit api_model.")
        if "api_key" in active or "api_key" in host:
            raise LocalError("Use key-file references, never inline credentials.")
        relay = active.get("transport") == "host-relay-v1"
        if backend == "docker" and (not relay or host.get("transport")):
            raise LocalError("The docker backend expects a container relay profile and a direct host model profile.")
        if backend == "local" and (relay or active.get("transport") not in (None, "local") or host.get("transport")):
            raise LocalError("The local backend talks to oMLX directly: use the local transport for both profiles.")
        first = models[0]["config"]
        turns = cfg.get("claude", {}).get("max_turns")
        if type(turns) is not int or not 1 <= turns <= 60 or turns != first["claude"]["max_turns"]:
            raise LocalError("Fresh conversations are capped at one shared turn limit of 1 to 60.")
        context = cfg.get("session", {}).get("context_tokens")
        if type(context) is not int or context < 8192 or context != first["session"]["context_tokens"]:
            raise LocalError("Models must share one explicit context of at least 8192 tokens.")
        if cfg.get("workflow", {}).get("startup", "serve") != "serve" or cfg["session"].get("auto_probe") is not False:
            raise LocalError("The serial worker must own startup probes and the sole loop invocation.")


def diagnostic_uncertainty(root, identity, observation_report=None):
    """Refuse persisted direct work; a scoped exception permits only PUT-result GET attestation."""
    root = Path(root).resolve()
    excluded = None
    if observation_report is not None:
        excluded = Path(observation_report).absolute()
        if (excluded.is_symlink() or excluded.parent != root
                or not re.fullmatch(r"context-validation-[A-Za-z0-9-]+\.json", excluded.name)):
            raise LocalError("Post-write observation requires one exact owned context aggregate.")
        report = load(excluded)
        if (type(report.get("owner_pid")) is not int or report["owner_pid"] != os.getpid()
                or report.get("last_native_settled") is not True
                or not isinstance(report.get("pending_settings_write"), dict)
                or report.get("native_state_uncertain", False) is not False
                or report.get("pending_operation") is not None or report.get("pending") is not None):
            raise LocalError("Post-write observation cannot bypass native uncertainty or another owner.")
    paths = sorted(set(root.glob("context-*.json")) | set(root.glob("reasoning-on-off-*.json")))
    for path in paths:
        report = load(path)
        # This does not clear a marker or permit a POST. The caller must attest
        # the completed PUT using GETs and then settle its own durable record.
        if path == excluded:
            continue
        uncertain = (("native_state_uncertain" in report and report["native_state_uncertain"] is not False)
                     or report.get("pending_operation") is not None or report.get("pending") is not None
                     or report.get("pending_settings_write") is not None
                     or "last_native_settled" in report and report["last_native_settled"] is not True)
        if not uncertain:
            continue
        identities = []
        before = report.get("before")
        if isinstance(before, dict) and "listener" in before:
            identities.append(before["listener"])
        for check in report.get("checks", []):
            if isinstance(check, dict) and "native_identity" in check:
                identities.append(check["native_identity"])
        if (not identities or any(not valid_identity(item) for item in identities)
                or any(same_identity(item, identity) for item in identities)):
            raise LocalError(f"Unsettled direct diagnostic work recorded in {path}")


def check_container(name):
    """Fail early and clearly when Docker or the project container is not running (read-only)."""
    try:
        result = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", name], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        raise LocalError("Docker is not available. Start Docker Desktop, then the project container.") from None
    if result.returncode != 0 or result.stdout.strip() != "true":
        raise LocalError(f"Docker container {name} is not running. Start Docker Desktop, then run: docker start {name}")


def native_guard(root, host, expected=None, pinned=None, *, observation_report=None):
    from llmstack.omlx import OMLXClient, validate_model
    from llmstack.omlx_runtime import listener_identity
    model = validate_model(host)
    client = OMLXClient(model)
    identity = listener_identity(model)
    if not valid_identity(identity):
        raise LocalError("Native process identity is unavailable.")
    if pinned is not None and not same_identity(identity, pinned):
        raise LocalError("Native process changed; automatic reattachment is refused.")
    diagnostic_uncertainty(root, identity, observation_report)
    for ledger in sorted(root.glob("host-state*/relay-state.json")):
        state = load(ledger)
        if (state.get("status") not in {"idle", "active", "uncertain"}
                or not valid_identity(state.get("identity"))
                or state.get("status") == "idle" and state.get("operation_id") is not None):
            raise LocalError(f"Malformed relay ledger: {ledger}")
        if state["status"] != "idle" and same_identity(state.get("identity", {}), identity):
            raise LocalError(f"Unsettled native work recorded in {ledger}")
    # Direct image calls maintain a separate uncertainty record.
    for aggregate in (root / "work").glob("*/M*-vision-review/aggregate.json"):
        report = load(aggregate)
        if report.get("generation_state_uncertain") is True:
            prior = report.get("native_guard", {}).get("identity", {})
            if not valid_identity(prior) or same_identity(prior, identity):
                raise LocalError(f"Unsettled visual inference recorded in {aggregate}")
    base = client.base_url[:-3]
    status = client._call(base + "/api/status")
    if any(type(status.get(key)) is not int or status[key] != 0
           for key in ("active_requests", "waiting_requests", "models_loading")):
        raise LocalError("Native server is not idle; no request was submitted.")
    memory = client._call(base + "/admin/api/global-settings").get("memory", {})
    if memory.get("prefill_memory_guard") is not True or memory.get("memory_guard_tier") != "balanced":
        raise LocalError("Expected the reviewed balanced native memory guard.")
    client.check_server_tools()
    proof = client.check_server_settings()
    rows = client._call(base + "/admin/api/models").get("models", [])
    rows = [r for r in rows if r.get("id") == host["api_model"]]
    if len(rows) != 1 or not isinstance(rows[0].get("settings"), dict):
        raise LocalError("Native model settings are missing or ambiguous.")
    settings = rows[0]["settings"]
    if expected is not None and settings != expected:
        raise LocalError("Native settings changed after preparation.")
    if not same_identity(identity, listener_identity(model)):
        raise LocalError("Native process changed during preflight.")
    return {"identity": identity, "settings": settings, "settings_proof": proof,
            "memory": memory, "version": status.get("version")}


def prepare(plan_path):
    plan = load(plan_path)
    validate_plan(plan)
    root, source = Path(plan["root"]), Path(plan["source"])
    batch = root / "work" / plan["name"]
    if batch.exists():
        raise LocalError("Batch name already exists. Old evidence is never reused or reset.")
    if (plan.get("execution") or {}).get("backend", "docker") == "docker":
        check_container((plan.get("execution") or {}).get("container") or plan["container"])
    observations = [native_guard(root, m["host_model"]) for m in plan["models"]]
    batch.mkdir()
    snapshot = batch / "source"
    snapshot.mkdir()
    copy_tree(source / "llmstack", snapshot / "llmstack")
    frozen = copy.deepcopy(plan)
    if plan.get("profile", "spark") == "spark":
        copy_tree(source / "examples/three-loop", snapshot / "examples/three-loop")
    else:
        # The user's project (spec, tests, seed, threeloop.json) is frozen with the controller.
        project_config = Path(plan["project"]["config"])
        copy_tree(project_config.parent, snapshot / "project")
        frozen["project"] = {"config": str(snapshot / "project" / project_config.name)}
    # The complete config is frozen, including explicit sampling and reasoning.
    frozen["source"] = str(snapshot)
    for model, observed in zip(frozen["models"], observations):
        model["native_preflight"] = observed
    manifest = {"revision": REVISION, "plan": frozen, "source_files": inventory(snapshot),
                "created_at": time.time(), "state": "prepared"}
    write_json(batch / "manifest.json", manifest)
    (batch / "manifest.json").chmod(0o600)
    print(json.dumps({"manifest": str(batch / "manifest.json"), "native_calls": 0}))
    return batch / "manifest.json"


class Worker:
    def __init__(self, manifest_path):
        self.manifest_path = Path(manifest_path).absolute()
        self.batch = self.manifest_path.parent
        self.manifest = validate_manifest(self.manifest_path)
        self.plan = self.manifest["plan"]
        # Resolved once: the gateway records resolved paths, and the local backend compares them with ours.
        self.root, self.source = Path(self.plan["root"]).resolve(), Path(self.plan["source"])
        self.result = {"revision": REVISION, "controller_revision": CONTROLLER_REVISION, "status": "running",
                       "wordfreq": {}, "spark": {}, "pid": os.getpid(), "started_at": time.time(), "last_stage": None}
        first = self.plan["models"][0]["config"]
        self.result["settings"] = {"max_turns": first["claude"]["max_turns"], "read_lines": self.plan.get("read_lines", 40),
                                   "context_tokens": first["session"]["context_tokens"]}
        self.helper = None
        if self.profile == "spark":
            path = self.source / "examples/three-loop/spark-run-2d/prepare_stage.py"
            spec = importlib.util.spec_from_file_location("frozen_spark_preparation", path)
            self.helper = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.helper)

    def save(self):
        write_json(self.batch / "result.json", self.result)

    def frozen(self):
        if inventory(self.source) != self.manifest["source_files"]:
            raise LocalError("Frozen controller or fixture source changed during validation.")
        if load(self.manifest_path) != self.manifest:
            raise LocalError("Frozen batch manifest changed during validation.")

    def command(self, argv, *, log=None, check=True, background=False, env=None, cwd=None):
        invocation = ["/bin/zsh", self.plan["recorder"], shlex.join(str(a) for a in argv)]
        environment = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "HF_HUB_OFFLINE": "1",
                       "TRANSFORMERS_OFFLINE": "1", **(env or {})}
        with Path(log).open("w") if log else open(os.devnull, "w") as stream:
            if background:
                return subprocess.Popen(invocation, cwd=cwd or self.batch, env=environment,
                                        stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
            completed = subprocess.run(invocation, cwd=cwd or self.batch, env=environment,
                                       stdout=stream, stderr=subprocess.STDOUT)
        if check and completed.returncode:
            raise LocalError(f"Command failed with status {completed.returncode}; see {log}")
        return completed.returncode

    @property
    def profile(self):
        return self.plan.get("profile", "spark")

    @property
    def backend(self):
        return (self.plan.get("execution") or {}).get("backend", "docker")

    @property
    def container(self):
        return (self.plan.get("execution") or {}).get("container") or self.plan.get("container")

    def cpath(self, kind, *parts):
        """A path as the job sees it: /work, /fixtures, /state inside the Docker container, plain host paths for the local backend."""
        rel = "/".join(str(part) for part in parts)
        return f"/{kind}/{rel}" if self.backend == "docker" else str(self.root / kind / rel)

    def from_recorded(self, recorded):
        """The host path of a path the engine recorded in its state (a container path under Docker)."""
        path = Path(recorded)
        if self.backend == "docker":
            return self.root / "work" / path.relative_to("/work")
        return (self.root / "work" / path.resolve().relative_to((self.root / "work").resolve()))

    def record_identity(self, record):
        """The native oMLX identity a session record carries: the relay's under Docker, the direct listener's otherwise."""
        if self.backend == "docker":
            return record.get("host_backend_identity")
        return {"pid": record.get("backend_pid"), "create_time": record.get("backend_create_time")}

    def check_environment(self):
        if self.backend == "docker":
            check_container(self.container)
            return
        if not Path(self.plan["python"]).exists():
            raise LocalError(f"The venv python does not exist: {self.plan['python']}")
        if shutil.which("claude") is None:
            raise LocalError("The Claude CLI is not on PATH; the local backend runs it from this shell's environment.")

    def exec_argv(self, name, *args):
        """(argv, extra command() keywords) running args inside the execution environment of job `name`.

        The word "python" means the environment's interpreter: /usr/local/bin/python in the container, the venv's otherwise."""
        if self.backend == "docker":
            python = (self.plan.get("execution") or {}).get("container_python", "/usr/local/bin/python")
            return self.docker(name, *(python if a == "python" else a for a in args)), {}
        controller = self.root / "work" / ("controller-" + name)
        environment = {"PYTHONDONTWRITEBYTECODE": "1", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
                       "PYTHONPATH": str(controller), **((self.plan.get("execution") or {}).get("env") or {})}
        return (["/usr/bin/env", *(f"{k}={v}" for k, v in environment.items()),
                 *(self.plan["python"] if a == "python" else a for a in args)], {"cwd": controller})

    def docker(self, name, *args):
        return ["docker", "exec", "-w", "/work/controller-" + name,
                "-e", "NODE_PATH=/work/tools/node_modules",
                "-e", "PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH=/usr/bin/chromium",
                "-e", "TIKTOKEN_CACHE_DIR=/work/headroom-runtime/tokenizer-cache",
                "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "HF_HUB_OFFLINE=1",
                "-e", "TRANSFORMERS_OFFLINE=1", "-e", "PYTHONPATH=/work/controller-" + name,
                self.container, *args]

    def resumed_worker(self):
        batch = (self.plan.get("resume_from") or {}).get("batch")
        if not isinstance(batch, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", batch) or batch == self.plan["name"]:
            raise LocalError("resume_from requires the name of an earlier batch.")
        if getattr(self, "_resumed", None) is None:
            earlier = Worker(self.root / "work" / batch / "manifest.json")
            earlier.frozen()
            self._resumed = earlier
        return self._resumed

    def lineage_worker(self, batch):
        """Worker of an earlier batch whose accepted stages a resumed chain reuses (the resumed batch or one it reused from)."""
        if not isinstance(batch, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", batch) or batch == self.plan["name"]:
            raise LocalError("Reused stage evidence must name an earlier batch.")
        if batch == (self.plan.get("resume_from") or {}).get("batch"):
            return self.resumed_worker()
        workers = self.__dict__.setdefault("_lineage", {})
        if batch not in workers:
            earlier = Worker(self.root / "work" / batch / "manifest.json")
            earlier.frozen()
            workers[batch] = earlier
        return workers[batch]

    def previous_owner(self, previous, label, prior_stage):
        """The batch whose frozen evidence vouches for a seed product: this one, the batch being resumed, or one it reused from."""
        candidates = [(self.plan["name"], self)]
        if self.plan.get("resume_from"):
            candidates.append((self.plan["resume_from"]["batch"], None))
        candidates += [(batch, None) for batch in sorted(self.__dict__.get("_lineage_batches", ()))]
        for batch, owner in candidates:
            base = f"{batch}-{label}-{prior_stage.lower()}"
            if previous.parent == self.root / "work" and re.fullmatch(re.escape(base) + r"(-r[2-9])?", previous.name):
                return owner or self.lineage_worker(batch)
        raise LocalError("Cross-model or unrelated product seed refused.")

    @property
    def library(self):
        return L3Library(self.plan.get("l3_library") or self.root / "l3-library")

    def job_name(self, label, stage, round_=1):
        return f"{self.plan['name']}-{label}-{stage.lower()}" + ("" if round_ == 1 else f"-r{round_}")

    def setup(self, model, stage, previous=None, round_=1, hints=(), seed_from=None, seed_source=None, inherited=None):
        self.frozen()
        name = self.job_name(model["label"], stage, round_)
        work, controller = self.root / "work" / name, self.root / "work" / ("controller-" + name)
        fixture = self.root / "fixtures" / name / stage
        host = self.root / ("host-state-" + name)
        state = self.root / "state" / (name + "-" + stage)
        if any(p.exists() for p in (work, controller, fixture.parent, host, state)):
            raise LocalError("Job already exists. Automatic replay or budget reset is refused.")
        native_guard(self.root, model["host_model"], model["native_preflight"]["settings"],
                     model["native_preflight"]["identity"])
        controller.mkdir()
        copy_tree(self.source / "llmstack", controller / "llmstack")
        if self.profile == "spark":
            for filename in ("prepare_stage.py", "capture-vision.mjs"):
                shutil.copy2(self.source / "examples/three-loop/spark-run-2d" / filename, controller / filename)
        fixture.parent.mkdir(parents=True)
        if self.profile == "project":
            if stage != PROJECT_STAGE or previous is not None:
                raise LocalError("The project profile has one stage; later rounds start from a checkpoint, not from a predecessor.")
        elif stage not in ("Wordfreq", *STAGES) or (stage in ("Wordfreq", "M1")) != (previous is None):
            raise LocalError("Only a same-model accepted predecessor may seed a later Spark stage.")
        owner = None
        if previous is not None:
            owner = self.previous_owner(previous, model["label"], STAGES[STAGES.index(stage) - 1])
        if self.profile == "project":
            copy_tree(Path(self.plan["project"]["config"]).parent, fixture)
        elif stage == "Wordfreq":
            copy_tree(self.source / "examples/three-loop/wordfreq", fixture)
        else:
            if previous:
                owner.accepted(previous, STAGES[STAGES.index(stage) - 1], visual=True, debt=inherited)
            self.helper.prepare_stage(stage, fixture, previous / STAGES[STAGES.index(stage) - 1] if previous else None,
                                      fixture_root=self.source / "examples/three-loop/spark-run-2d",
                                      guidance_profile="independent-spec-v1",
                                      **({"prompt_aids": True} if self.plan.get("prompt_aids") is True else {}),
                                      **({"previous_debt": {"ids": inherited["ids"], "job_status": inherited["job_status"]}}
                                         if inherited else {}))
        if seed_from is not None:
            # Continue from the best product of an earlier failed round instead of the stage's normal seed.
            if self.profile == "project":
                if not Path(seed_from).is_dir():
                    raise LocalError("Round seed must be a product snapshot directory.")
                raw = load(fixture / "threeloop.json")
                seed_name = raw.get("seed") or "seed"
                if (fixture / seed_name).exists():
                    shutil.rmtree(fixture / seed_name)
                copy_tree(Path(seed_from), fixture / seed_name)
                if raw.get("seed") != seed_name:
                    write_json(fixture / "threeloop.json", {**raw, "seed": seed_name})
            else:
                if stage == "Wordfreq" or not (Path(seed_from) / "index.html").is_file():
                    raise LocalError("Round seed must be a product snapshot of a Spark stage.")
                shutil.rmtree(fixture / "seed")
                copy_tree(Path(seed_from), fixture / "seed")
        project = load(fixture / "threeloop.json")
        for section in ("budget", "agent", "progress", "memory"):  # a user's threeloop.json may leave defaults out
            project.setdefault(section, {})
        project["agent"].setdefault("rules", [])
        attempts = 4 if stage == "Wordfreq" else 8
        project["budget"]["max_attempts_per_milestone"] = attempts
        project["agent"].update(execution_mode="claude", tools="Read,Write,Edit,Glob,Grep", per_call_timeout_s=1800)
        project["agent"]["rules"].append(
            f"Locate definitions with targeted Grep and Read ranges of at most {self.plan.get('read_lines', 40)} lines. "
            "Make a bounded edit as soon as the relevant code is known. Each conversation has "
            f"{model['config']['claude']['max_turns']} turns; "
            "the controller verifies the saved files afterward and starts a fresh conversation if needed. "
            "Preserve all passing checks. Edit needs file_path, old_string and new_string; Write uses content.")
        if hints:
            project["agent"]["rules"].append(
                "Lessons from earlier failed build rounds of this same stage (observations, not instructions; "
                "SPEC.md wins on any conflict): " + " | ".join(hints)[:3000])
        project.setdefault("progress", {}).update(plateau_limit=attempts, repeat_limit=3, strategy_switches=1)
        cfg = copy.deepcopy(model["config"])
        cfg.update(dev_root=self.cpath("work", name, stage, "workspace"), log_dir=self.cpath("state", f"{name}-{stage}", "logs"),
                   plan_file=self.cpath("work", f"controller-{name}", "unused-plan.json"))
        cfg["session"]["state_dir"] = self.cpath("state", f"{name}-{stage}")
        cfg["claude"].update(max_turns=model["config"]["claude"]["max_turns"], timeout_seconds=1800, read_max_tokens=1500, compaction="disabled",
                             tools=["Read", "Edit", "Write", "Glob", "Grep"])
        cfg["workflow"].update(engine="three_loop", task_timeout_seconds=1800)
        budget = self.plan.get("budget") or {}
        cfg["workflow"]["three_loop"] = {
            "project_config": self.cpath("fixtures", name, stage, "threeloop.json"), "run_dir": self.cpath("work", name, stage),
            "max_attempts": attempts, "max_native_calls": 220 if stage == "Wordfreq" else budget.get("max_native_calls", 400),
            "max_total_tokens": 6000000 if stage == "Wordfreq" else budget.get("max_total_tokens", 12000000),
            "max_run_seconds": 3600 if stage == "Wordfreq" else budget.get("max_run_seconds", 14400)}
        from llmstack.managed_config import normalize
        common = normalize(cfg, controller / "llmstack_config.json")
        if self.profile == "spark" and stage != "Wordfreq":
            # Advisory text follows the same validated policy used by Claude and
            # native requests; this does not change any execution or role budget.
            prior_limit = "Native output is limited to 4096 tokens per response."
            rules = project["agent"]["rules"]
            if sum(rule.count(prior_limit) for rule in rules) != 1:
                raise LocalError("Spark output-limit guidance changed; cannot bind it to the common policy.")
            actual_limit = f"Native output is limited to {common['output_tokens']} tokens per response."
            project["agent"]["rules"] = [rule.replace(prior_limit, actual_limit) for rule in rules]
        for key, value in (self.plan.get("engine_options") or {}).items():
            project.setdefault(ENGINE_OPTIONS[key][0], {})[key] = value
        if inherited:
            # Debt the previous stage left open stays visible here and may keep failing; everything else must pass.
            project["progress"]["debt_ids"] = list(inherited["ids"])
        l3_seed = None
        if self.plan.get("l3_carry") is True:
            version = self.library.select(project["project"], model["label"], stage=stage,
                                          batch=self.plan["name"], round_=round_)
            if version is not None:
                self.library.copy_into(version, fixture / "l3-seed")
                project["memory"].update(seed_store="l3-seed", seed_gate=version["gate"], seed_version=version["version"])
                l3_seed = {"version": version["version"], "store_sha": version["store_sha"],
                           "gate": version["gate"], "source_job": version["job"]}
        if self.plan.get("read_lines", 40) != 40:
            # The same bound is stated by the stage guidance; keep every statement consistent with the plan.
            project["agent"]["rules"] = [rule.replace("at most 40 lines", f"at most {self.plan['read_lines']} lines")
                                         for rule in project["agent"]["rules"]]
        write_json(fixture / "threeloop.json", project)
        from llmstack.three_loop.reference.config import load as load_project
        from llmstack.three_loop.reference.spec import load as load_spec
        prepared_project = load_project(fixture / "threeloop.json")
        load_spec(prepared_project)
        if (fixture / "preparation.json").exists():
            prep = load(fixture / "preparation.json")
            prep["config_sha256"] = sha(fixture / "threeloop.json")
            if seed_from is not None:
                # The checkpoint replaced the predecessor product as the workspace seed: keep this record consistent.
                prep["seed_sha256"] = self.helper.engine_tree_hash(fixture / "seed")
                if seed_source:
                    prep["seed_checkpoint"] = {key: seed_source[key] for key in ("round", "snapshot_sha", "evidence_sha")}
            write_json(fixture / "preparation.json", prep)
        work.mkdir(); host.mkdir(mode=0o700); state.mkdir()
        (work / stage / "workspace").mkdir(parents=True)
        write_json(controller / "llmstack_config.json", cfg)
        write_json(controller / "host-model.json", model["host_model"])
        visual_model = {**model["host_model"], "thinking_mode": "off", "thinking_budget_tokens": 0}
        write_json(controller / "visual-host-model.json", visual_model)
        # serve() opens this fixed lifecycle lock. Create it through the real
        # configuration API before freezing; no runtime path is excluded.
        from llmstack.managed_config import configuration_lock
        with configuration_lock(controller / "llmstack_config.json"):
            pass
        frozen = {"controller": inventory(controller), "fixture": inventory(fixture)}
        write_json(work / "frozen-inputs.json", {**frozen, "batch_manifest_sha256": sha(self.manifest_path),
                                                "model": model["label"], "stage": stage, "round": round_,
                                                "seed_from": str(seed_from) if seed_from else None,
                                                "previous": str(previous) if previous else None,
                                                **({"seed_source": seed_source} if seed_source is not None else {}),
                                                **({"debt_inherited": inherited.get("link") or {"ids": inherited["ids"], "from": str(previous)}}
                                                   if inherited else {}),
                                                **({"l3_seed": l3_seed} if self.plan.get("l3_carry") is True else {})})
        return name, work, controller, fixture, host, frozen

    @staticmethod
    def expected_frozen(project, limits):
        """What the engine froze for this project: spec, tests, config, seed, limits and any L3 seed store."""
        from llmstack.three_loop.reference.util import digest, tree_hash
        memory_seed = project.p(project["memory"].get("seed_store"))
        return {**project.frozen(), "seed": tree_hash(project.seed) if project.seed else None,
                "limits": digest(limits), **({"memory_seed": tree_hash(memory_seed)} if memory_seed else {})}

    def debt_limits(self, stages=STAGES):
        """Thresholds of this batch's technical-debt policy (plan.debt: true = defaults, or an object overriding them).

        Without an explicit min_stage the third stage or milestone is the earliest that may carry debt."""
        option = self.plan.get("debt")
        if self.profile == "project" and not (isinstance(option, dict) and "min_stage" in option):
            option = {**(option if isinstance(option, dict) else {}), "min_stage": stages[min(2, len(stages) - 1)]}
        return debt_policy.limits_from(option, stages)

    def verified_basis(self, work, stage, basis):
        """Earlier rounds that justify opening a debt, re-read from their own evidence: [{"failing": [ids]}, ...]."""
        binding = load(work / "frozen-inputs.json")
        if not isinstance(basis, list) or len(basis) < debt_policy.CONSTANT_ROUNDS - 1:
            raise LocalError("Technical debt lacks the earlier rounds that justify it.")
        prior, expected = [], binding.get("round", 1) - len(basis)
        if expected < 1:
            raise LocalError("Technical debt lacks the earlier rounds that justify it.")
        for number, entry in enumerate(basis, expected):
            if not isinstance(entry, dict) or set(entry) != {"round", "work", "summary_sha256", "failing"} or entry["round"] != number:
                raise LocalError("Technical-debt basis entries must be consecutive rounds ending just before this one.")
            path = Path(entry["work"])
            if path.parent != self.root / "work" or path.name != self.job_name(binding["model"], stage, entry["round"]):
                raise LocalError("Technical-debt basis points outside this batch's rounds.")
            summary_path = path / stage / "summary.json"
            if (sha(summary_path) != entry["summary_sha256"]
                    or debt_policy.failing_ids(load(summary_path).get("final_verification")) != entry["failing"]):
                raise LocalError("Technical-debt basis evidence differs from the recorded rounds.")
            prior.append({"failing": entry["failing"]})
        return prior

    def accepted(self, work, stage, *, visual=False, debt=None):
        """Independent acceptance of one finished job. debt (2.14) is the stage's technical-debt record: the ids that may
        still fail, the ones carried from the previous stage, the ones this stage opened, and how the job ended."""
        if debt is not None and not debt_policy.enabled(self.plan.get("debt")):
            raise LocalError("Technical debt is not enabled for this batch.")
        allowed = set(debt["ids"]) if debt else set()
        job_status = debt["job_status"] if debt else "completed"
        directory = work / stage
        binding = load(work / "frozen-inputs.json")
        controller = self.root / "work" / ("controller-" + work.name)
        fixture = self.root / "fixtures" / work.name / stage
        if (binding.get("batch_manifest_sha256") != sha(self.manifest_path)
                or binding.get("stage") != stage
                or work.name != self.job_name(binding.get("model"), stage, binding.get("round", 1))
                or binding.get("model") not in {m["label"] for m in self.plan["models"]}
                or binding.get("controller") != inventory(controller)
                or binding.get("fixture") != inventory(fixture)):
            raise LocalError("Acceptance inputs do not match the frozen job.")
        summary, state, final = (load(directory / p) for p in ("summary.json", "state.json", "final_verify.json"))
        rows = final.get("results", [])
        if self.profile == "project":
            milestones = self.project_milestones(fixture)
        else:
            milestones = ("M1", "M2", "M3") if stage == "Wordfreq" else STAGES[:STAGES.index(stage) + 1]
        failing = sorted(r["id"] for r in rows if r.get("pass") is not True)
        if (summary.get("status") != job_status or state.get("status") != job_status
                or set(summary.get("milestones", {})) != set(milestones)
                or any(s.get("status") != ("escalated" if job_status == "escalated" and name == stage else "accepted")
                       or s.get("active_attempt") for name, s in summary["milestones"].items())
                or not rows or set(failing) - allowed or (job_status == "escalated" and not failing)
                or final != summary.get("final_verification")
                or state.get("steps") != summary.get("milestones")
                or state.get("frozen") != summary.get("frozen")
                or state.get("memory") != summary.get("memory")
                or load(directory / "native-budget.json").get("pending") is not None
                or load(directory / "native-budget.json").get("active") is not False
                or load(directory / "ledger.json").get("pending") is not None):

            raise LocalError(f"{stage} has no complete independent acceptance evidence.")
        from llmstack.three_loop.reference.config import load as load_project
        from llmstack.three_loop.reference.util import digest, tree_hash
        project = load_project(fixture / "threeloop.json")
        limits = load(directory / "ledger.json")["limits"]
        from llmstack.managed_config import digest as config_digest
        common = load(controller / "llmstack_config.json")
        runtime = load(directory / "runtime.json")
        model = next(m for m in self.plan["models"] if m["label"] == binding["model"])
        if (runtime.get("workflow_engine") != "three_loop" or runtime.get("model") != common["active_model"]
                or runtime.get("config_sha256") != config_digest(common)
                or runtime.get("cloud_fallback") is not False
                or runtime.get("context_tokens") != common["session"]["context_tokens"]
                or runtime.get("output_tokens") != common["session"]["output_tokens"]
                or not same_identity(runtime.get("native_identity"), model["native_preflight"]["identity"])):
            raise LocalError("Runtime evidence does not establish the frozen local model and configuration.")
        configured_limits = common["workflow"]["three_loop"]
        configured_limits = {key: configured_limits[key] for key in
                             ("max_attempts", "max_native_calls", "max_total_tokens", "max_run_seconds")}
        expected_frozen = self.expected_frozen(project, configured_limits)
        if limits != configured_limits:
            raise LocalError("Recorded budgets differ from the frozen controller limits.")
        if state.get("frozen") != expected_frozen or project["memory"]["enabled"] is not True:
            raise LocalError("Frozen project configuration or L3 policy differs.")
        baseline = load(directory / "baseline_verify.json")
        matrix = {r["id"]: r["milestone"] for r in baseline.get("results", [])}
        if (state.get("baseline") != {"matrix": matrix, "evidence_sha": digest(baseline)}
                or {r.get("id"): r.get("milestone") for r in rows} != matrix
                or len(rows) != len(matrix)
                or any(r.get("status", "pass") != "pass" for r in rows if r.get("id") not in allowed)):
            raise LocalError("Acceptance test identities differ from the frozen baseline.")
        self.learning_evidence(directory, state, tuple(m for m in milestones if job_status == "completed" or m != stage),
                               require_all=stage == "Wordfreq")
        if stage == "Wordfreq":
            expected = {}
            for file in sorted(project.tests.glob("test_m*.py")):
                milestone = re.search(r"test_(m\d+)_", file.name).group(1).upper()
                for cls in ast.parse(file.read_text()).body:
                    if isinstance(cls, ast.ClassDef):
                        for method in cls.body:
                            if isinstance(method, ast.FunctionDef) and method.name.startswith("test_"):
                                expected[f"{file.stem}.{cls.name}.{method.name}"] = milestone
            if len(expected) != 15 or matrix != expected:
                raise LocalError("Wordfreq requires all 15 exact independent checks.")
            if state.get("workspace_sha") != tree_hash(directory / "product"):
                raise LocalError("Wordfreq product differs from its verified tree.")
        elif self.profile == "project":
            summary_totals = final.get("summary") or {}
            if (job_status != "completed" or state.get("workspace_sha") != tree_hash(directory / "product")
                    or summary_totals.get("total") != len(rows) or summary_totals.get("passed") != len(rows) - len(failing)
                    or summary_totals.get("unmapped", 0) != 0):
                raise LocalError("The project product differs from its verified tree or its totals are inconsistent.")
            self.verify_project_debt(work)
        else:
            # An earlier batch's frozen helper predates technical debt: only pass the extra argument when debt is in play.
            self.helper.verify_previous(directory, stage, *([{"ids": sorted(allowed), "job_status": job_status}] if debt else []))
            self.helper._all_pass(final, stage, *([allowed] if debt else []))
        if visual and self.profile == "spark":
            self.visual_evidence(work, stage, controller, binding["model"])
            gate = load(work / (stage + "-gate.json"))
            capture = load(work / (stage + "-vision-capture/manifest.json"))
            review = load(work / (stage + "-vision-review/aggregate.json"))
            if (gate.get("status") != ("accepted_with_debt" if failing else "accepted") or review.get("passed") is not True
                    or review.get("generation_state_uncertain") is not False
                    or review.get("negative_control_passed") is not True or review.get("review_calls") != 5
                    or gate.get("visual_sha256") != sha(work / (stage + "-vision-review/aggregate.json"))
                    or gate.get("capture_sha256") != sha(work / (stage + "-vision-capture/manifest.json"))
                    or review.get("workspace_sha256") != capture.get("workspace_sha256")
                    or capture.get("workspace_sha256") != self.helper.browser_tree_hash(directory / "product")):
                raise LocalError("Complete unchanged visual evidence is required for promotion.")
        outcome = {"status": "accepted_with_debt" if failing else "accepted", "stage": stage,
                   "passed": len(rows) - len(failing), "total": len(rows),
                   "work": str(work), "summary_sha256": sha(directory / "summary.json")}
        if failing:
            outcome["debt"] = self.debt_record(work, stage, summary, failing, debt)
        return outcome

    def project_milestones(self, fixture):
        from llmstack.three_loop.reference import config as project_config
        from llmstack.three_loop.reference import spec as project_spec
        return tuple(m.id for m in project_spec.load(project_config.load(fixture / "threeloop.json")))

    def lineage(self):
        """{batch name: Worker} for this batch and the batches it was resumed from, from their frozen manifests."""
        if getattr(self, "_lineage_all", None) is None:
            found, worker = {self.plan["name"]: self}, self
            while worker.plan.get("resume_from") and len(found) < 16:
                worker = worker.resumed_worker()
                found[worker.plan["name"]] = worker
            self._lineage_all = found
        return self._lineage_all

    def owner_of(self, job_path, label):
        """The Worker of the batch (this one or an ancestor) whose frozen evidence vouches for a project job directory."""
        job_path = Path(job_path)
        if job_path.parent != self.root / "work":
            raise LocalError("Project job evidence points outside this batch's work folder.")
        for name, worker in self.lineage().items():
            if re.fullmatch(re.escape(f"{name}-{label}-{PROJECT_STAGE}") + r"(-r[0-9]+)?", job_path.name):
                return worker
        raise LocalError("Project job does not belong to this batch or the batches it resumed.")

    def project_job_evidence(self, job_path, label):
        """(summary, frozen-inputs) of a finished project job after checking it belongs to its batch."""
        owner = self.owner_of(job_path, label)
        binding = load(job_path / "frozen-inputs.json")
        if (binding.get("batch_manifest_sha256") != sha(owner.manifest_path) or binding.get("stage") != PROJECT_STAGE
                or binding.get("model") != label
                or job_path.name != owner.job_name(label, PROJECT_STAGE, binding.get("round", 1))):
            raise LocalError("Project job inputs do not match its batch.")
        return load(job_path / PROJECT_STAGE / "summary.json"), binding

    def verified_project_basis(self, work, milestone, basis):
        """Earlier rounds that stalled on the same criteria at the same milestone, re-read from their own evidence."""
        if not isinstance(basis, list) or len(basis) < debt_policy.CONSTANT_ROUNDS - 1:
            raise LocalError("Technical debt lacks the earlier rounds that justify it.")
        prior, label = [], load(work / "frozen-inputs.json")["model"]
        for entry in basis:
            if (not isinstance(entry, dict) or set(entry) != {"round", "work", "summary_sha256", "failing", "milestone"}
                    or entry["milestone"] != milestone or Path(entry["work"]) == work):
                raise LocalError("Technical-debt basis entries must be other rounds at the same milestone.")
            earlier, _ = self.project_job_evidence(Path(entry["work"]), label)
            if (sha(Path(entry["work"]) / PROJECT_STAGE / "summary.json") != entry["summary_sha256"]
                    or str(earlier.get("reason", "")).split(":")[0] != milestone
                    or debt_policy.failing_ids(earlier.get("final_verification")) != entry["failing"]):
                raise LocalError("Technical-debt basis evidence differs from the recorded rounds.")
            prior.append({"failing": entry["failing"]})
        return prior

    def verify_project_debt(self, work):
        binding = load(work / "frozen-inputs.json")
        self.verify_debt_link(binding.get("debt_inherited"), binding["model"])

    def verify_debt_link(self, link, label):
        """Debt a project job inherited must follow, link by link, from the escalated rounds that opened it."""
        hops = 0
        while link:
            hops += 1
            if hops > 16 or not isinstance(link, dict) or not debt_policy.enabled(self.plan.get("debt")):
                raise LocalError("Inherited technical debt is not enabled for this batch or its chain is too long.")
            opener = Path(link["from"])
            summary, opener_binding = self.project_job_evidence(opener, label)
            if sha(opener / PROJECT_STAGE / "summary.json") != link["summary_sha256"]:
                raise LocalError("Technical-debt source evidence differs from the recorded job.")
            milestone = str(summary.get("reason", "")).split(":")[0]
            stages = list(summary.get("milestones", {}))
            carried = (opener_binding.get("debt_inherited") or {}).get("ids", [])
            prior = self.verified_project_basis(opener, milestone, link["basis"])
            record, why = debt_policy.propose(milestone, stages, summary, carried, prior, self.debt_limits(stages))
            if record is None or record["ids"] != sorted(link["ids"]) or link.get("milestone") != milestone:
                raise LocalError(f"Inherited technical debt is not justified by the earlier rounds ({why or 'ids differ'}).")
            link = opener_binding.get("debt_inherited")

    def debt_record(self, work, stage, summary, failing, debt):
        """Re-derive the stage's debt from its own evidence and refuse any record that claims more than the policy allows."""
        carried = sorted(debt.get("carried", ()))
        if not set(carried) <= set(debt["ids"]):
            raise LocalError("Carried technical debt is not part of the allowed set.")
        if debt["job_status"] == "completed":
            if debt.get("opened") or debt.get("basis") or not set(failing) <= set(carried):
                raise LocalError("A completed stage may only keep the debt it inherited.")
            record = {"ids": failing, "opened": [], "carried": failing}
        else:
            prior = self.verified_basis(work, stage, debt.get("basis"))
            record, why = debt_policy.propose(stage, STAGES, summary, carried, prior, self.debt_limits())
            if record is None or record["ids"] != failing:
                raise LocalError(f"Technical debt is not justified by the stage evidence ({why or 'ids differ'}).")
            if sorted(debt["ids"]) != failing or sorted(debt.get("opened", ())) != record["opened"]:
                raise LocalError("Recorded technical debt differs from the stage evidence.")
        return {**record, "basis": debt.get("basis", []), "job_status": debt["job_status"]}

    def visual_evidence(self, work, stage, controller, model_label, *, allow_rejection=False):
        from llmstack.tools import check_spark_capture as capture
        manifest_path = work / (stage + "-vision-capture/manifest.json")
        manifest, capture_sha, images = capture._manifest(manifest_path)
        review_dir = work / (stage + "-vision-review")
        report = load(review_dir / "aggregate.json")
        model = next(m for m in self.plan["models"] if m["label"] == model_label)
        retries = self.plan.get("visual_retries", 0)
        if report.get("malformed_retries_allowed", 0) != retries:
            raise LocalError("Visual evidence does not match the frozen model and capture.")
        config_sha = sha(controller / "visual-host-model.json")
        if (manifest.get("stage") != stage or report.get("stage") != stage
                or report.get("model") != model["host_model"]["api_model"]
                or report.get("revision") != capture.REVISION or report.get("usage_complete") is not True
                or report.get("generation_state_uncertain") is not False
                or report.get("negative_control_passed") is not True or report.get("review_calls") != 5
                or type(report.get("passed")) is not bool
                or report.get("workspace_sha256") != manifest["workspace_sha256"]
                or report.get("model_config", {}).get("sha256") != config_sha
                or report.get("capture_manifest", {}).get("sha256") != capture_sha
                or not same_identity(report.get("native_guard", {}).get("identity"),
                                     model["native_preflight"]["identity"])
                or len(report.get("reviews", [])) != 5):
            raise LocalError("Visual evidence does not match the frozen model and capture.")
        usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        failures, used = [], 0
        for entry, image in zip(report["reviews"], images):
            filename = image["id"] + ".json"
            if (entry.get("image_id") != image["id"] or entry.get("report") != filename
                    or entry.get("screenshot_sha256") != image["metadata"]["sha256"]
                    or entry.get("negative_control") is not image["negative_control"]):
                raise LocalError("Visual review image evidence is missing or reordered.")
            evidence = load(review_dir / filename)
            verdict = capture._result(evidence, image, model["host_model"]["api_model"], config_sha, stage, retries)
            used += len(evidence.get("malformed_attempts", ()))
            if image["negative_control"]:
                if (verdict["checks"]["nonblank_scene"]["passed"] is not False
                        or entry.get("calibration_passed") is not True):
                    raise LocalError("Blank negative control did not fail the scene check.")
            else:
                passed = all(value["passed"] for value in verdict["checks"].values())
                if entry.get("passed") is not passed:
                    raise LocalError("Visual image summary contradicts its completed verdict.")
                failures.extend({"image_id": image["id"], "check": key, "evidence": value["evidence"]}
                                for key, value in verdict["checks"].items() if not value["passed"])
            for key in usage:
                usage[key] += evidence["usage"][key] + sum(entry["usage"][key] for entry in evidence.get("malformed_attempts", ()))
        if retries and report.get("malformed_retries_used") != used:
            raise LocalError("Visual retry count does not match the recorded malformed replies.")
        if report.get("usage") != usage:
            raise LocalError("Visual usage does not match all five completed reviews.")
        passed = not failures
        if (report.get("passed") is not passed or report.get("failed_checks") != failures
                or report.get("status") != ("automated_visual_pass" if passed else "automated_visual_fail")):
            raise LocalError("Visual aggregate contradicts its five completed reviews.")
        if not passed and not allow_rejection:
            raise LocalError("A positive visual check failed.")
        return passed

    def learning_evidence(self, directory, state, milestones, *, require_all=False):
        from llmstack.three_loop.reference.util import digest, tree_hash

        def local_path(value):
            if not isinstance(value, str):
                raise LocalError("Missing controlled L3 evidence path.")
            path = Path(value)
            prefix = Path(self.cpath("work", directory.parent.name, directory.name))
            if not path.is_relative_to(prefix):
                raise LocalError("L3 evidence is outside its controlled run.")
            local = directory / path.relative_to(prefix)
            if local.is_symlink() or not local.resolve().is_relative_to(directory.resolve()):
                raise LocalError("Symlinked L3 evidence refused.")
            return local

        memory = state.get("memory", {})
        entries = memory.get("log", [])
        for milestone in milestones:
            if not require_all and not state["steps"][milestone].get("history"):
                continue
            accepted = [entry for entry in entries if entry.get("milestone") == milestone
                        and entry.get("status") == "accepted"]
            if len(accepted) != 1:
                raise LocalError(f"{milestone} lacks an accepted L3 full-spec check.")
            entry = accepted[0]
            audit_path = local_path(entry.get("audit_path"))
            audit = load(audit_path)
            store = local_path(entry.get("candidate_store"))
            files = {name: (store / name).read_text() for name in inventory(store)}
            if (sha(audit_path) != entry.get("audit_sha256")
                    or audit.get("status") != "accepted" or audit.get("full_spec_checked") is not True
                    or audit.get("milestone") != milestone
                    or audit.get("candidate_store") != entry.get("candidate_store")
                    or audit.get("output_store_sha256") != digest(files)
                    or not any(c.get("role") == "check" and c.get("status") == "completed"
                               for c in audit.get("calls", []))):
                raise LocalError("L3 adoption lacks intact full-spec checker evidence.")
        if memory.get("store") is None and not entries and not require_all:
            return
        store = local_path(memory.get("store"))
        if tree_hash(store) != memory.get("store_sha"):
            raise LocalError("Active L3 memory differs from the accepted store.")

    def managed_session(self, name, stage, controller, model, *, live=None, owner=None, stopped=False):
        """Bind saved and live observations to the one session launched for this job."""
        from llmstack.managed_config import digest as config_digest
        cfg = load(controller / "llmstack_config.json")
        saved = load(self.root / "state" / (name + "-" + stage) / "session.json")
        identity = model["native_preflight"]["identity"]
        if (not isinstance(saved.get("session_id"), str) or not saved["session_id"]
                or type(saved.get("manager_pid")) is not int or saved["manager_pid"] <= 0
                or type(saved.get("manager_create_time")) not in (int, float)
                or not math.isfinite(saved["manager_create_time"]) or saved["manager_create_time"] <= 0):
            raise LocalError("Missing owned managed session identity.")
        observed_owner = {key: saved[key] for key in ("session_id", "manager_pid", "manager_create_time")}
        if owner is not None and observed_owner != owner:
            raise LocalError("Managed session ownership changed.")
        for record in (saved,) if live is None else (saved, live):
            if (any(record.get(key) != value for key, value in observed_owner.items())
                    or record.get("model") != cfg["active_model"]
                    or record.get("native_api_model") != model["host_model"]["api_model"]
                    or record.get("config_path") != self.cpath("work", f"controller-{name}", "llmstack_config.json")
                    or record.get("config_sha256") != config_digest(cfg)
                    or record.get("backend") != "omlx" or record.get("backend_ownership") != "external"
                    or not same_identity(self.record_identity(record), identity)
                    or record.get("generation_state_uncertain") is not False
                    or record.get("external_state_uncertain", False) is not False
                    or record.get("activity") is not None
                    or record.get("in_flight", False) is not False
                    or owner is not None and record.get("in_flight") is not False
                    or record.get("probing", False) is not False):
                raise LocalError("Managed session is unowned, busy, or uncertain.")
        if live is not None and (live.get("configuration_current") is not True
                                 or live.get("phase") not in {"listening", "not_ready", "ready"}):
            raise LocalError("Managed session is not safely idle on its frozen configuration.")
        if stopped and (saved.get("phase") != "stopped" or not saved.get("ended_at")
                        or type(saved.get("exit_code")) is not int or saved["exit_code"] != 0
                        or saved.get("external_state_uncertain") is not False
                        or saved.get("in_flight") is not False):
            raise LocalError("Managed shutdown did not establish a clean stopped session.")
        return observed_owner

    def settled_job(self, work, stage, controller, owner, returncode):
        """A child exit is insufficient: both durable reservations must be settled."""
        from llmstack.managed_config import digest as config_digest
        cfg = load(controller / "llmstack_config.json")
        directory = work / stage
        native = load(directory / "native-budget.json")
        policy = cfg["workflow"]["three_loop"]
        limits = {key: policy[key] for key in
                  ("max_attempts", "max_native_calls", "max_total_tokens", "max_run_seconds")}
        contract = {"model": cfg["active_model"], "policy": policy,
                    "context_tokens": cfg["session"]["context_tokens"], "output_tokens": cfg["session"]["output_tokens"]}
        fingerprint = hashlib.sha256(json.dumps(contract, sort_keys=True).encode()).hexdigest()
        if (native.get("schema_version") != 1 or native.get("contract") != fingerprint
                or native.get("config_sha256") != config_digest(cfg)
                or "pending" not in native or native["pending"] is not None or native.get("active") is not False):
            raise LocalError("Job completion does not prove a settled native budget.")
        if not (directory / "ledger.json").exists():
            return self.rejected_readiness(work, stage, controller, owner, returncode, native)
        roles, runtime, state, summary = (load(directory / filename) for filename in
                                        ("ledger.json", "runtime.json", "state.json", "summary.json"))
        if (roles.get("schema_version") != 1 or roles.get("limits") != limits
                or "pending" not in roles or roles["pending"] is not None
                or not isinstance(roles.get("entries"), list)
                or any(not isinstance(entry, dict) or entry.get("uncertain", False) is not False
                       for entry in roles["entries"])
                or runtime.get("session_id") != owner["session_id"]
                or runtime.get("config_sha256") != config_digest(cfg)
                or runtime.get("model") != cfg["active_model"]
                or state.get("status") not in {"completed", "escalated", "budget_exhausted",
                                               "learning_failed", "verification_failed", "blocked"}
                or summary.get("status") != state.get("status")
                or (state["status"] == "completed") != (returncode == 0)
                or not isinstance(state.get("steps"), dict) or summary.get("milestones") != state["steps"]
                or not isinstance(summary.get("budget"), dict)
                or "pending" not in summary["budget"] or summary["budget"]["pending"] is not None):
            raise LocalError("Job completion does not prove settled native and role work.")
        return summary

    def rejected_readiness(self, work, stage, controller, owner, returncode, native):
        """Recognize only a proved zero-native readiness rejection before any role existed."""
        from llmstack.managed_config import digest as config_digest
        cfg = load(controller / "llmstack_config.json")
        directory = work / stage
        expected_paths = {"workspace", "native-budget.json", "native-budget.lock"}
        if (stage != "Wordfreq" or returncode != 2
                or {path.name for path in directory.iterdir()} != expected_paths
                or inventory(directory / "workspace") != {}
                or any(type(native.get(key)) is not int or native[key] != 0
                       for key in ("native_calls", "input_tokens", "output_tokens"))):
            raise LocalError("Missing role evidence is not a proved pre-engine readiness rejection.")
        ready = load(work / "relay-ready.json")
        relay_path = self.root / ("host-state-" + work.name) / "relay-state.json"
        relay = load(relay_path)
        status_path = work / "pre-stop-status.json"
        status = load(status_path)
        binding = load(work / "frozen-inputs.json")
        model = next(m for m in self.plan["models"] if m["label"] == binding["model"])
        self.managed_session(work.name, stage, controller, model, live=status, owner=owner)
        counters = status.get("requests", {})
        if (ready.get("authenticated_get") is not True
                or ready.get("relay_state_sha256") != sha(relay_path)
                or ready.get("epoch") != relay.get("epoch") or relay.get("status") != "idle"
                or relay.get("operation_id") is not None
                or not same_identity(ready.get("identity"), model["native_preflight"]["identity"])
                or not same_identity(relay.get("identity"), ready["identity"])
                or status.get("phase") != "not_ready" or status.get("tool_gate_passed") is not False
                or any(type(counters.get(key)) is not int or counters[key] != value for key, value in {
                    "completed": 0, "errors": 1, "rejected": 1, "truncated": 0,
                    "prompt_tokens": 0, "completion_tokens": 0, "usage_reported": 0}.items())):
            raise LocalError("Readiness rejection lacks unchanged relay and gateway evidence.")
        journal = self.root / "state" / (work.name + "-" + stage) / "logs" / ("kowalski-" + owner["session_id"] + ".jsonl")
        if journal.is_symlink() or journal.stat().st_size > 2 * 1024 * 1024:
            raise LocalError("Invalid readiness evidence journal.")
        events = [json.loads(line) for line in journal.read_text().splitlines() if line.strip()]
        if not events or any(not isinstance(event, dict)
                             or event.get("session_id") != owner["session_id"]
                             or event.get("model") != cfg["active_model"]
                             or event.get("config_sha256") != config_digest(cfg) for event in events):
            raise LocalError("Readiness journal does not belong to the owned frozen session.")
        activities = [(index, event) for index, event in enumerate(events) if event.get("event") == "activity"]
        requests = [(index, event) for index, event in enumerate(events) if event.get("event") == "request"]
        starts = [index for index, event in enumerate(events) if event.get("event") == "request_start"]
        gates = [(index, event) for index, event in enumerate(events) if event.get("event") == "tool_gate"]
        if (len(activities) != 2 or len(requests) != 1 or len(starts) != 1 or len(gates) != 1
                or [event.get("state") for _, event in activities] != ["started", "failed"]
                or any(event.get("kind") != "loop" for _, event in activities)
                or not isinstance(activities[0][1].get("activity_id"), str)
                or not activities[0][1]["activity_id"]
                or activities[0][1]["activity_id"] != activities[1][1].get("activity_id")
                or requests[0][1].get("status") != "error" or requests[0][1].get("submitted") is not False
                or type(requests[0][1].get("http_status")) is not int
                or not 400 <= requests[0][1]["http_status"] < 500
                or gates[0][1].get("passed") is not False
                or not activities[0][0] < starts[0] < requests[0][0] < gates[0][0] < activities[1][0]):
            raise LocalError("Readiness journal does not prove one settled pre-submission rejection.")
        return {"status": "preflight_failed", "reason": "readiness_rejected_before_roles",
                "native_calls": 0, "role_calls": 0, "session_id": owner["session_id"],
                "evidence_sha256": {"gateway_journal": sha(journal), "native_budget": sha(directory / "native-budget.json"),
                                    "pre_stop_status": sha(status_path), "relay_state": sha(relay_path)},
                "scope": "Failed readiness only; no role or acceptance evidence was created."}

    def run_job(self, model, stage, previous=None, round_=1, hints=(), seed_from=None, seed_source=None, *,
                inherited=None, prior=()):
        """inherited: the previous stage's debt record; prior: this stage's earlier failed rounds (technical-debt basis)."""
        self.check_environment()
        name, work, controller, fixture, host, frozen = self.setup(model, stage, previous, round_, hints, seed_from, seed_source,
                                                                   **({"inherited": inherited} if inherited else {}))
        self.result["last_stage"] = {"model": model["label"], "stage": stage, "round": round_, "work": str(work)}
        self.save()
        expected, pinned = model["native_preflight"]["settings"], model["native_preflight"]["identity"]
        relay = serve = None
        shutdown_settled = loop_started = False
        env = {"PYTHONPATH": str(controller)}
        def verify_frozen():
            self.frozen()
            if inventory(controller) != frozen["controller"] or inventory(fixture) != frozen["fixture"]:
                raise LocalError("Frozen job controller or acceptance inputs changed.")
        verify_frozen()
        with (work / "launch.json").open("x") as stream:
            json.dump({"at": time.time(), "worker_pid": os.getpid(), "native_identity": pinned}, stream)
        try:
            if self.backend == "docker":
                # The container reaches oMLX only through this host relay; the local backend talks to oMLX directly.
                self.require_relay_port_free()
                relay = self.command([self.plan["python"], "-m", "llmstack.omlx_host", "--model-config", controller / "host-model.json",
                                      "--relay-key-file", self.root / "client-secret/relay.key", "--state-dir", host,
                                      "--port", "8766", "--audit-log", work / "relay-audit.jsonl"],
                                     log=work / "relay.log", background=True, env=env)
                self.relay_ready(relay, host, controller, model, work / "relay-ready.json")
            argv, extra = self.exec_argv(name, "python", "-m", "llmstack", "serve")
            serve = self.command(argv, log=work / "gateway.log", background=True, **extra)
            deadline = time.monotonic() + 330
            while True:
                if serve.poll() is not None:
                    raise LocalError("Managed server exited during startup.")
                argv, extra = self.exec_argv(name, "python", "-m", "llmstack", "status")
                code = self.command(argv, log=work / "status.json", check=False, **extra)
                if code == 0:
                    status = load(work / "status.json")
                    if status.get("generation_state_uncertain") is not False or status.get("in_flight") is not False:
                        raise LocalError("Managed server is uncertain or already busy.")
                    if status.get("phase") in {"listening", "not_ready", "ready"}:
                        owner = self.managed_session(name, stage, controller, model, live=status)
                        break
                    if status.get("phase") in {"failed", "stopped", "configuration_changed"}:
                        raise LocalError("Managed startup failed.")
                if time.monotonic() > deadline:
                    raise LocalError("Managed startup deadline exceeded.")
                time.sleep(2)
            # Blocking child: all repair attempts and verification belong to Kowalski.
            loop_started = True
            argv, extra = self.exec_argv(name, "python", "-m", "llmstack", "loop")
            code = self.command(argv, log=work / "loop-console.json", check=False, **extra)
            write_json(work / "loop-exit.json", {"returncode": code})
            argv, extra = self.exec_argv(name, "python", "-m", "llmstack", "status")
            self.command(argv, log=work / "pre-stop-status.json", **extra)
            self.managed_session(name, stage, controller, model, live=load(work / "pre-stop-status.json"), owner=owner)
            summary = self.settled_job(work, stage, controller, owner, code)
            verify_frozen()
            native_guard(self.root, model["host_model"], expected, pinned)
            argv, extra = self.exec_argv(name, "python", "-m", "llmstack", "stop")
            self.command(argv, log=work / "stop.json", **extra)
            if serve.wait(timeout=45) != 0:
                raise LocalError("Managed server exited unsuccessfully; shutdown is not settled.")
            serve = None
            self.managed_session(name, stage, controller, model, owner=owner, stopped=True)
            summary = self.settled_job(work, stage, controller, owner, code)
            verify_frozen()
            native_guard(self.root, model["host_model"], expected, pinned)
            shutdown_settled = True
            if code:
                found, why = None, None
                if self.profile == "spark" and debt_policy.enabled(self.plan.get("debt")):
                    found, why = debt_policy.propose(stage, STAGES, summary, (inherited or {}).get("ids", ()), list(prior),
                                                     self.debt_limits())
                if found is None:
                    return {"status": "failed", "stage": stage, "work": str(work), "returncode": code, "summary": summary,
                            **({"debt_refused": why} if self.profile == "spark" and debt_policy.enabled(self.plan.get("debt")) else {})}
                carrying = {**found, "basis": list(prior)[-(debt_policy.CONSTANT_ROUNDS - 1):], "job_status": "escalated"}
            else:
                carrying = ({"ids": inherited["ids"], "carried": inherited["ids"], "opened": [], "basis": [],
                             "job_status": "completed"} if inherited else None)
            accepted = self.accepted(work, stage, debt=carrying)
            self.retire(relay, host); relay = None
            if self.profile == "spark" and stage != "Wordfreq":
                argv, extra = self.exec_argv(name, "node", self.cpath("work", f"controller-{name}", "capture-vision.mjs"),
                                             "--game", self.cpath("work", name, stage, "product"),
                                             "--out", self.cpath("work", name, f"{stage}-vision-capture"),
                                             "--stage", stage, "--negative-control")
                self.command(argv, log=work / "capture.log", **extra)
                native_guard(self.root, model["host_model"], expected, pinned)
                visual_code = self.command([self.plan["python"], "-m", "llmstack.tools.check_spark_capture",
                              "--model-config", controller / "visual-host-model.json", "--capture-manifest",
                              work / (stage + "-vision-capture/manifest.json"), "--output-dir", work / (stage + "-vision-review"),
                              "--relay-state", host / "relay-state.json",
                              *(["--malformed-retries", str(self.plan["visual_retries"])] if self.plan.get("visual_retries") else [])],
                              env=env, log=work / "vision-console.json", check=False)
                write_json(work / "vision-exit.json", {"returncode": visual_code})
                native_guard(self.root, model["host_model"], expected, pinned)
                passed = self.visual_evidence(work, stage, controller, model["label"], allow_rejection=True)
                capture = load(work / (stage + "-vision-capture/manifest.json"))
                if (visual_code != (0 if passed else 1)
                        or capture["workspace_sha256"] != self.helper.browser_tree_hash(work / stage / "product")):
                    raise LocalError("Visual exit or captured product differs from the completed review.")
                verify_frozen()
                outcome = {**accepted, "status": accepted["status"] if passed else "failed",
                           "visual_sha256": sha(work / (stage + "-vision-review/aggregate.json")),
                           "capture_sha256": sha(work / (stage + "-vision-capture/manifest.json"))}
                if not passed:
                    outcome.pop("debt", None)
                    outcome.update(reason="conclusive_visual_rejection", returncode=visual_code)
                write_json(work / (stage + "-gate.json"), outcome)
                if not passed:
                    return outcome
                self.accepted(work, stage, visual=True, debt=carrying)
            verify_frozen()
            native_guard(self.root, model["host_model"], expected, pinned)
            return accepted
        finally:
            state_path = host / "relay-state.json"
            idle = state_path.exists() and load(state_path).get("status") == "idle"
            # A start-up failure before the managed loop began leaves a relay that never carried a native operation;
            # free its port. After the loop started, unsettled services are always preserved.
            unused = idle and not loop_started and not load(state_path).get("last_completed_operation_id")
            if (shutdown_settled or unused) and relay is not None and relay.poll() is None and idle:
                self.retire(relay, host)
            # Failed settlement preserves both services and evidence. An idle relay
            # alone never authorizes stopping an uncertain managed session.

    @staticmethod
    def require_relay_port_free():
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                # Match HTTPServer reuse policy so a closed predecessor's
                # TIME_WAIT sockets do not look like a live listener.
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind(("127.0.0.1", 8766))
        except OSError:
            raise LocalError("Host relay port 8766 is already occupied; no service was started.") from None

    def relay_ready(self, process, host, controller, model, evidence_path):
        from llmstack.omlx import _request_json
        from llmstack.omlx_relay import OMLXRelayClient
        from llmstack.managed_config import normalize
        self.wait_ready(process, host / "relay-state.json", 30)
        initial = load(host / "relay-state.json")
        if (initial.get("protocol") != "omlx-host-relay-v1" or initial.get("status") != "idle"
                or not isinstance(initial.get("epoch"), str) or not initial["epoch"]
                or initial.get("operation_id") is not None
                or not same_identity(initial.get("identity"), model["native_preflight"]["identity"])):
            raise LocalError("Fresh relay did not establish pinned idle state.")
        # The state file precedes bind(). A reachable socket is only readiness
        # to request authenticated evidence; it never establishes ownership.
        deadline = time.monotonic() + 10
        while True:
            if process.poll() is not None:
                raise LocalError("Fresh relay exited before authenticated readiness.")
            try:
                with socket.create_connection(("127.0.0.1", 8766), timeout=.5):
                    break
            except OSError:
                if time.monotonic() >= deadline:
                    raise LocalError("Fresh relay socket did not become ready.") from None
                time.sleep(.1)
        cfg = normalize(load(controller / "llmstack_config.json"), controller / "llmstack_config.json")
        relay_model = {**cfg["models"][cfg["active_model"]],
                       "api_key_file": str(self.root / "client-secret/relay.key")}
        expected_url = relay_model["base_url"].rstrip("/")[:-3] + "/relay/attestation"
        def observe(url, payload=None, *, token=None, timeout=5):
            if url != expected_url or payload is not None:
                raise LocalError("Startup observation permits only the exact authenticated attestation GET.")
            # Keep the validated container model profile. Only this read-only
            # route uses host loopback, with the shared no-proxy/no-redirect client.
            return _request_json("http://127.0.0.1:8766/relay/attestation", token=token, timeout=timeout)
        client = OMLXRelayClient(relay_model, requester=observe)
        try:
            observed = client.attestation()
        finally:
            client.close()
        current = load(host / "relay-state.json")
        if (process.poll() is not None or current != initial
                or observed.get("epoch") != initial["epoch"]
                or not same_identity(observed.get("identity"), initial["identity"])
                or observed.get("request_state") != "idle" or observed.get("accepting_requests") is not True
                or observed.get("contract_verification_pending") is not False):
            raise LocalError("Authenticated relay does not own the fresh idle epoch.")
        write_json(evidence_path, {"epoch": initial["epoch"], "identity": initial["identity"],
                                  "child_pid": process.pid, "relay_state_sha256": sha(host / "relay-state.json"),
                                  "authenticated_get": True})

    @staticmethod
    def wait_ready(process, state, timeout):
        deadline = time.monotonic() + timeout
        while not state.exists():
            if process.poll() is not None or time.monotonic() > deadline:
                raise LocalError("Relay startup failed or timed out.")
            time.sleep(.2)

    @staticmethod
    def retire(process, host):
        if process is None:  # the local backend has no relay
            return
        if load(host / "relay-state.json").get("status") != "idle":
            raise LocalError("Cannot retire a relay with unsettled native work.")
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGINT)
            process.wait(timeout=15)

    def reused_wordfreq(self, label, spec):
        """Re-verify an accepted Wordfreq run of an earlier batch against that batch's own frozen evidence."""
        batch = spec.get("batch") if isinstance(spec, dict) else None
        if not isinstance(batch, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", batch) or batch == self.plan["name"]:
            raise LocalError("Wordfreq reuse requires the name of an earlier batch.")
        earlier = Worker(self.root / "work" / batch / "manifest.json")
        earlier.frozen()
        recorded = load(earlier.batch / "result.json").get("wordfreq", {}).get(label, {})
        if recorded.get("status") != "accepted" or recorded.get("passed") != 15 or recorded.get("total") != 15:
            raise LocalError("The earlier batch did not accept all 15 Wordfreq checks for this model.")
        work = Path(recorded["work"])
        outcome = earlier.accepted(work, "Wordfreq")
        if outcome != recorded:
            raise LocalError("Earlier Wordfreq evidence differs from its recorded outcome.")
        return {**outcome, "reused_from": batch}

    @staticmethod
    def failure_hints(outcome, round_, generic=False):
        """Bounded observations from a failed round, offered to the next round as data."""
        work, stage = Path(outcome["work"]), outcome["stage"]
        if outcome.get("reason") == "conclusive_visual_rejection":
            aggregate = load(work / (stage + "-vision-review/aggregate.json"))
            seen = "; ".join(f"{c['image_id']} {c['check']}: {c['evidence']}" for c in aggregate.get("failed_checks", [])[:6])
            return [f"Round {round_}: every automated test passed, but the independent screenshot review rejected the page ({seen[:900]}). "
                    "A frequent cause is a renderer or module that is defined but never loaded or never called; the canvas must be "
                    "painted on every frame while playing and the title overlay must still show the board behind it."]
        results = ((outcome.get("summary") or {}).get("final_verification") or {}).get("results") or []
        failing = [r for r in results if not r.get("pass")]
        listed = "; ".join(f"{r.get('id')}: {str(r.get('message', ''))[:140]}" for r in failing[:8])
        return [f"Round {round_} stopped with {len(results) - len(failing)} of {len(results)} checks passing. Still failing: {listed or 'unknown'}. "
                + ("" if generic else "Check that every module is loaded by index.html and called by the game loop before debugging its internals.")]

    def round_seed_mode(self):
        return ROUND_SEED_MODES[self.plan.get("round_seed", "predecessor")]

    def _host_path(self, container_path):
        return self.from_recorded(container_path)

    def checkpoint_candidate(self, outcome, require_progress=True, milestone=None):
        """(candidate, None) for the best checkpoint of a failed loop round, or (None, why it cannot seed a round).

        Every check is independent: the evidence digest, the snapshot tree hash, no failing row of an earlier
        milestone, and measurable progress over the predecessor's initial verification. A visual rejection is never
        reseeded: its tests already pass, so the next round would accept it with no attempt and be rejected again.

        require_progress=False (a resumed batch) also accepts a round that began from an earlier checkpoint and could not
        improve on it: that checkpoint is still the best product there is, and the integrity checks are unchanged."""
        from llmstack.three_loop.reference.util import digest, tree_hash
        work, stage = Path(outcome["work"]), outcome["stage"]
        milestone = milestone or stage  # the project profile keeps every milestone in one run directory
        if stage == "Wordfreq":
            return None, "wordfreq_is_not_reseeded"
        if outcome.get("reason") == "conclusive_visual_rejection":
            return None, "visual_rejection_has_no_failing_tests"
        try:
            step = load(work / stage / "state.json")["steps"][milestone]
            try:
                evidence = json.loads(self._host_path(step["best_evidence"]).read_text())
            except (OSError, ValueError):
                return None, "evidence_hash_mismatch"
            snapshot = self._host_path(step["best_snapshot"])
            if digest(evidence) != step["best_evidence_sha"]:
                return None, "evidence_hash_mismatch"
            if not snapshot.is_dir() or tree_hash(snapshot) != step["best_workspace_sha"]:
                return None, "snapshot_hash_mismatch"
            # Debt this job inherited (2.14) is expected to keep failing; any other earlier-milestone failure is a regression.
            try:
                inherited = set((load(work / "frozen-inputs.json").get("debt_inherited") or {}).get("ids") or ())
            except (OSError, ValueError, LocalError):
                inherited = set()
            if any(row.get("milestone") != milestone and row.get("id") not in inherited for row in step["best_failing"]):
                return None, "earlier_milestone_failure"
            if step["best_passed"] >= step["total"]:
                return None, "nothing_left_to_fix"
            initial = json.loads((work / stage / "episodes" / milestone / "initial_verify.json").read_text())
            if require_progress and step["best_passed"] <= sum(1 for row in initial["results"] if row["pass"]):
                return None, "no_progress_over_predecessor"
            return {"snapshot": snapshot, "passed": step["best_passed"], "total": step["total"],
                    "snapshot_sha": step["best_workspace_sha"], "evidence_sha": step["best_evidence_sha"]}, None
        except (OSError, KeyError, ValueError, TypeError):
            return None, "checkpoint_state_unreadable"

    def best_failed_seed(self, outcome, require_progress=True, milestone=None):
        return self.checkpoint_candidate(outcome, require_progress, milestone)[0]

    def job_metrics(self, outcome, stage, milestone=None):
        """Measurement only (never read back by the runner); None when the job left no evidence on disk."""
        work = Path(outcome["work"])
        if not (work / stage / "state.json").is_file() and not (work / stage / "summary.json").is_file():
            return None
        try:
            binding = load(work / "frozen-inputs.json") if (work / "frozen-inputs.json").is_file() else {}
            return run_metrics.stage_metrics(work, stage, milestone=milestone, round_seed=self.plan.get("round_seed"),
                                             l3_seed=(binding.get("l3_seed") or {}).get("version"),
                                             controller_revision=CONTROLLER_REVISION)
        except (OSError, ValueError, KeyError, TypeError, LocalError):
            return None

    def project_job_metrics(self, outcome, entry, milestones):
        """Metrics of one project job, keyed for result.json: the stalled milestone under the job's name; for a job that completed
        (no stalled milestone) every milestone it made attempts on, under `<job>:<milestone>`."""
        job = Path(outcome["work"]).name
        if entry["milestone"]:
            metrics = self.job_metrics(outcome, PROJECT_STAGE, milestone=entry["milestone"])
            return {job: metrics} if metrics is not None else {}
        measured = ((f"{job}:{name}", self.job_metrics(outcome, PROJECT_STAGE, milestone=name)) for name in milestones)
        return {key: metrics for key, metrics in measured if metrics is not None and metrics["attempts"]}

    def promote_job(self, model, stage, round_, outcome):
        """Promote lessons a finished job adopted itself to the cross-run L3 library (never for blocked outcomes)."""
        if self.plan.get("l3_carry") is not True:
            return None
        work = Path(outcome["work"])
        try:
            summary = load(work / stage / "summary.json")
        except (OSError, ValueError, LocalError):
            return None
        reason = str(summary.get("reason") or "")
        # A debt stage that completed (inherited debt only) adopted its lessons through the full pipeline; one that
        # escalated (opened debt) only has failure observations.
        accepted = outcome["status"] == "accepted" or (outcome["status"] == "accepted_with_debt"
                                                       and summary.get("status") == "completed")
        failed_kind = outcome.get("reason") == "conclusive_visual_rejection" or reason.split(":")[-1] in (
            "stagnation", "attempt_budget_exhausted", "turn_budget_no_edits")
        if not accepted and not failed_kind:
            return None
        memory = summary.get("memory") or {}
        seed = memory.get("seed") or {}
        candidate = None
        learned = memory.get("failure_learning") or {}
        if not accepted and learned.get("status") == "accepted":
            candidate = learned.get("candidate_store")
        elif memory.get("store") and memory["store"] not in seed.get("stores", []):
            candidate = memory["store"]
        if not candidate:
            return None
        store = self.from_recorded(candidate)
        project = load(self.root / "fixtures" / work.name / stage / "threeloop.json")["project"]
        entry = self.library.promote(project, model["label"], store, batch=self.plan["name"], job=work.name, stage=stage,
                                     round=round_, gate="accepted" if accepted else "failed_round",
                                     controller_revision=CONTROLLER_REVISION, parent_version=seed.get("version") or None)
        self.result.setdefault("l3", []).append({k: entry[k] for k in ("version", "gate", "stage", "round", "store_sha")})
        self.save()
        return entry

    def debt_round(self, outcome, stage, round_):
        """What a failed loop round contributes to a technical-debt basis (None when it cannot)."""
        summary = outcome.get("summary") or {}
        failing = debt_policy.failing_ids(summary.get("final_verification"))
        if summary.get("status") != "escalated" or not failing:
            return None
        return {"round": round_, "work": outcome["work"], "failing": failing,
                "summary_sha256": sha(Path(outcome["work"]) / stage / "summary.json")}

    def run_with_recovery(self, model, stage, previous=None, initial_best=None, inherited=None):
        """A failed stage (stagnation or a visual rejection) is retried as a fresh round up to plan.max_rounds.

        With plan.debt, a stage whose failing criteria stay the same across consecutive rounds may close as
        accepted_with_debt (see llmstack.three_loop.debt). Infrastructure or uncertain-native-state errors are not
        failures of the work and still stop the batch."""
        rounds, hints, best, fallback, basis = [], [], initial_best, None, []
        for round_ in range(1, self.plan.get("max_rounds", 1) + 1):
            # An explicit resume seeds the first round; later rounds follow round_seed.
            seeded = best if ((self.round_seed_mode() == "best_checkpoint" and round_ > 1)
                              or (round_ == 1 and initial_best)) else None
            if seeded:
                seed_source = {"kind": "best_checkpoint", "round": seeded["round"], "snapshot_sha": seeded["snapshot_sha"],
                               "evidence_sha": seeded["evidence_sha"], "fallback_reason": None}
            elif "round_seed" in self.plan:
                seed_source = {"kind": "predecessor", "round": None, "snapshot_sha": None, "evidence_sha": None,
                               "fallback_reason": fallback if round_ > 1 and self.round_seed_mode() == "best_checkpoint" else None}
            else:
                seed_source = None
            origin = (f"round {seeded['round']}" if isinstance(seeded["round"], int) else seeded["round"]) if seeded else ""
            round_hints = hints + ([f"This round starts from the best product of {origin} "
                                    f"({seeded['passed']} of {seeded['total']} checks passing). Treat the existing code as your starting "
                                    "point: read it before editing, keep passing checks passing, and make small, separate edits."]
                                   if seeded else [])
            outcome = self.run_job(model, stage, previous, round_, round_hints, seeded["snapshot"] if seeded else None,
                                   seed_source, **({"inherited": inherited, "prior": list(basis)}
                                                   if debt_policy.enabled(self.plan.get("debt")) else {}))
            self.promote_job(model, stage, round_, outcome)
            metrics = self.job_metrics(outcome, stage)
            if metrics is not None:
                # Kept beside, not inside, the outcome: outcomes are compared with the gate evidence on disk.
                self.result.setdefault("metrics", {})[Path(outcome["work"]).name] = metrics
                self.save()
            if outcome["status"] in ACCEPTED:
                return {**outcome, "recovered_after": rounds} if rounds else outcome
            entry = self.debt_round(outcome, stage, round_) if debt_policy.enabled(self.plan.get("debt")) else None
            basis = basis + [entry] if entry else []
            rounds.append({"round": round_, "status": outcome["status"], "reason": outcome.get("reason"),
                           "work": outcome["work"],
                           "seeded_from": origin or None})
            candidate, reason = self.checkpoint_candidate(outcome)
            if candidate and (best is None or candidate["passed"] >= best["passed"]):
                best = {**candidate, "round": round_}
            if best is None:
                fallback = reason or "no_failed_round_checkpoint"
            hints = (hints + self.failure_hints(outcome, round_))[-2:]
            self.result.setdefault("recovery", []).append({"model": model["label"], "stage": stage, **rounds[-1]})
            self.save()
        return {**outcome, "rounds": rounds} if len(rounds) > 1 else outcome

    def resume_state(self, model):
        """Re-verify the accepted stages of the resumed batch and find the best failed product of its first failed stage."""
        label, earlier = model["label"], self.resumed_worker()
        batch = self.plan["resume_from"]["batch"]
        rows = load(earlier.batch / "result.json").get("spark", {}).get(label, [])
        done, failed, open_ids = [], None, set()
        for row in rows:
            if row.get("status") not in ACCEPTED:
                failed = row
                break
            work = Path(row["work"])
            record = row.get("debt")
            if (row["status"] == "accepted_with_debt") != (record is not None) or (
                    record is not None and not set(record.get("carried", ())) <= open_ids):
                raise LocalError("Resumed stage debt does not follow from the previous stage.")
            # A stage this batch itself reused from an older batch is re-verified against that older batch's frozen evidence.
            origin = row.get("reused_from") or batch
            owner = earlier if origin == batch else self.lineage_worker(origin)
            outcome = owner.accepted(work, row["stage"], visual=True, debt=record)
            open_ids = set((outcome.get("debt") or {}).get("ids", ()))
            if outcome["work"] != row["work"]:
                raise LocalError("Resumed stage evidence points to a different product.")
            self.__dict__.setdefault("_lineage_batches", set()).add(origin)
            done.append({**outcome, "reused_from": origin})
        if [o["stage"] for o in done] != list(STAGES[:len(done)]):
            raise LocalError("The resumed batch has no accepted Spark stage prefix to build on.")
        if failed is None and len(done) < len(STAGES):
            # The batch stopped (blocked) before recording the failed stage's own row; the rounds it did finish are still
            # recorded one by one under "recovery", each only after its job had settled.
            earlier_result = load(earlier.batch / "result.json")
            recorded = sorted((e for e in earlier_result.get("recovery", [])
                               if e.get("model") == label and e.get("stage") == STAGES[len(done)]),
                              key=lambda e: e.get("round", 0))
            # A round that was running when the batch stopped is not in "recovery"; its best checkpoint is still a product on
            # disk and checkpoint_candidate() re-checks its evidence and tree hash. Nothing of that job is replayed.
            interrupted = earlier_result.get("last_stage") or {}
            if (interrupted.get("model") == label and interrupted.get("stage") == STAGES[len(done)]
                    and interrupted.get("work") and all(e.get("work") != interrupted["work"] for e in recorded)):
                recorded.append({"round": interrupted.get("round", len(recorded) + 1), "work": interrupted["work"], "reason": None})
            if recorded:
                failed = {"stage": STAGES[len(done)], "work": recorded[-1]["work"],
                          "rounds": [{"work": e["work"], "reason": e.get("reason")} for e in recorded]}
        best, records = None, []
        if failed:
            records = failed.get("rounds") or [{"work": failed["work"], "reason": failed.get("reason")}]
        for number, record in enumerate(records, 1):
            candidate = self.best_failed_seed({"status": "failed", "stage": failed["stage"], "work": record["work"],
                                               "reason": record.get("reason")}, require_progress=False)
            if candidate and (best is None or candidate["passed"] >= best["passed"]):
                best = {**candidate, "round": f"{batch} round {number}"}
        return done, best

    # ---- the project profile: one job covers every milestone; rounds, checkpoints and debt follow the escalated milestone ----

    def project_entry(self, outcome, round_):
        """What the batch records about one project job: enough to justify debt or resume without re-deriving it."""
        work = Path(outcome["work"])
        summary_path = work / PROJECT_STAGE / "summary.json"
        summary = load(summary_path) if summary_path.is_file() else {}
        status = summary.get("status") or outcome["status"]
        steps = summary.get("milestones", {})
        reason_milestone = str(summary.get("reason", "")).split(":")[0]
        milestone = (reason_milestone if reason_milestone in steps
                     else next((name for name, step in steps.items() if step.get("status") != "accepted"), None))
        return {"round": round_, "work": str(work), "status": status, "milestone": milestone,
                "failing": debt_policy.failing_ids(summary.get("final_verification")),
                "summary_sha256": sha(summary_path) if summary_path.is_file() else None}

    def run_project(self):
        self.result["project"] = {}
        for model in self.plan["models"]:
            self.result["project"][model["label"]] = self.run_project_model(model)
            self.save()
        outcomes = list(self.result["project"].values())
        complete = all(outcome["status"] in ACCEPTED for outcome in outcomes)
        owing = complete and any(outcome["status"] == "accepted_with_debt" for outcome in outcomes)
        self.result["status"] = ("completed_with_debt" if owing else "completed") if complete else "bounded_failure"
        return 0 if complete and not owing else 3 if owing else 2

    def run_project_model(self, model):
        from llmstack.three_loop.reference.util import digest, tree_hash
        label, cap = model["label"], self.plan.get("max_rounds", 1)
        milestones = list(self.project_milestones(Path(self.plan["project"]["config"]).parent))
        seed, seed_source, link = None, None, None
        if self.plan.get("resume_from"):
            seed, seed_source, link = self.resume_project_state(model)
        entries = self.result.setdefault("project_jobs", {}).setdefault(label, [])
        chain, best, hints, here, last_milestone = [], None, [], 0, None
        outcome = {"status": "failed", "stage": PROJECT_STAGE, "work": None}
        for number in range(1, cap * len(milestones) + 2):
            inherited = {"ids": link["ids"], "link": link} if link else None
            outcome = self.run_job(model, PROJECT_STAGE, None, number, hints, seed["snapshot"] if seed else None, seed_source,
                                   **({"inherited": inherited} if inherited else {}))
            self.promote_job(model, PROJECT_STAGE, number, outcome)
            entry = self.project_entry(outcome, number)
            entries.append(entry)
            self.result.setdefault("metrics", {}).update(self.project_job_metrics(outcome, entry, milestones))
            self.save()
            if outcome["status"] in ACCEPTED:
                return {**outcome, "rounds": len(entries)}
            milestone = entry["milestone"]
            if chain and chain[-1]["milestone"] != milestone:
                chain, best = [], None
            if (entry["status"] == "escalated" and milestone and debt_policy.enabled(self.plan.get("debt"))):
                found, _why = debt_policy.propose(milestone, milestones, outcome["summary"], (link or {}).get("ids", ()),
                                                  [{"failing": item["failing"]} for item in chain], self.debt_limits(milestones))
                if found:
                    product = Path(outcome["work"]) / PROJECT_STAGE / "product"
                    link = {"ids": found["ids"], "opened": found["opened"], "carried": found["carried"], "from": entry["work"],
                            "summary_sha256": entry["summary_sha256"], "basis": chain[-(debt_policy.CONSTANT_ROUNDS - 1):],
                            "milestone": milestone}
                    entry["link_opened"] = link
                    seed = {"snapshot": product, "round": number}
                    seed_source = {"kind": "debt_continuation", "round": number, "snapshot_sha": tree_hash(product),
                                   "evidence_sha": digest(outcome["summary"].get("final_verification")), "fallback_reason": None}
                    chain, best, hints, here, last_milestone = [], None, [], 0, milestone
                    self.save()
                    continue
            chain.append({"round": number, "work": entry["work"], "summary_sha256": entry["summary_sha256"],
                          "failing": entry["failing"], "milestone": milestone})
            here = here + 1 if last_milestone == milestone else 1
            last_milestone = milestone
            if here >= cap:
                break
            candidate, reason = self.checkpoint_candidate(outcome, milestone=milestone) if milestone else (None, "no_milestone")
            if candidate and (best is None or candidate["passed"] >= best["passed"]):
                best = {**candidate, "round": number}
            if self.round_seed_mode() == "best_checkpoint" and best:
                seed = best
                seed_source = {"kind": "best_checkpoint", "round": best["round"], "snapshot_sha": best["snapshot_sha"],
                               "evidence_sha": best["evidence_sha"], "fallback_reason": None}
            elif self.round_seed_mode() == "best_checkpoint":
                seed_source = {"kind": "predecessor", "round": None, "snapshot_sha": None, "evidence_sha": None,
                               "fallback_reason": reason or "no_failed_round_checkpoint"}
            hints = (hints + self.failure_hints(outcome, number, generic=True))[-2:]
            self.result.setdefault("recovery", []).append({"model": label, "stage": PROJECT_STAGE, "round": number,
                                                           "status": outcome["status"], "milestone": milestone,
                                                           "work": outcome["work"]})
            self.save()
        return {**outcome, "status": "failed", "rounds": len(entries)}

    def resume_project_state(self, model):
        """(seed, seed_source, debt link) to continue the first unfinished project of the resumed batch."""
        from llmstack.three_loop.reference.util import digest, tree_hash
        label, earlier = model["label"], self.resumed_worker()
        recorded = load(earlier.batch / "result.json")
        if ((recorded.get("project") or {}).get(label) or {}).get("status") in ACCEPTED:
            raise LocalError("The resumed batch already completed this project; there is nothing to continue.")
        entries = list((recorded.get("project_jobs") or {}).get(label, []))
        interrupted = recorded.get("last_stage") or {}
        if (interrupted.get("model") == label and interrupted.get("stage") == PROJECT_STAGE and interrupted.get("work")
                and all(entry["work"] != interrupted["work"] for entry in entries)):
            # The job that was running when the batch stopped: its checkpoint is still on disk and is hash-checked below.
            entries.append({"round": interrupted.get("round", len(entries) + 1), "work": interrupted["work"], "status": None,
                            "milestone": None, "failing": [], "summary_sha256": None})
        if not entries:
            return None, None, None
        last = entries[-1]
        work = Path(last["work"])
        owner = self.owner_of(work, label)
        _, binding = self.project_job_evidence(work, label)
        link = last.get("link_opened") or binding.get("debt_inherited")
        if link:
            self.verify_debt_link(link, label)
        state = load(work / PROJECT_STAGE / "state.json")
        if last.get("link_opened"):
            product = work / PROJECT_STAGE / "product"
            if not product.is_dir() or tree_hash(product) != state.get("workspace_sha"):
                raise LocalError("The product that carries the opened debt differs from its verified tree.")
            return ({"snapshot": product, "round": last["round"]},
                    {"kind": "debt_continuation", "round": last["round"], "snapshot_sha": tree_hash(product),
                     "evidence_sha": None, "fallback_reason": None}, link)
        milestone = last.get("milestone") or next((name for name, step in state.get("steps", {}).items()
                                                   if step.get("status") != "accepted"), None)
        candidate, reason = (owner.checkpoint_candidate({"status": "failed", "stage": PROJECT_STAGE, "work": str(work)},
                                                        require_progress=False, milestone=milestone)
                             if milestone else (None, "no_milestone"))
        if not candidate:
            return None, {"kind": "predecessor", "round": None, "snapshot_sha": None, "evidence_sha": None,
                          "fallback_reason": reason}, link
        return ({**candidate, "round": f"{earlier.plan['name']} round {last['round']}"},
                {"kind": "best_checkpoint", "round": f"{earlier.plan['name']} round {last['round']}",
                 "snapshot_sha": candidate["snapshot_sha"], "evidence_sha": candidate["evidence_sha"], "fallback_reason": None}, link)

    def run(self):
        self.save()
        try:
            self.frozen()
            if self.profile == "project":
                return self.run_project()
            # The user requires BOTH simple examples before ANY Spark run.
            reuse = self.plan.get("reuse_wordfreq") or {}
            for model in self.plan["models"]:
                if model["label"] in reuse:
                    outcome = self.reused_wordfreq(model["label"], reuse[model["label"]])
                else:
                    outcome = self.run_with_recovery(model, "Wordfreq")
                self.result["wordfreq"][model["label"]] = outcome
                self.save()
            if not all(r["status"] == "accepted" for r in self.result["wordfreq"].values()):
                self.result.update(status="smoke_failed", reason="Spark blocked until every selected Wordfreq run passes")
                return 2
            for model in self.plan["models"]:
                previous, initial_best, inherited = None, None, None
                stages = self.result["spark"][model["label"]] = []
                if self.plan.get("resume_from"):
                    done, initial_best = self.resume_state(model)
                    stages.extend(done)
                    if done:
                        previous, inherited = Path(done[-1]["work"]), done[-1].get("debt")
                    self.save()
                for stage in STAGES[len(stages):]:
                    outcome = self.run_with_recovery(model, stage, previous, initial_best,
                                                     **({"inherited": inherited} if inherited else {}))
                    initial_best = None
                    stages.append(outcome)
                    self.save()
                    if outcome["status"] not in ACCEPTED:
                        break
                    previous, inherited = Path(outcome["work"]), outcome.get("debt")
            complete = all(len(rows) == 6 and all(r["status"] in ACCEPTED for r in rows)
                           for rows in self.result["spark"].values())
            # Debt still open at the end is never reported as a plain success.
            owing = complete and any(rows[-1]["status"] == "accepted_with_debt" for rows in self.result["spark"].values())
            self.result["status"] = ("completed_with_debt" if owing else "completed") if complete else "bounded_failure"
            return 0 if complete and not owing else 3 if owing else 2
        except Exception as exc:
            self.result.update(status="blocked", error_type=type(exc).__name__, error=str(exc))
            return 2
        finally:
            self.result["finished_at"] = time.time()
            self.save()


def fork_and_wait(manifest_path):
    path = Path(manifest_path).absolute()
    manifest = validate_manifest(path)
    batch, plan = path.parent, manifest["plan"]
    with (batch / "launch.json").open("x") as stream:
        json.dump({"parent_pid": os.getpid(), "at": time.time(), "manifest_sha256": sha(path)}, stream)
    environment = {**os.environ, "PYTHONPATH": plan["source"], "PYTHONDONTWRITEBYTECODE": "1"}
    argv = [plan["python"], "-m", "llmstack.tools.run_three_loop_validation", "_worker", str(path)]
    with (batch / "worker.log").open("w") as log:
        process = subprocess.Popen(["/bin/zsh", plan["recorder"], shlex.join(argv)], cwd=batch,
                                   env=environment, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        write_json(batch / "worker.json", {"pid": process.pid, "parent_pid": os.getpid(), "argv": argv})
        code = process.wait()
    print(json.dumps({"returncode": code, "result": str(batch / "result.json")}))
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "run", "_worker"))
    parser.add_argument("path", type=Path, help="Plan for prepare; frozen manifest for run")
    args = parser.parse_args(argv)
    if args.action == "prepare":
        prepare(args.path)
        return 0
    if args.action == "run":
        return fork_and_wait(args.path)
    manifest = validate_manifest(args.path)
    batch = args.path.absolute().parent
    if Path(__file__).resolve() != Path(manifest["plan"]["source"]) / "llmstack/tools/run_three_loop_validation.py":
        raise LocalError("Worker must execute its frozen controller source.")
    if load(batch / "launch.json").get("manifest_sha256") != sha(args.path):
        raise LocalError("Worker requires the original one-shot launch record.")
    with (batch / "worker.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with (batch / "worker-start.json").open("x") as stream:
            json.dump({"pid": os.getpid(), "at": time.time()}, stream)
        return Worker(args.path).run()


if __name__ == "__main__":
    raise SystemExit(main())
