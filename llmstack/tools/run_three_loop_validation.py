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

REVISION = "local-three-loop-validation-v1"
IGNORE = {"__pycache__", ".pytest_cache", ".git", "node_modules"}
STAGES = tuple(f"M{i}" for i in range(1, 7))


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
    models = plan.get("models")
    labels = [m.get("label") for m in models if isinstance(m, dict)] if isinstance(models, list) else []
    if (not labels or len(labels) != len(models) or len(set(labels)) != len(labels)
            or not set(labels) <= {"qwen36", "qwen4"}):
        raise LocalError("Use each of the qwen36 and qwen4 profiles at most once, and at least one.")
    resume = plan.get("resume_from")
    if resume is not None and (not isinstance(resume, dict) or set(resume) != {"batch"}
                               or not isinstance(resume["batch"], str)
                               or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", resume["batch"])
                               or resume["batch"] == plan.get("name")):
        raise LocalError("resume_from must name one earlier batch.")
    if plan.get("round_seed", "fresh") not in ("fresh", "best"):
        raise LocalError("round_seed must be fresh or best.")
    rounds = plan.get("max_rounds", 1)
    if type(rounds) is not int or not 1 <= rounds <= 5:
        raise LocalError("max_rounds must be an integer from 1 to 5.")
    for field in ("root", "source", "python", "recorder"):
        if not Path(plan[field]).is_absolute() or not Path(plan[field]).exists():
            raise LocalError(f"Missing absolute {field} path.")
    if not isinstance(plan.get("container"), str) or not plan["container"]:
        raise LocalError("An existing container is required.")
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
        if type(turns) is not int or not 12 <= turns <= 20 or turns != models[0]["config"]["claude"]["max_turns"]:
            raise LocalError("Validation uses fresh conversations capped at one shared turn limit of 12 to 20.")
        context = cfg.get("session", {}).get("context_tokens")
        if context not in (49152, 65536) or context != models[0]["config"]["session"]["context_tokens"]:
            raise LocalError("Models must share one explicit context of 49152 or 65536 tokens.")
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
    check_container(plan["container"])
    observations = [native_guard(root, m["host_model"]) for m in plan["models"]]
    batch.mkdir()
    snapshot = batch / "source"
    snapshot.mkdir()
    copy_tree(source / "llmstack", snapshot / "llmstack")
    copy_tree(source / "examples/three-loop", snapshot / "examples/three-loop")
    # The complete config is frozen, including explicit sampling and reasoning.
    frozen = copy.deepcopy(plan)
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
        self.root, self.source = Path(self.plan["root"]), Path(self.plan["source"])
        self.result = {"revision": REVISION, "status": "running", "wordfreq": {}, "spark": {},
                       "pid": os.getpid(), "started_at": time.time(), "last_stage": None}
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

    def command(self, argv, *, log=None, check=True, background=False, env=None):
        invocation = ["/bin/zsh", self.plan["recorder"], shlex.join(str(a) for a in argv)]
        environment = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "HF_HUB_OFFLINE": "1",
                       "TRANSFORMERS_OFFLINE": "1", **(env or {})}
        with Path(log).open("w") if log else open(os.devnull, "w") as stream:
            if background:
                return subprocess.Popen(invocation, cwd=self.batch, env=environment,
                                        stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
            completed = subprocess.run(invocation, cwd=self.batch, env=environment,
                                       stdout=stream, stderr=subprocess.STDOUT)
        if check and completed.returncode:
            raise LocalError(f"Command failed with status {completed.returncode}; see {log}")
        return completed.returncode

    def docker(self, name, *args):
        return ["docker", "exec", "-w", "/work/controller-" + name,
                "-e", "NODE_PATH=/work/tools/node_modules",
                "-e", "PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH=/usr/bin/chromium",
                "-e", "TIKTOKEN_CACHE_DIR=/work/headroom-runtime/tokenizer-cache",
                "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "HF_HUB_OFFLINE=1",
                "-e", "TRANSFORMERS_OFFLINE=1", "-e", "PYTHONPATH=/work/controller-" + name,
                self.plan["container"], *args]

    def resumed_worker(self):
        batch = (self.plan.get("resume_from") or {}).get("batch")
        if not isinstance(batch, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", batch) or batch == self.plan["name"]:
            raise LocalError("resume_from requires the name of an earlier batch.")
        if getattr(self, "_resumed", None) is None:
            earlier = Worker(self.root / "work" / batch / "manifest.json")
            earlier.frozen()
            self._resumed = earlier
        return self._resumed

    def previous_owner(self, previous, label, prior_stage):
        """The batch whose frozen evidence vouches for a seed product: this one, or the batch being resumed."""
        candidates = [(self.plan["name"], self)]
        if self.plan.get("resume_from"):
            candidates.append((self.plan["resume_from"]["batch"], None))
        for batch, owner in candidates:
            base = f"{batch}-{label}-{prior_stage.lower()}"
            if previous.parent == self.root / "work" and re.fullmatch(re.escape(base) + r"(-r[2-9])?", previous.name):
                return owner or self.resumed_worker()
        raise LocalError("Cross-model or unrelated product seed refused.")

    def job_name(self, label, stage, round_=1):
        return f"{self.plan['name']}-{label}-{stage.lower()}" + ("" if round_ == 1 else f"-r{round_}")

    def setup(self, model, stage, previous=None, round_=1, hints=(), seed_from=None):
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
        for filename in ("prepare_stage.py", "capture-vision.mjs"):
            shutil.copy2(self.source / "examples/three-loop/spark-run-2d" / filename, controller / filename)
        fixture.parent.mkdir(parents=True)
        if stage not in ("Wordfreq", *STAGES) or (stage in ("Wordfreq", "M1")) != (previous is None):
            raise LocalError("Only a same-model accepted predecessor may seed a later Spark stage.")
        owner = None
        if previous is not None:
            owner = self.previous_owner(previous, model["label"], STAGES[STAGES.index(stage) - 1])
        if stage == "Wordfreq":
            copy_tree(self.source / "examples/three-loop/wordfreq", fixture)
        else:
            if previous:
                owner.accepted(previous, STAGES[STAGES.index(stage) - 1], visual=True)
            self.helper.prepare_stage(stage, fixture, previous / STAGES[STAGES.index(stage) - 1] if previous else None,
                                      fixture_root=self.source / "examples/three-loop/spark-run-2d",
                                      guidance_profile="independent-spec-v1")
        if seed_from is not None:
            # Continue from the best product of an earlier failed round instead of the stage's normal seed.
            if stage == "Wordfreq" or not (Path(seed_from) / "index.html").is_file():
                raise LocalError("Round seed must be a product snapshot of a Spark stage.")
            shutil.rmtree(fixture / "seed")
            copy_tree(Path(seed_from), fixture / "seed")
        project = load(fixture / "threeloop.json")
        attempts = 4 if stage == "Wordfreq" else 8
        project["budget"]["max_attempts_per_milestone"] = attempts
        project["agent"].update(execution_mode="claude", tools="Read,Write,Edit,Glob,Grep", per_call_timeout_s=1800)
        project["agent"]["rules"].append(
            "Locate definitions with targeted Grep and Read ranges of at most 40 lines. "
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
        cfg.update(dev_root=f"/work/{name}/{stage}/workspace", log_dir=f"/state/{name}-{stage}/logs",
                   plan_file=f"/work/controller-{name}/unused-plan.json")
        cfg["session"]["state_dir"] = f"/state/{name}-{stage}"
        cfg["claude"].update(max_turns=model["config"]["claude"]["max_turns"], timeout_seconds=1800, read_max_tokens=1500, compaction="disabled",
                             tools=["Read", "Edit", "Write", "Glob", "Grep"])
        cfg["workflow"].update(engine="three_loop", task_timeout_seconds=1800)
        cfg["workflow"]["three_loop"] = {
            "project_config": f"/fixtures/{name}/{stage}/threeloop.json", "run_dir": f"/work/{name}/{stage}",
            "max_attempts": attempts, "max_native_calls": 220 if stage == "Wordfreq" else 400,
            "max_total_tokens": 6000000 if stage == "Wordfreq" else 12000000,
            "max_run_seconds": 3600 if stage == "Wordfreq" else 14400}
        from llmstack.managed_config import normalize
        common = normalize(cfg, controller / "llmstack_config.json")
        if stage != "Wordfreq":
            # Advisory text follows the same validated policy used by Claude and
            # native requests; this does not change any execution or role budget.
            prior_limit = "Native output is limited to 4096 tokens per response."
            rules = project["agent"]["rules"]
            if sum(rule.count(prior_limit) for rule in rules) != 1:
                raise LocalError("Spark output-limit guidance changed; cannot bind it to the common policy.")
            actual_limit = f"Native output is limited to {common['output_tokens']} tokens per response."
            project["agent"]["rules"] = [rule.replace(prior_limit, actual_limit) for rule in rules]
        write_json(fixture / "threeloop.json", project)
        from llmstack.three_loop.reference.config import load as load_project
        from llmstack.three_loop.reference.spec import load as load_spec
        prepared_project = load_project(fixture / "threeloop.json")
        load_spec(prepared_project)
        if (fixture / "preparation.json").exists():
            prep = load(fixture / "preparation.json")
            prep["config_sha256"] = sha(fixture / "threeloop.json")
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
                                                "previous": str(previous) if previous else None})
        return name, work, controller, fixture, host, frozen

    def accepted(self, work, stage, *, visual=False):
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
        milestones = ("M1", "M2", "M3") if stage == "Wordfreq" else STAGES[:STAGES.index(stage) + 1]
        if (summary.get("status") != "completed" or state.get("status") != "completed"
                or set(summary.get("milestones", {})) != set(milestones)
                or any(s.get("status") != "accepted" or s.get("active_attempt") for s in summary["milestones"].values())
                or not rows or not all(r.get("pass") is True for r in rows)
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
        expected_frozen = {**project.frozen(), "seed": tree_hash(project.seed) if project.seed else None,
                           "limits": digest(configured_limits)}
        if limits != configured_limits:
            raise LocalError("Recorded budgets differ from the frozen controller limits.")
        if state.get("frozen") != expected_frozen or project["memory"]["enabled"] is not True:
            raise LocalError("Frozen project configuration or L3 policy differs.")
        baseline = load(directory / "baseline_verify.json")
        matrix = {r["id"]: r["milestone"] for r in baseline.get("results", [])}
        if (state.get("baseline") != {"matrix": matrix, "evidence_sha": digest(baseline)}
                or {r.get("id"): r.get("milestone") for r in rows} != matrix
                or len(rows) != len(matrix)
                or any(r.get("status", "pass") != "pass" for r in rows)):
            raise LocalError("Acceptance test identities differ from the frozen baseline.")
        self.learning_evidence(directory, state, milestones, require_all=stage == "Wordfreq")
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
        else:
            self.helper.verify_previous(directory, stage)
            self.helper._all_pass(final, stage)
        if visual:
            self.visual_evidence(work, stage, controller, binding["model"])
            gate = load(work / (stage + "-gate.json"))
            capture = load(work / (stage + "-vision-capture/manifest.json"))
            review = load(work / (stage + "-vision-review/aggregate.json"))
            if (gate.get("status") != "accepted" or review.get("passed") is not True
                    or review.get("generation_state_uncertain") is not False
                    or review.get("negative_control_passed") is not True or review.get("review_calls") != 5
                    or gate.get("visual_sha256") != sha(work / (stage + "-vision-review/aggregate.json"))
                    or gate.get("capture_sha256") != sha(work / (stage + "-vision-capture/manifest.json"))
                    or review.get("workspace_sha256") != capture.get("workspace_sha256")
                    or capture.get("workspace_sha256") != self.helper.browser_tree_hash(directory / "product")):
                raise LocalError("Complete unchanged visual evidence is required for promotion.")
        return {"status": "accepted", "stage": stage, "passed": len(rows), "total": len(rows),
                "work": str(work), "summary_sha256": sha(directory / "summary.json")}

    def visual_evidence(self, work, stage, controller, model_label, *, allow_rejection=False):
        from llmstack.tools import check_spark_capture as capture
        manifest_path = work / (stage + "-vision-capture/manifest.json")
        manifest, capture_sha, images = capture._manifest(manifest_path)
        review_dir = work / (stage + "-vision-review")
        report = load(review_dir / "aggregate.json")
        model = next(m for m in self.plan["models"] if m["label"] == model_label)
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
        failures = []
        for entry, image in zip(report["reviews"], images):
            filename = image["id"] + ".json"
            if (entry.get("image_id") != image["id"] or entry.get("report") != filename
                    or entry.get("screenshot_sha256") != image["metadata"]["sha256"]
                    or entry.get("negative_control") is not image["negative_control"]):
                raise LocalError("Visual review image evidence is missing or reordered.")
            evidence = load(review_dir / filename)
            verdict = capture._result(evidence, image, model["host_model"]["api_model"], config_sha, stage)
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
                usage[key] += evidence["usage"][key]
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
            prefix = Path("/work") / directory.parent.name / directory.name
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
                    or record.get("config_path") != f"/work/controller-{name}/llmstack_config.json"
                    or record.get("config_sha256") != config_digest(cfg)
                    or record.get("backend") != "omlx" or record.get("backend_ownership") != "external"
                    or not same_identity(record.get("host_backend_identity"), identity)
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

    def run_job(self, model, stage, previous=None, round_=1, hints=(), seed_from=None):
        check_container(self.plan["container"])
        name, work, controller, fixture, host, frozen = self.setup(model, stage, previous, round_, hints, seed_from)
        self.result["last_stage"] = {"model": model["label"], "stage": stage, "round": round_, "work": str(work)}
        self.save()
        expected, pinned = model["native_preflight"]["settings"], model["native_preflight"]["identity"]
        relay = serve = None
        shutdown_settled = False
        env = {"PYTHONPATH": str(controller)}
        def verify_frozen():
            self.frozen()
            if inventory(controller) != frozen["controller"] or inventory(fixture) != frozen["fixture"]:
                raise LocalError("Frozen job controller or acceptance inputs changed.")
        verify_frozen()
        with (work / "launch.json").open("x") as stream:
            json.dump({"at": time.time(), "worker_pid": os.getpid(), "native_identity": pinned}, stream)
        try:
            self.require_relay_port_free()
            relay = self.command([self.plan["python"], "-m", "llmstack.omlx_host", "--model-config", controller / "host-model.json",
                                  "--relay-key-file", self.root / "client-secret/relay.key", "--state-dir", host,
                                  "--port", "8766", "--audit-log", work / "relay-audit.jsonl"],
                                 log=work / "relay.log", background=True, env=env)
            self.relay_ready(relay, host, controller, model, work / "relay-ready.json")
            serve = self.command(self.docker(name, "/usr/local/bin/python", "-m", "llmstack", "serve"),
                                 log=work / "gateway.log", background=True)
            deadline = time.monotonic() + 330
            while True:
                if serve.poll() is not None:
                    raise LocalError("Managed server exited during startup.")
                code = self.command(self.docker(name, "/usr/local/bin/python", "-m", "llmstack", "status"),
                                    log=work / "status.json", check=False)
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
            code = self.command(self.docker(name, "/usr/local/bin/python", "-m", "llmstack", "loop"),
                                log=work / "loop-console.json", check=False)
            write_json(work / "loop-exit.json", {"returncode": code})
            self.command(self.docker(name, "/usr/local/bin/python", "-m", "llmstack", "status"),
                         log=work / "pre-stop-status.json")
            self.managed_session(name, stage, controller, model, live=load(work / "pre-stop-status.json"), owner=owner)
            summary = self.settled_job(work, stage, controller, owner, code)
            verify_frozen()
            native_guard(self.root, model["host_model"], expected, pinned)
            self.command(self.docker(name, "/usr/local/bin/python", "-m", "llmstack", "stop"), log=work / "stop.json")
            if serve.wait(timeout=45) != 0:
                raise LocalError("Managed server exited unsuccessfully; shutdown is not settled.")
            serve = None
            self.managed_session(name, stage, controller, model, owner=owner, stopped=True)
            summary = self.settled_job(work, stage, controller, owner, code)
            verify_frozen()
            native_guard(self.root, model["host_model"], expected, pinned)
            shutdown_settled = True
            if code:
                return {"status": "failed", "stage": stage, "work": str(work), "returncode": code,
                        "summary": summary}
            accepted = self.accepted(work, stage)
            self.retire(relay, host); relay = None
            if stage != "Wordfreq":
                self.command(self.docker(name, "node", f"/work/controller-{name}/capture-vision.mjs",
                                         "--game", f"/work/{name}/{stage}/product", "--out", f"/work/{name}/{stage}-vision-capture",
                                         "--stage", stage, "--negative-control"), log=work / "capture.log")
                native_guard(self.root, model["host_model"], expected, pinned)
                visual_code = self.command([self.plan["python"], "-m", "llmstack.tools.check_spark_capture",
                              "--model-config", controller / "visual-host-model.json", "--capture-manifest",
                              work / (stage + "-vision-capture/manifest.json"), "--output-dir", work / (stage + "-vision-review"),
                              "--relay-state", host / "relay-state.json"], env=env, log=work / "vision-console.json", check=False)
                write_json(work / "vision-exit.json", {"returncode": visual_code})
                native_guard(self.root, model["host_model"], expected, pinned)
                passed = self.visual_evidence(work, stage, controller, model["label"], allow_rejection=True)
                capture = load(work / (stage + "-vision-capture/manifest.json"))
                if (visual_code != (0 if passed else 1)
                        or capture["workspace_sha256"] != self.helper.browser_tree_hash(work / stage / "product")):
                    raise LocalError("Visual exit or captured product differs from the completed review.")
                verify_frozen()
                outcome = {**accepted, "status": "accepted" if passed else "failed",
                           "visual_sha256": sha(work / (stage + "-vision-review/aggregate.json")),
                           "capture_sha256": sha(work / (stage + "-vision-capture/manifest.json"))}
                if not passed:
                    outcome.update(reason="conclusive_visual_rejection", returncode=visual_code)
                write_json(work / (stage + "-gate.json"), outcome)
                if not passed:
                    return outcome
                self.accepted(work, stage, visual=True)
            verify_frozen()
            native_guard(self.root, model["host_model"], expected, pinned)
            return accepted
        finally:
            state_path = host / "relay-state.json"
            idle = state_path.exists() and load(state_path).get("status") == "idle"
            # A relay that never carried a native operation holds no state worth keeping; free its port.
            unused = idle and not load(state_path).get("last_completed_operation_id")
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
    def failure_hints(outcome, round_):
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
                "Check that every module is loaded by index.html and called by the game loop before debugging its internals."]

    def best_failed_seed(self, outcome):
        """Best product snapshot of a failed loop round, or None. A visual rejection is never reseeded: its tests
        already pass, so the next round would accept it with no attempt and be rejected again."""
        work, stage = Path(outcome["work"]), outcome["stage"]
        if stage == "Wordfreq" or outcome.get("reason") == "conclusive_visual_rejection":
            return None
        try:
            step = load(work / stage / "state.json")["steps"][stage]
            snapshot = self.root / "work" / Path(step["best_snapshot"]).relative_to("/work")
            from llmstack.three_loop.reference.util import tree_hash
            if (step["best_passed"] >= step["total"] or not snapshot.is_dir()
                    or tree_hash(snapshot) != step["best_workspace_sha"]):
                return None
            return {"snapshot": snapshot, "passed": step["best_passed"], "total": step["total"]}
        except (OSError, KeyError, ValueError, TypeError):
            return None

    def run_with_recovery(self, model, stage, previous=None, initial_best=None):
        """A failed stage (stagnation or a visual rejection) is retried as a fresh round up to plan.max_rounds.

        Infrastructure or uncertain-native-state errors are not failures of the work and still stop the batch."""
        rounds, hints, best = [], [], initial_best
        for round_ in range(1, self.plan.get("max_rounds", 1) + 1):
            # An explicit resume seeds the first round; later rounds follow round_seed.
            seeded = best if (self.plan.get("round_seed", "fresh") == "best" or (round_ == 1 and initial_best)) else None
            origin = (f"round {seeded['round']}" if isinstance(seeded["round"], int) else seeded["round"]) if seeded else ""
            round_hints = hints + ([f"This round starts from the best product of {origin} "
                                    f"({seeded['passed']} of {seeded['total']} checks passing). Treat the existing code as your starting "
                                    "point: read it before editing, keep passing checks passing, and make small, separate edits."]
                                   if seeded else [])
            outcome = self.run_job(model, stage, previous, round_, round_hints, seeded["snapshot"] if seeded else None)
            if outcome["status"] == "accepted":
                return {**outcome, "recovered_after": rounds} if rounds else outcome
            rounds.append({"round": round_, "status": outcome["status"], "reason": outcome.get("reason"),
                           "work": outcome["work"],
                           "seeded_from": origin or None})
            candidate = self.best_failed_seed(outcome)
            if candidate and (best is None or candidate["passed"] >= best["passed"]):
                best = {**candidate, "round": round_}
            hints = (hints + self.failure_hints(outcome, round_))[-2:]
            self.result.setdefault("recovery", []).append({"model": model["label"], "stage": stage, **rounds[-1]})
            self.save()
        return {**outcome, "rounds": rounds}

    def resume_state(self, model):
        """Re-verify the accepted stages of the resumed batch and find the best failed product of its first failed stage."""
        label, earlier = model["label"], self.resumed_worker()
        batch = self.plan["resume_from"]["batch"]
        rows = load(earlier.batch / "result.json").get("spark", {}).get(label, [])
        done, failed = [], None
        for row in rows:
            if row.get("status") != "accepted":
                failed = row
                break
            work = Path(row["work"])
            outcome = earlier.accepted(work, row["stage"], visual=True)
            if outcome["work"] != row["work"]:
                raise LocalError("Resumed stage evidence points to a different product.")
            done.append({**outcome, "reused_from": batch})
        if [o["stage"] for o in done] != list(STAGES[:len(done)]):
            raise LocalError("The resumed batch has no accepted Spark stage prefix to build on.")
        best, records = None, []
        if failed:
            records = failed.get("rounds") or [{"work": failed["work"], "reason": failed.get("reason")}]
        for number, record in enumerate(records, 1):
            candidate = self.best_failed_seed({"status": "failed", "stage": failed["stage"], "work": record["work"],
                                               "reason": record.get("reason")})
            if candidate and (best is None or candidate["passed"] >= best["passed"]):
                best = {**candidate, "round": f"{batch} round {number}"}
        return done, best

    def run(self):
        self.save()
        try:
            self.frozen()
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
                previous, initial_best = None, None
                stages = self.result["spark"][model["label"]] = []
                if self.plan.get("resume_from"):
                    done, initial_best = self.resume_state(model)
                    stages.extend(done)
                    if done:
                        previous = Path(done[-1]["work"])
                    self.save()
                for stage in STAGES[len(stages):]:
                    outcome = self.run_with_recovery(model, stage, previous, initial_best)
                    initial_best = None
                    stages.append(outcome)
                    self.save()
                    if outcome["status"] != "accepted":
                        break
                    previous = Path(outcome["work"])
            complete = all(len(rows) == 6 and all(r["status"] == "accepted" for r in rows)
                           for rows in self.result["spark"].values())
            self.result["status"] = "completed" if complete else "bounded_failure"
            return 0 if complete else 2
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
