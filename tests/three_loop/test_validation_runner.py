"""Offline orchestration tests: no model, container, browser, or native requests."""
import ast
import copy
import json
from pathlib import Path
import re
import shutil
import sys
from types import SimpleNamespace

import pytest

from llmstack.m4.common import LocalError, write_json
from llmstack.three_loop.reference.config import load as load_project
from llmstack.three_loop.reference.util import digest, tree_hash
from llmstack.tools import run_three_loop_validation as runner

REPO = Path(__file__).resolve().parents[2]
REAL_NATIVE_GUARD = runner.native_guard
IDENTITY = {"pid": 123, "create_time": 100.0, "namespace": "macos-host"}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Offline runner test attempted external execution")
    monkeypatch.setattr(runner, "native_guard", forbidden)
    monkeypatch.setattr(runner, "check_container", lambda name: None)
    monkeypatch.setattr(runner.subprocess, "Popen", forbidden)
    monkeypatch.setattr(runner.subprocess, "run", forbidden)


def make_prepared(tmp_path, monkeypatch, **plan_extra):
    root, source = tmp_path / "run", tmp_path / "source"
    for folder in ("work", "fixtures", "state"):
        (root / folder).mkdir(parents=True)
    (source / "llmstack/tools").mkdir(parents=True)
    shutil.copy2(Path(runner.__file__), source / "llmstack/tools/run_three_loop_validation.py")
    shutil.copytree(REPO / "examples/three-loop", source / "examples/three-loop",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    recorder = tmp_path / "record.sh"
    recorder.write_text("# offline recorder fixture\n")
    models = []
    for label, model_id in (("qwen36", "mlx-community--Qwen3.6-35B-A3B-4bit"),
                            ("qwen4", "mlx-community--Qwen4-35B-A3B-4bit")):
        from llmstack.managed_config import default_config
        cfg = default_config()
        cfg.update(active_model=label)
        cfg["models"] = {label: {"type": "omlx", "api_model": model_id, "transport": "host-relay-v1",
                                "ownership": "external", "target": "/host/model",
                                "api_key_file": "/client-secret/relay.key",
                                "base_url": "http://host.docker.internal:8766/v1"}}
        cfg["resources"] = {"enabled": True, "target_ram_gib": 64, "os_reserve_gib": 8,
                            "native_limit_gib": 50, "mlx_memory_gib": 50, "mlx_cache_mib": 256,
                            "poll_seconds": .2, "max_swap_growth_gib": 1, "min_host_available_gib": 2}
        cfg["headroom"] = {"enabled": True, "executable": "/headroom/bin/headroom",
                           "port": 8789, "guard_port": 8788}
        cfg["session"].update(context_tokens=49152, context_profile="local-64g", auto_probe=False)
        cfg["workflow"] = {"startup": "serve"}
        models.append({"label": label, "host_model": {"api_model": model_id}, "config": cfg})
    plan = {"name": "offline-test", "root": str(root), "source": str(source),
            "python": sys.executable, "recorder": str(recorder), "container": "offline", "models": models,
            **plan_extra}
    plan_path = tmp_path / "plan.json"
    write_json(plan_path, plan)
    monkeypatch.setattr(runner, "native_guard", lambda *a, **k: {
        "identity": dict(IDENTITY), "settings": {"test": True}, "settings_proof": {}, "memory": {}, "version": "fixture"})
    manifest = runner.prepare(plan_path)
    return runner.Worker(manifest), plan, plan_path


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    return make_prepared(tmp_path, monkeypatch)


def fake_outcome(worker, model, stage, status="accepted"):
    return {"status": status, "stage": stage,
            "work": str(worker.root / "work" / f"{worker.plan['name']}-{model['label']}-{stage.lower()}")}


@pytest.mark.parametrize("failed", ["qwen36", "qwen4", None])
def test_both_smoke_runs_precede_any_spark(prepared, monkeypatch, failed):
    worker, _, _ = prepared
    calls = []
    def run_job(model, stage, previous=None, *_):
        calls.append((model["label"], stage, previous))
        return fake_outcome(worker, model, stage,
                            "failed" if stage == "Wordfreq" and model["label"] == failed else "accepted")
    monkeypatch.setattr(worker, "run_job", run_job)
    assert worker.run() == (2 if failed else 0)
    assert [(a, b) for a, b, _ in calls[:2]] == [("qwen36", "Wordfreq"), ("qwen4", "Wordfreq")]
    if failed:
        assert len(calls) == 2
        assert worker.result["status"] == "smoke_failed"
    else:
        assert len(calls) == 14
        assert worker.result["status"] == "completed"
        for offset in (2, 8):
            assert calls[offset][2] is None
            for index in range(offset + 1, offset + 6):
                label, stage, previous = calls[index]
                assert previous == worker.root / "work" / f"{worker.plan['name']}-{label}-m{int(stage[1:])-1}"


def test_spark_failure_stops_only_its_series_without_replay(prepared, monkeypatch):
    worker, _, _ = prepared
    calls = []
    def run_job(model, stage, previous=None, *_):
        calls.append((model["label"], stage))
        status = "failed" if (model["label"], stage) == ("qwen36", "M2") else "accepted"
        return fake_outcome(worker, model, stage, status)
    monkeypatch.setattr(worker, "run_job", run_job)
    assert worker.run() == 2
    assert worker.result["status"] == "bounded_failure"
    assert calls.count(("qwen36", "M2")) == 1
    assert ("qwen36", "M3") not in calls
    assert ("qwen4", "M6") in calls


def test_uncertainty_stops_entire_batch(prepared, monkeypatch):
    worker, _, _ = prepared
    calls = []
    def uncertain(model, stage, previous=None, *_):
        calls.append((model["label"], stage))
        raise LocalError("Unsettled native work")
    monkeypatch.setattr(worker, "run_job", uncertain)
    assert worker.run() == 2
    assert len(calls) == 1
    assert worker.result["status"] == "blocked"


def test_helper_inventory_is_checked_before_import(prepared):
    worker, _, _ = prepared
    helper = worker.source / "examples/three-loop/spark-run-2d/prepare_stage.py"
    helper.write_text("raise AssertionError('must never execute modified helper')\n")
    with pytest.raises(LocalError, match="Frozen"):
        runner.Worker(worker.manifest_path)


@pytest.mark.parametrize("change", ["revision", "source", "settings", "identity", "manifest_location"])
def test_manifest_identity_and_placement_are_required(prepared, change):
    worker, _, _ = prepared
    manifest = copy.deepcopy(worker.manifest)
    path = worker.manifest_path
    if change == "revision":
        manifest["revision"] = "unknown"
    elif change == "source":
        manifest["plan"]["source"] = str(worker.source.parent)
    elif change == "settings":
        manifest["plan"]["models"][0]["native_preflight"].pop("settings")
    elif change == "identity":
        manifest["plan"]["models"][0]["native_preflight"]["identity"]["pid"] = True
    else:
        path = worker.batch / "elsewhere" / "manifest.json"
    write_json(path, manifest)
    with pytest.raises(LocalError):
        runner.validate_manifest(path)


@pytest.mark.parametrize("identity", [{}, {"pid": True, "create_time": 100.0},
    {"pid": 123, "create_time": float("nan")}, {"pid": 123, "create_time": -1},
    {"pid": 123, "create_time": 100.0, "namespace": "container"}])
def test_invalid_identity_never_matches(identity):
    assert not runner.same_identity(identity, IDENTITY)


def test_native_guard_rejects_malformed_or_same_process_uncertainty_before_http(tmp_path, monkeypatch):
    from llmstack import omlx, omlx_runtime
    monkeypatch.setattr(omlx, "validate_model", lambda x: x)
    monkeypatch.setattr(omlx_runtime, "listener_identity", lambda model: dict(IDENTITY))
    class Client:
        base_url = "http://localhost:8000/v1"
        def __init__(self, model):
            pass
        def _call(self, *a, **k):
            pytest.fail("Uncertain ledger must block before HTTP")
    monkeypatch.setattr(omlx, "OMLXClient", Client)
    path = tmp_path / "host-state-old/relay-state.json"
    for identity in ({}, dict(IDENTITY)):
        write_json(path, {"status": "uncertain", "identity": identity})
        with pytest.raises(LocalError):
            REAL_NATIVE_GUARD(tmp_path, {"api_model": "fixture"})


def test_fork_waits_and_launch_is_one_shot(prepared, monkeypatch):
    worker, _, _ = prepared
    calls = []
    class Child:
        pid = 987
        def wait(self):
            calls.append("wait")
            return 7
    def popen(argv, **kwargs):
        calls.append((argv, kwargs))
        assert not (worker.batch / "result.json").exists()
        return Child()
    monkeypatch.setattr(runner.subprocess, "Popen", popen)
    assert runner.fork_and_wait(worker.manifest_path) == 7
    assert calls[-1] == "wait"
    argv, kwargs = calls[0]
    assert argv[:2] == ["/bin/zsh", worker.plan["recorder"]]
    assert kwargs["env"]["PYTHONPATH"] == str(worker.source)
    assert kwargs["start_new_session"] is True
    assert runner.load(worker.batch / "worker.json")["pid"] == 987
    with pytest.raises(FileExistsError):
        runner.fork_and_wait(worker.manifest_path)
    assert len(calls) == 2


def test_worker_entry_requires_frozen_code_and_rejects_second_start(prepared, monkeypatch):
    worker, _, _ = prepared
    write_json(worker.batch / "launch.json", {"manifest_sha256": runner.sha(worker.manifest_path)})
    with pytest.raises(LocalError, match="frozen controller"):
        runner.main(["_worker", str(worker.manifest_path)])
    monkeypatch.setattr(runner, "__file__", str(worker.source / "llmstack/tools/run_three_loop_validation.py"))
    calls = []
    monkeypatch.setattr(runner.Worker, "run", lambda self: calls.append("run") or 2)
    assert runner.main(["_worker", str(worker.manifest_path)]) == 2
    with pytest.raises(FileExistsError):
        runner.main(["_worker", str(worker.manifest_path)])
    assert calls == ["run"]


@pytest.mark.parametrize("label", ["qwen36", "qwen4"])
def test_m1_is_independent_documentation_seed_and_bounded_config(prepared, label):
    worker, _, _ = prepared
    model = next(m for m in worker.plan["models"] if m["label"] == label)
    name, work, controller, fixture, host, frozen = worker.setup(model, "M1")
    assert set(runner.inventory(fixture / "seed")) == {"README.md"}
    prep = runner.load(fixture / "preparation.json")
    assert prep["guidance_profile"] == "independent-spec-v1"
    assert prep["prior_memory_imported"] is False
    project = runner.load(fixture / "threeloop.json")
    assert project["memory"]["enabled"] is True
    assert project["budget"]["max_attempts_per_milestone"] == 8
    config = runner.load(controller / "llmstack_config.json")
    assert config["claude"]["max_turns"] == 12
    assert config["workflow"]["three_loop"]["max_attempts"] == 8
    assert config["workflow"]["three_loop"]["max_native_calls"] == 400
    assert config["workflow"]["three_loop"]["max_total_tokens"] == 12000000
    assert config["workflow"]["three_loop"]["max_run_seconds"] == 14400
    assert config["session"]["context_tokens"] == 49152
    assert config["resources"]["target_ram_gib"] == 64
    with pytest.raises(LocalError, match="already exists"):
        worker.setup(model, "M1")



@pytest.mark.parametrize("label", ["qwen36", "qwen4"])
@pytest.mark.parametrize("output_tokens", [1024, 4096, 8192, 16384])
def test_spark_prompt_output_limit_matches_validated_common_policy(prepared, label, output_tokens):
    from llmstack.managed_config import normalize
    from llmstack.three_loop.reference import prompts
    from llmstack.three_loop.reference.spec import load as load_spec
    worker, _, _ = prepared
    model = copy.deepcopy(next(m for m in worker.plan["models"] if m["label"] == label))
    model["config"]["session"]["output_tokens"] = output_tokens
    name, work, controller, fixture, host, frozen = worker.setup(model, "M1")
    project = load_project(fixture / "threeloop.json")
    common = normalize(runner.load(controller / "llmstack_config.json"), controller / "llmstack_config.json")
    assert common["output_tokens"] == output_tokens
    expected = f"Native output is limited to {output_tokens} tokens per response."
    legacy = "Native output is limited to 4096 tokens per response."
    original_rules = worker.helper._rules("M1", "independent-spec-v1")
    assert project["agent"]["rules"][:-1] == [
        rule.replace(legacy, expected) for rule in original_rules]
    milestone = load_spec(project)[0]
    for strategy in ("build", "repair"):
        prompt = prompts.build(project, milestone, ["M1"], strategy, [], 12, [], None)
        assert prompt.count(expected) == 1
        if output_tokens != 4096:
            assert legacy not in prompt
        assert "at most 80 lines and about 5000 characters" in prompt
    preparation = runner.load(fixture / "preparation.json")
    assert preparation["config_sha256"] == runner.sha(fixture / "threeloop.json")
    assert frozen["fixture"]["threeloop.json"] == preparation["config_sha256"]
    assert runner.inventory(fixture / "acceptance") == runner.inventory(
        worker.source / "examples/three-loop/spark-run-2d/acceptance")
    assert runner.sha(fixture / "spec/SPEC.md") == preparation["source_stage"]["spec_sha256"]
    assert project["budget"]["max_attempts_per_milestone"] == 8
    assert common["claude_max_turns"] == 12
    assert common["workflow"]["three_loop"]["max_native_calls"] == 400
    assert common["workflow"]["three_loop"]["max_total_tokens"] == 12000000
    worker.frozen()


@pytest.mark.parametrize("label", ["qwen36", "qwen4"])
def test_output_guidance_binding_leaves_wordfreq_rules_unchanged(prepared, label):
    worker, _, _ = prepared
    model = copy.deepcopy(next(m for m in worker.plan["models"] if m["label"] == label))
    model["config"]["session"]["output_tokens"] = 8192
    source = runner.load(worker.source / "examples/three-loop/wordfreq/threeloop.json")
    _, _, controller, fixture, _, _ = worker.setup(model, "Wordfreq")
    project = runner.load(fixture / "threeloop.json")
    assert project["agent"]["rules"][:-1] == source["agent"]["rules"]
    assert runner.load(controller / "llmstack_config.json")["session"]["output_tokens"] == 8192


@pytest.mark.parametrize("change", ["missing", "duplicate"])
def test_unknown_spark_output_guidance_is_not_silently_advertised(prepared, monkeypatch, change):
    worker, _, _ = prepared
    rules = worker.helper._rules
    def changed_rules(stage, guidance_profile):
        result = rules(stage, guidance_profile)
        target = next(rule for rule in result if "Native output is limited" in rule)
        if change == "missing":
            return [rule.replace("4096", "unbounded") for rule in result]
        return result + [target]
    monkeypatch.setattr(worker.helper, "_rules", changed_rules)
    with pytest.raises(LocalError, match="output-limit guidance changed"):
        worker.setup(worker.plan["models"][0], "M1")
    work = worker.root / "work" / (worker.plan["name"] + "-qwen36-m1")
    assert not (work / "frozen-inputs.json").exists()


def test_cross_series_seed_is_rejected(prepared):
    worker, _, _ = prepared
    other = worker.root / "work" / f"{worker.plan['name']}-qwen4-m1"
    with pytest.raises(LocalError, match="Cross-model"):
        worker.setup(worker.plan["models"][0], "M2", other)


def accepted_wordfreq(worker):
    model = worker.plan["models"][0]
    name, work, controller, fixture, host, frozen = worker.setup(model, "Wordfreq")
    directory = work / "Wordfreq"
    (directory / "product").mkdir()
    (directory / "product/README.md").write_text("Verified fixture")
    project = load_project(fixture / "threeloop.json")
    rows = []
    for file in sorted(project.tests.glob("test_m*.py")):
        milestone = re.search(r"test_(m\d+)_", file.name).group(1).upper()
        for cls in ast.parse(file.read_text()).body:
            if isinstance(cls, ast.ClassDef):
                for method in cls.body:
                    if isinstance(method, ast.FunctionDef) and method.name.startswith("test_"):
                        rows.append({"id": f"{file.stem}.{cls.name}.{method.name}",
                                     "milestone": milestone, "pass": True, "status": "pass"})
    final = {"results": rows, "summary": {"total": len(rows), "passed": len(rows)}}
    baseline = {"results": [{**row, "pass": False, "status": "failure"} for row in rows]}
    limits = runner.load(controller / "llmstack_config.json")["workflow"]["three_loop"]
    limits = {key: limits[key] for key in ("max_attempts", "max_native_calls", "max_total_tokens", "max_run_seconds")}
    steps = {m: {"status": "accepted", "active_attempt": None, "history": [{"attempt": 1}]}
             for m in ("M1", "M2", "M3")}
    memory = {"log": []}
    prefix = f"/work/{work.name}/Wordfreq"
    for milestone in steps:
        store = directory / "memory" / milestone
        store.mkdir(parents=True)
        (store / "lessons.md").write_text(f"Inspect existing {milestone} implementation.\n")
        audit_path = directory / "dreams" / milestone / "audit.json"
        remote_store = f"{prefix}/memory/{milestone}"
        audit = {"status": "accepted", "milestone": milestone, "candidate_store": remote_store,
                 "full_spec_checked": True, "output_store_sha256": digest({"lessons.md": (store / "lessons.md").read_text()}),
                 "calls": [{"role": "check", "status": "completed"}]}
        write_json(audit_path, audit)
        memory["log"].append({"milestone": milestone, "status": "accepted",
                              "audit_path": f"{prefix}/dreams/{milestone}/audit.json",
                              "audit_sha256": runner.sha(audit_path), "candidate_store": remote_store})
        memory.update(store=remote_store, store_sha=tree_hash(store))
    from llmstack.managed_config import digest as config_digest
    common = runner.load(controller / "llmstack_config.json")
    write_json(directory / "runtime.json", {
        "workflow_engine": "three_loop", "model": common["active_model"],
        "config_sha256": config_digest(common), "cloud_fallback": False,
        "context_tokens": common["session"]["context_tokens"], "output_tokens": common["session"]["output_tokens"],
        "native_identity": IDENTITY})
    state = {"status": "completed", "steps": steps, "memory": memory,
             "frozen": {**project.frozen(), "seed": tree_hash(project.seed), "limits": digest(limits)},
             "baseline": {"matrix": {r["id"]: r["milestone"] for r in rows}, "evidence_sha": digest(baseline)},
             "workspace_sha": tree_hash(directory / "product")}
    summary = {"status": "completed", "milestones": steps, "memory": memory,
               "frozen": state["frozen"], "final_verification": final}
    for path, value in (("summary.json", summary), ("state.json", state), ("final_verify.json", final),
                        ("baseline_verify.json", baseline), ("native-budget.json", {"pending": None, "active": False}),
                        ("ledger.json", {"pending": None, "limits": limits})):
        write_json(directory / path, value)
    return work, directory, state, summary, final


def test_wordfreq_requires_exact_15_plus_all_three_learning_adoptions(prepared):
    worker, _, _ = prepared
    work, _, _, _, _ = accepted_wordfreq(worker)
    result = worker.accepted(work, "Wordfreq")
    assert result["passed"] == result["total"] == 15


@pytest.mark.parametrize("fault", ["failed", "duplicate", "wrong_id", "wrong_milestone", "missing_learning",
    "rejected_learning", "partial_spec", "changed_store", "changed_product", "pending_native",
    "active_native", "pending_role", "changed_fixture", "changed_controller", "changed_budget", "summary_state",
    "wrong_runtime_model", "changed_runtime_process"])
def test_wordfreq_gate_rejects_incomplete_or_changed_evidence(prepared, fault):
    worker, _, _ = prepared
    work, directory, state, summary, final = accepted_wordfreq(worker)
    if fault == "failed":
        final["results"][0]["pass"] = False
    elif fault == "duplicate":
        final["results"][0] = final["results"][1]
    elif fault == "wrong_id":
        final["results"][0]["id"] = "invented.test"
    elif fault == "wrong_milestone":
        final["results"][0]["milestone"] = "M3"
    elif fault == "missing_learning":
        state["memory"]["log"].pop()
    elif fault == "rejected_learning":
        state["memory"]["log"][0]["status"] = "rejected"
    elif fault == "partial_spec":
        path = directory / "dreams/M1/audit.json"
        audit = runner.load(path); audit["full_spec_checked"] = False
        write_json(path, audit)
        state["memory"]["log"][0]["audit_sha256"] = runner.sha(path)
    elif fault == "changed_store":
        (directory / "memory/M1/lessons.md").write_text("changed")
    elif fault == "changed_product":
        (directory / "product/README.md").write_text("changed")
    elif fault in ("pending_native", "active_native"):
        write_json(directory / "native-budget.json", {"pending": {} if fault == "pending_native" else None,
                                                      "active": fault == "active_native"})
    elif fault == "pending_role":
        ledger = runner.load(directory / "ledger.json"); ledger["pending"] = {}
        write_json(directory / "ledger.json", ledger)
    elif fault == "changed_fixture":
        (worker.root / "fixtures" / work.name / "Wordfreq/SPEC.md").write_text("changed")
    elif fault == "changed_controller":
        (worker.root / "work" / ("controller-" + work.name) / "host-model.json").write_text("{}")
    elif fault == "changed_budget":
        ledger = runner.load(directory / "ledger.json"); ledger["limits"]["max_native_calls"] += 1
        write_json(directory / "ledger.json", ledger)
    elif fault in ("wrong_runtime_model", "changed_runtime_process"):
        runtime = runner.load(directory / "runtime.json")
        if fault == "wrong_runtime_model":
            runtime["model"] = "other"
        else:
            runtime["native_identity"] = {**IDENTITY, "pid": 555}
        write_json(directory / "runtime.json", runtime)
    else:
        state["steps"]["M2"]["status"] = "escalated"
    write_json(directory / "state.json", state)
    write_json(directory / "summary.json", summary)
    write_json(directory / "final_verify.json", final)
    with pytest.raises(LocalError):
        worker.accepted(work, "Wordfreq")


def test_wait_ready_and_retire_never_kill_uncertain_work(tmp_path, monkeypatch):
    class Process:
        pid = 25
        def poll(self):
            return 1
    with pytest.raises(LocalError, match="startup"):
        runner.Worker.wait_ready(Process(), tmp_path / "absent", 1)
    write_json(tmp_path / "relay-state.json", {"status": "uncertain"})
    monkeypatch.setattr(runner.os, "killpg", lambda *a: pytest.fail("Uncertain work was killed"))
    with pytest.raises(LocalError, match="unsettled"):
        runner.Worker.retire(Process(), tmp_path)


def test_command_waits_and_preserves_return_code_without_retry(prepared, monkeypatch):
    worker, _, _ = prepared
    calls = []
    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=9)
    monkeypatch.setattr(runner.subprocess, "run", run)
    assert worker.command(["echo", "literal with spaces"], check=False) == 9
    assert len(calls) == 1
    assert calls[0][0][:2] == ["/bin/zsh", worker.plan["recorder"]]
    assert calls[0][1]["env"]["HF_HUB_OFFLINE"] == "1"
    with pytest.raises(LocalError, match="status 9"):
        worker.command(["false"])
    assert len(calls) == 2


@pytest.mark.parametrize("key,value", [("token_margin", 1), ("output_tokens", True)])
def test_setup_validates_final_common_config(prepared, key, value):
    worker, _, _ = prepared
    model = copy.deepcopy(worker.plan["models"][0])
    model["config"]["session"][key] = value
    with pytest.raises(LocalError):
        worker.setup(model, "Wordfreq")


def managed_job_fixture(worker, monkeypatch, *, loop_code=2, fault=None, prepared_job=None):
    """Model the saved session, live status and both durable ledgers independently."""
    from llmstack.managed_config import digest as config_digest
    calls, processes, retired, cwds = [], [], [], []
    if prepared_job is not None:
        monkeypatch.setattr(worker, "setup", lambda *a, **k: prepared_job)
    def paths():
        work = Path(worker.result["last_stage"]["work"])
        stage = worker.result["last_stage"]["stage"]
        controller = worker.root / "work" / ("controller-" + work.name)
        session_path = worker.root / "state" / (work.name + "-" + stage) / "session.json"
        return work, stage, controller, session_path
    class Process:
        def __init__(self):
            self.pid = 333 + len(processes)
            self.finished = False
        def poll(self):
            return 0 if self.finished else None
        def wait(self, timeout=None):
            calls.append(("wait", self.pid, timeout))
            self.finished = True
            return 0
    def settle(work, stage, controller):
        cfg = runner.load(controller / "llmstack_config.json")
        policy = cfg["workflow"]["three_loop"]
        contract = {"model": cfg["active_model"], "policy": policy,
                    "context_tokens": cfg["session"]["context_tokens"], "output_tokens": cfg["session"]["output_tokens"]}
        fingerprint = runner.hashlib.sha256(json.dumps(contract, sort_keys=True).encode()).hexdigest()
        native = {"schema_version": 1, "contract": fingerprint, "config_sha256": config_digest(cfg),
                  "pending": None, "active": False}
        roles = {"schema_version": 1, "pending": None, "entries": [],
                 "limits": {k: policy[k] for k in ("max_attempts", "max_native_calls", "max_total_tokens", "max_run_seconds")}}
        runtime = {"session_id": "owned-session", "model": cfg["active_model"], "config_sha256": config_digest(cfg)}
        state = {"status": "completed" if loop_code == 0 else "escalated", "steps": {}}
        summary = {"status": state["status"], "milestones": {}, "budget": {"pending": None}, "reason": "saved stop"}
        for filename, value in (("native-budget.json", native), ("ledger.json", roles), ("runtime.json", runtime),
                                ("state.json", state), ("summary.json", summary)):
            write_json(work / stage / filename, value)
        return native, roles, state
    def mutate(work, stage, session_path):
        session = runner.load(session_path)
        if fault in {"saved_uncertain", "external_uncertain", "busy", "in_flight", "changed_owner", "wrong_config", "wrong_native"}:
            key, value = {
                "saved_uncertain": ("generation_state_uncertain", True),
                "external_uncertain": ("external_state_uncertain", True),
                "busy": ("activity", {"kind": "loop"}),
                "in_flight": ("in_flight", True),
                "changed_owner": ("session_id", "another-session"),
                "wrong_config": ("config_sha256", "0" * 64),
                "wrong_native": ("host_backend_identity", {**IDENTITY, "create_time": 101.0}),
            }[fault]
            session[key] = value
            write_json(session_path, session)
        files = {
            "pending_native": ("native-budget.json", "pending", {}),
            "active_native": ("native-budget.json", "active", True),
            "wrong_native_config": ("native-budget.json", "config_sha256", "0" * 64),
            "wrong_native_contract": ("native-budget.json", "contract", "0" * 64),
            "pending_role": ("ledger.json", "pending", {}),
            "wrong_role_limits": ("ledger.json", "limits", {}),
            "wrong_runtime": ("runtime.json", "session_id", "another-session"),
            "uncertain_state": ("state.json", "status", "uncertain"),
            "contradictory_summary": ("summary.json", "status", "completed"),
        }
        if fault in files:
            filename, key, value = files[fault]
            path = work / stage / filename
            record = runner.load(path); record[key] = value; write_json(path, record)
        if fault == "missing_native":
            (work / stage / "native-budget.json").unlink()
        if fault == "missing_role_pending":
            path = work / stage / "ledger.json"
            record = runner.load(path); del record["pending"]; write_json(path, record)
        if fault == "relay_uncertain":
            write_json(worker.root / ("host-state-" + work.name) / "relay-state.json",
                       {"status": "uncertain", "identity": IDENTITY})
    def command(argv, *, log=None, check=True, background=False, env=None, cwd=None):
        calls.append(tuple(str(a) for a in argv))
        if cwd is not None:
            cwds.append(cwd)
        work, stage, controller, session_path = paths()
        if background:
            process = Process(); processes.append(process)
            if "llmstack.omlx_host" in argv:
                host = Path(argv[argv.index("--state-dir") + 1])
                write_json(host / "relay-state.json", {"status": "idle", "identity": IDENTITY})
            else:
                cfg = runner.load(controller / "llmstack_config.json")
                write_json(session_path, {
                    "session_id": "owned-session", "manager_pid": 900, "manager_create_time": 100.0,
                    "model": cfg["active_model"], "native_api_model": cfg["models"][cfg["active_model"]]["api_model"],
                    "config_path": worker.cpath("work", f"controller-{work.name}", "llmstack_config.json"), "config_sha256": config_digest(cfg),
                    "backend": "omlx", "backend_ownership": "external", "host_backend_identity": IDENTITY,
                    **({"backend_pid": IDENTITY["pid"], "backend_create_time": IDENTITY["create_time"]} if worker.backend == "local" else {}),
                    "phase": "ready", "generation_state_uncertain": False, "activity": None, "in_flight": False})
            return process
        if argv[-1] == "status":
            status = {**runner.load(session_path), "configuration_current": True}
            if Path(log).name == "pre-stop-status.json":
                if fault == "live_uncertain":
                    status["generation_state_uncertain"] = True
                if fault == "live_wrong_owner":
                    status["session_id"] = "another-session"
            write_json(log, status)
        if argv[-1] == "loop":
            settle(work, stage, controller)
            mutate(work, stage, session_path)
            return loop_code
        if argv[-1] == "stop":
            session = runner.load(session_path)
            session.update(phase="stopped", ended_at="finished", exit_code=0, external_state_uncertain=False)
            if fault == "shutdown_uncertain":
                session["generation_state_uncertain"] = True
            if fault == "shutdown_role_pending":
                path = work / stage / "ledger.json"
                roles = runner.load(path); roles["pending"] = {}; write_json(path, roles)
            write_json(session_path, session)
        return 0
    def guard(root, *a, **k):
        if any(runner.load(p).get("status") == "uncertain" for p in root.glob("host-state-*/relay-state.json")):
            raise LocalError("Unsettled native work")
        return {"identity": IDENTITY, "settings": {}}
    def retire(process, host):
        if process is None:  # the local backend has no relay
            return
        retired.append(process.pid)
        process.finished = True
    monkeypatch.setattr(worker, "command", command)
    monkeypatch.setattr(worker, "require_relay_port_free", lambda: None)
    monkeypatch.setattr(worker, "relay_ready", lambda *a: None)
    monkeypatch.setattr(worker, "retire", retire)
    monkeypatch.setattr(runner, "native_guard", guard)
    return SimpleNamespace(calls=calls, processes=processes, retired=retired, command=command, cwds=cwds)


def test_failed_job_waits_preserves_failure_and_never_relaunches(prepared, monkeypatch):
    worker, _, _ = prepared
    harness = managed_job_fixture(worker, monkeypatch)
    outcome = worker.run_job(worker.plan["models"][0], "Wordfreq")
    assert outcome["status"] == "failed" and outcome["returncode"] == 2
    assert outcome["summary"]["reason"] == "saved stop"
    assert harness.retired == [harness.processes[0].pid]
    assert sum(call[-1] == "loop" for call in harness.calls) == 1
    assert sum(call[-1] == "stop" for call in harness.calls) == 1
    assert ("wait", harness.processes[1].pid, 45) in harness.calls
    assert runner.load(Path(outcome["work"]) / "loop-exit.json") == {"returncode": 2}


@pytest.mark.parametrize("fault", ["saved_uncertain", "external_uncertain", "live_uncertain", "live_wrong_owner",
    "busy", "in_flight", "changed_owner", "wrong_config", "wrong_native", "pending_native", "active_native",
    "wrong_native_config", "wrong_native_contract", "pending_role", "wrong_role_limits", "wrong_runtime",
    "uncertain_state", "contradictory_summary", "missing_native", "missing_role_pending", "relay_uncertain"])
def test_failed_job_uncertainty_or_missing_settlement_preserves_services_and_blocks_batch(prepared, monkeypatch, fault):
    worker, _, _ = prepared
    harness = managed_job_fixture(worker, monkeypatch, fault=fault)
    assert worker.run() == 2
    assert worker.result["status"] == "blocked"
    assert worker.result["wordfreq"] == {}
    assert sum(call[-1] == "loop" for call in harness.calls) == 1
    assert not any(call[-1] == "stop" for call in harness.calls)
    assert not any(call[0] == "wait" for call in harness.calls)
    assert not harness.retired
    assert not harness.processes[0].finished and not harness.processes[1].finished
    work = Path(worker.result["last_stage"]["work"])
    assert runner.load(work / "loop-exit.json") == {"returncode": 2}


@pytest.mark.parametrize("fault", ["shutdown_uncertain", "shutdown_role_pending"])
def test_shutdown_must_remain_settled_before_other_model_can_start(prepared, monkeypatch, fault):
    worker, _, _ = prepared
    harness = managed_job_fixture(worker, monkeypatch, fault=fault)
    assert worker.run() == 2
    assert worker.result["status"] == "blocked" and worker.result["wordfreq"] == {}
    assert sum(call[-1] == "loop" for call in harness.calls) == 1
    assert sum(call[-1] == "stop" for call in harness.calls) == 1
    assert not harness.retired


def visual_fixture(worker):
    import struct
    import zlib
    from llmstack.tools import check_spark_capture as capture
    from llmstack.tools import check_spark_visual as visual
    name, work, controller, fixture, host, frozen = worker.setup(worker.plan["models"][0], "M1")
    capture_dir = work / "M1-vision-capture"; capture_dir.mkdir()
    images = []
    for image_id in ("negative-control", *capture.IMAGE_IDS):
        width, height = (390, 844) if image_id.startswith("phone-") else (1024, 768)
        def chunk(kind, data):
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
        png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        png += chunk(b"IDAT", zlib.compress((b"\0" + b"\xff\xff\xff" * width) * height)) + chunk(b"IEND", b"")
        image = capture_dir / (image_id + ".png"); image.write_bytes(png)
        images.append({"id": image_id, "filename": image.name, **visual.read_png(image)[1]})
    manifest = {"protocol": "spark-vision-capture-v1", "capture_status": "complete", "stage": "M1",
                "workspace_sha256": "a" * 64, "workspace_sha256_after": "a" * 64,
                "workspace_changed_during_capture": False, "model_inference": False, "errors": [],
                "contexts": [{"label": label, "errors": [], "blocked_requests": [], "request_failures": []}
                             for label in ("desktop", "phone")],
                "negative_control": {**images[0], "candidate_image": False, "kind": "blank-page"}, "images": images[1:]}
    manifest_path = capture_dir / "manifest.json"; write_json(manifest_path, manifest)
    review_dir = work / "M1-vision-review"; review_dir.mkdir()
    config_path = controller / "visual-host-model.json"
    reviews = []
    for image in images:
        positive = image["id"] != "negative-control"
        report = {"revision": visual.REVISION, "status": "automated_visual_pass" if positive else "automated_visual_fail",
                  "passed": positive, "native_post_attempts": 1, "native_response_received": True,
                  "generation_state_uncertain": False, "postflight_verified": True,
                  "model": worker.plan["models"][0]["host_model"]["api_model"], "stage": "M1",
                  "label": image["id"] if positive else "desktop-playing",
                  "config": {"sha256": runner.sha(config_path)}, "screenshot": image,
                  "verdict": {"stage": "M1", "conclusive": True,
                              "checks": {key: {"passed": positive, "evidence": "Offline fixture visual observation."}
                                         for key in visual.CHECKS}},
                  "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14}}
        filename = image["id"] + ".json"
        write_json(review_dir / filename, report)
        reviews.append({"image_id": image["id"], "report": filename, "negative_control": not positive,
                        "screenshot_sha256": image["sha256"],
                        **({"passed": True} if positive else {"calibration_passed": True})})
    aggregate = {"revision": capture.REVISION, "status": "automated_visual_pass", "stage": "M1", "model": report["model"],
                 "passed": True, "failed_checks": [], "negative_control_passed": True, "review_calls": 5,
                 "generation_state_uncertain": False, "workspace_sha256": manifest["workspace_sha256"],
                 "usage_complete": True, "model_config": {"sha256": runner.sha(config_path)},
                 "capture_manifest": {"sha256": runner.sha(manifest_path)},
                 "native_guard": {"identity": IDENTITY}, "reviews": reviews,
                 "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70}}
    write_json(review_dir / "aggregate.json", aggregate)
    return work, controller, capture_dir, review_dir, aggregate


def test_visual_evidence_requires_five_intact_images_with_same_model(prepared):
    worker, _, _ = prepared
    work, controller, _, _, _ = visual_fixture(worker)
    assert worker.visual_evidence(work, "M1", controller, "qwen36") is True


@pytest.mark.parametrize("fault", ["image_changed", "missing_image", "missing_review", "reordered",
    "wrong_model", "wrong_config", "changed_process", "uncertain", "positive_failed",
    "negative_passed", "wrong_usage", "capture_wrong_stage"])
def test_visual_promotion_rejects_bad_evidence_without_native_calls(prepared, fault):
    worker, _, _ = prepared
    work, controller, capture_dir, review_dir, aggregate = visual_fixture(worker)
    if fault == "image_changed":
        (capture_dir / "desktop-title.png").write_bytes(b"changed")
    elif fault == "missing_image":
        (capture_dir / "phone-title.png").unlink()
    elif fault == "missing_review":
        aggregate["reviews"].pop()
    elif fault == "reordered":
        aggregate["reviews"].reverse()
    elif fault == "wrong_model":
        aggregate["model"] = "other-model"
    elif fault == "wrong_config":
        aggregate["model_config"]["sha256"] = "0" * 64
    elif fault == "changed_process":
        aggregate["native_guard"]["identity"] = {**IDENTITY, "create_time": 101}
    elif fault in ("uncertain", "positive_failed", "negative_passed"):
        image_id = "negative-control" if fault == "negative_passed" else "desktop-title"
        path = review_dir / (image_id + ".json")
        report = runner.load(path)
        if fault == "uncertain":
            report["generation_state_uncertain"] = True
        else:
            passed = fault == "negative_passed"
            for check in report["verdict"]["checks"].values():
                check["passed"] = passed
            report.update(passed=passed, status="automated_visual_pass" if passed else "automated_visual_fail")
        write_json(path, report)
    elif fault == "wrong_usage":
        aggregate["usage"]["completion_tokens"] += 1
    else:
        path = capture_dir / "manifest.json"; manifest = runner.load(path)
        manifest["stage"] = "M2"; write_json(path, manifest)
        aggregate["capture_manifest"]["sha256"] = runner.sha(path)
    write_json(review_dir / "aggregate.json", aggregate)
    with pytest.raises(LocalError):
        worker.visual_evidence(work, "M1", controller, "qwen36")


@pytest.mark.parametrize("filename,fields", [
    ("context-qwen36-on.json", {"native_state_uncertain": True}),
    ("context-qwen36-on.json", {"pending_operation": {"kind": "generation"}}),
    ("context-qwen36-on.json", {"native_state_uncertain": "false"}),
    ("context-validation-v2.json", {"last_native_settled": False}),
    ("context-validation-v2.json", {"pending_settings_write": {"enabled": False}}),
    ("reasoning-on-off-v2.json", {"native_state_uncertain": True}),
    ("reasoning-on-off-v2.json", {"pending": {"operation": "tokenize"}}),
])
@pytest.mark.parametrize("known_identity", [True, False])
def test_direct_uncertainty_blocks_even_when_native_http_is_idle(tmp_path, filename, fields, known_identity):
    report = dict(fields)
    if known_identity:
        report["before"] = {"listener": IDENTITY}
    write_json(tmp_path / filename, report)
    with pytest.raises(LocalError, match="Unsettled direct"):
        runner.diagnostic_uncertainty(tmp_path, IDENTITY)


def test_old_known_process_diagnostic_remains_preserved_without_blocking_new_identity(tmp_path):
    path = tmp_path / "reasoning-on-off-old.json"
    report = {"native_state_uncertain": True, "checks": [{"native_identity": IDENTITY}]}
    write_json(path, report)
    runner.diagnostic_uncertainty(tmp_path, {**IDENTITY, "pid": 456})
    assert runner.load(path) == report


def test_post_put_get_exception_is_single_owned_report_and_other_uncertainty_still_blocks(tmp_path):
    report_path = tmp_path / "context-validation-v2.json"
    owned = {"owner_pid": runner.os.getpid(), "last_native_settled": True,
             "pending_settings_write": {"enabled": False}}
    write_json(report_path, owned)
    with pytest.raises(LocalError, match="Unsettled direct"):
        runner.diagnostic_uncertainty(tmp_path, IDENTITY)
    runner.diagnostic_uncertainty(tmp_path, IDENTITY, observation_report=report_path)
    assert runner.load(report_path) == owned  # Read-only exception never clears its marker.
    write_json(tmp_path / "context-old.json", {"pending_operation": {"kind": "generation"}})
    with pytest.raises(LocalError, match="Unsettled direct"):
        runner.diagnostic_uncertainty(tmp_path, IDENTITY, observation_report=report_path)


@pytest.mark.parametrize("mutation", [
    {"owner_pid": -1}, {"last_native_settled": False},
    {"pending_operation": {"kind": "generation"}}, {"pending": {"operation": "tokenize"}},
    {"native_state_uncertain": True}, {"pending_settings_write": None},
])
def test_post_put_get_exception_cannot_bypass_native_uncertainty_or_wrong_owner(tmp_path, mutation):
    report_path = tmp_path / "context-validation-v2.json"
    write_json(report_path, {"owner_pid": runner.os.getpid(), "last_native_settled": True,
                            "pending_settings_write": {"enabled": False}, **mutation})
    with pytest.raises(LocalError):
        runner.diagnostic_uncertainty(tmp_path, IDENTITY, observation_report=report_path)


def reject_positive_visual(review_dir, aggregate):
    path = review_dir / "desktop-title.json"
    report = runner.load(path)
    key = next(iter(report["verdict"]["checks"]))
    report["verdict"]["checks"][key]["passed"] = False
    report.update(passed=False, status="automated_visual_fail")
    write_json(path, report)
    aggregate["reviews"][1]["passed"] = False
    aggregate.update(passed=False, status="automated_visual_fail",
                     failed_checks=[{"image_id": "desktop-title", "check": key,
                                     "evidence": report["verdict"]["checks"][key]["evidence"]}])
    write_json(review_dir / "aggregate.json", aggregate)


def test_complete_conclusive_visual_rejection_is_never_an_acceptance(prepared):
    worker, _, _ = prepared
    work, controller, _, review_dir, aggregate = visual_fixture(worker)
    reject_positive_visual(review_dir, aggregate)
    assert worker.visual_evidence(work, "M1", controller, "qwen36", allow_rejection=True) is False
    with pytest.raises(LocalError, match="positive visual"):
        worker.visual_evidence(work, "M1", controller, "qwen36")


@pytest.mark.parametrize("fault", ["inconclusive", "incomplete", "uncertain", "aggregate_uncertain",
    "negative_not_calibrated", "missing_pending_usage", "contradictory_failure"])
def test_visual_failure_classification_still_requires_complete_settled_evidence(prepared, fault):
    worker, _, _ = prepared
    work, controller, _, review_dir, aggregate = visual_fixture(worker)
    reject_positive_visual(review_dir, aggregate)
    if fault == "incomplete":
        aggregate["reviews"].pop()
    elif fault == "aggregate_uncertain":
        aggregate["generation_state_uncertain"] = True
    elif fault == "negative_not_calibrated":
        aggregate["negative_control_passed"] = False
    elif fault == "missing_pending_usage":
        aggregate["usage_complete"] = False
    elif fault == "contradictory_failure":
        aggregate["failed_checks"] = []
    else:
        path = review_dir / "desktop-title.json"
        report = runner.load(path)
        if fault == "inconclusive":
            report["verdict"]["conclusive"] = False
        else:
            report["generation_state_uncertain"] = True
        write_json(path, report)
    write_json(review_dir / "aggregate.json", aggregate)
    with pytest.raises(LocalError):
        worker.visual_evidence(work, "M1", controller, "qwen36", allow_rejection=True)


@pytest.mark.parametrize("fault", [None, "incomplete", "uncertain", "wrong_exit", "wrong_product"])
def test_visual_rejection_stops_only_its_model_after_both_smoke_gates(prepared, monkeypatch, fault):
    worker, _, _ = prepared
    work, controller, capture_dir, review_dir, aggregate = visual_fixture(worker)
    reject_positive_visual(review_dir, aggregate)
    if fault == "incomplete":
        aggregate["reviews"].pop()
    if fault == "uncertain":
        aggregate["generation_state_uncertain"] = True
    write_json(review_dir / "aggregate.json", aggregate)
    fixture = worker.root / "fixtures" / work.name / "M1"
    host = worker.root / ("host-state-" + work.name)
    binding = runner.load(work / "frozen-inputs.json")
    prepared_job = (work.name, work, controller, fixture, host,
                    {key: binding[key] for key in ("controller", "fixture")})
    harness = managed_job_fixture(worker, monkeypatch, loop_code=0, prepared_job=prepared_job)
    def command(argv, **kwargs):
        if "llmstack.tools.check_spark_capture" in argv:
            assert kwargs["check"] is False
            harness.calls.append(tuple(str(a) for a in argv))
            return 9 if fault == "wrong_exit" else 1
        return harness.command(argv, **kwargs)
    monkeypatch.setattr(worker, "command", command)
    monkeypatch.setattr(worker, "accepted", lambda *a, **k: {
        "status": "accepted", "stage": "M1", "work": str(work), "passed": 12, "total": 12})
    monkeypatch.setattr(worker.helper, "browser_tree_hash", lambda *a: "b" * 64 if fault == "wrong_product" else "a" * 64)
    actual_run_job, visited = worker.run_job, []
    def run_job(model, stage, previous=None, *_):
        visited.append((model["label"], stage))
        if (model["label"], stage) == ("qwen36", "M1"):
            return actual_run_job(model, stage, previous)
        return fake_outcome(worker, model, stage)
    monkeypatch.setattr(worker, "run_job", run_job)
    assert worker.run() == 2
    assert visited[:2] == [("qwen36", "Wordfreq"), ("qwen4", "Wordfreq")]
    assert sum("llmstack.tools.check_spark_capture" in call for call in harness.calls) == 1
    assert ("qwen36", "M2") not in visited
    if fault is None:
        assert worker.result["status"] == "bounded_failure"
        assert ("qwen4", "M6") in visited
        outcome = worker.result["spark"]["qwen36"][0]
        assert outcome["status"] == "failed" and outcome["reason"] == "conclusive_visual_rejection"
        assert runner.load(work / "M1-gate.json") == outcome
    else:
        assert worker.result["status"] == "blocked"
        assert ("qwen4", "M1") not in visited
        assert not (work / "M1-gate.json").exists()


@pytest.mark.parametrize("occupied", [False, True])
def test_relay_port_preflight_uses_exclusive_loopback_bind(monkeypatch, occupied):
    calls = []
    class Socket:
        def __enter__(self): return self
        def __exit__(self, *args): calls.append("closed")
        def setsockopt(self, level, option, value):
            assert (level, option, value) == (runner.socket.SOL_SOCKET, runner.socket.SO_REUSEADDR, 1)
        def bind(self, address):
            calls.append(address)
            if occupied: raise OSError("address in use")
    monkeypatch.setattr(runner.socket, "socket", lambda *a: Socket())
    if occupied:
        with pytest.raises(LocalError, match="already occupied"):
            runner.Worker.require_relay_port_free()
    else:
        runner.Worker.require_relay_port_free()
    assert calls == [("127.0.0.1", 8766), "closed"]


def test_occupied_relay_port_never_starts_either_service(prepared, monkeypatch):
    worker, _, _ = prepared
    harness = managed_job_fixture(worker, monkeypatch)
    def occupied():
        raise LocalError("Host relay port occupied")
    monkeypatch.setattr(worker, "require_relay_port_free", occupied)
    with pytest.raises(LocalError, match="occupied"):
        worker.run_job(worker.plan["models"][0], "Wordfreq")
    assert harness.calls == [] and harness.processes == []


@pytest.mark.parametrize("fault", [None, "old_epoch", "changed_process", "active", "child_exited",
    "child_exited_after_get", "state_changed", "auth_failed"])
def test_authenticated_readiness_binds_fresh_child_epoch_before_serve(prepared, monkeypatch, fault):
    from llmstack import omlx_relay
    worker, _, _ = prepared
    name, work, controller, fixture, host, frozen = worker.setup(worker.plan["models"][0], "Wordfreq")
    state = {"protocol": "omlx-host-relay-v1", "status": "idle", "epoch": "fresh-epoch",
             "identity": IDENTITY, "updated_at": 123.0}
    write_json(host / "relay-state.json", state)
    calls = []
    class Process:
        pid = 333
        def poll(self):
            return 7 if fault == "child_exited" or fault == "child_exited_after_get" and "get" in calls else None
    class Socket:
        def __enter__(self): return self
        def __exit__(self, *args): return None
    def connect(address, timeout):
        calls.append(("connect", address, timeout))
        return Socket()
    class Client:
        def __init__(self, model, *, requester):
            assert callable(requester)
            calls.append(("client", model))
        def attestation(self):
            calls.append("get")
            if fault == "auth_failed":
                raise LocalError("Authenticated observation refused")
            if fault == "state_changed":
                write_json(host / "relay-state.json", {**state, "status": "uncertain"})
            return {"epoch": "old-epoch" if fault == "old_epoch" else "fresh-epoch",
                    "identity": {**IDENTITY, "create_time": 101.0} if fault == "changed_process" else IDENTITY,
                    "request_state": "active" if fault == "active" else "idle",
                    "accepting_requests": True, "contract_verification_pending": False}
        def close(self):
            calls.append("closed")
    monkeypatch.setattr(runner.socket, "create_connection", connect)
    monkeypatch.setattr(omlx_relay, "OMLXRelayClient", Client)
    path = work / "relay-ready.json"
    if fault:
        with pytest.raises(LocalError):
            worker.relay_ready(Process(), host, controller, worker.plan["models"][0], path)
        assert not path.exists()
    else:
        worker.relay_ready(Process(), host, controller, worker.plan["models"][0], path)
        assert runner.load(path) == {"epoch": "fresh-epoch", "identity": IDENTITY, "child_pid": 333,
                                     "relay_state_sha256": runner.sha(host / "relay-state.json"),
                                     "authenticated_get": True}
    if fault != "child_exited":
        assert calls.count("get") == 1 and calls[-1] == "closed"
        model = next(c[1] for c in calls if isinstance(c, tuple) and c[0] == "client")
        assert model["base_url"] == "http://host.docker.internal:8766/v1"
        assert model["api_key_file"] == str(worker.root / "client-secret/relay.key")
    else:
        assert calls == []


def test_relay_socket_readiness_is_bounded_and_never_uses_native_post(prepared, monkeypatch):
    worker, _, _ = prepared
    name, work, controller, fixture, host, frozen = worker.setup(worker.plan["models"][0], "Wordfreq")
    write_json(host / "relay-state.json", {"protocol": "omlx-host-relay-v1", "status": "idle",
               "epoch": "fresh", "identity": IDENTITY})
    ticks = iter((0, 0, 11))
    monkeypatch.setattr(runner.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(runner.time, "sleep", lambda *a: None)
    def refused(*a, **k):
        raise ConnectionRefusedError()
    monkeypatch.setattr(runner.socket, "create_connection", refused)
    with pytest.raises(LocalError, match="socket did not become ready"):
        worker.relay_ready(SimpleNamespace(pid=333, poll=lambda: None), host, controller,
                           worker.plan["models"][0], work / "relay-ready.json")
    assert not (work / "relay-ready.json").exists()


def test_readiness_uses_real_relay_constructor_and_inherited_reasoning_policy(prepared, monkeypatch):
    from llmstack import omlx, omlx_relay
    from llmstack.generation_policy import reasoning_policy
    worker, _, _ = prepared
    model = copy.deepcopy(worker.plan["models"][0])
    model["config"].update(thinking_mode="on", thinking_budget_tokens=2048)
    model["config"]["session"]["output_tokens"] = 8192
    assert "thinking_mode" not in model["config"]["models"][model["config"]["active_model"]]
    name, work, controller, fixture, host, frozen = worker.setup(model, "Wordfreq")
    write_json(host / "relay-state.json", {"protocol": "omlx-host-relay-v1", "status": "idle",
               "epoch": "fresh", "identity": IDENTITY})
    class Socket:
        def __enter__(self): return self
        def __exit__(self, *args): return None
    monkeypatch.setattr(runner.socket, "create_connection", lambda *a, **k: Socket())
    calls = []
    def request(url, payload=None, *, token=None, timeout=30):
        calls.append((url, payload, token, timeout))
        return {"epoch": "fresh", "identity": IDENTITY, "request_state": "idle",
                "accepting_requests": True, "contract_verification_pending": False, "assets": {}, "settings": {}}
    def validate(value, relay_model):
        assert relay_model["transport"] == "host-relay-v1"
        assert relay_model["base_url"] == "http://host.docker.internal:8766/v1"
        assert relay_model["thinking_mode"] == "on"
        assert relay_model["thinking_budget_tokens"] == 2048
        assert reasoning_policy(relay_model)["enabled"] is True
        return value
    monkeypatch.setattr(omlx, "_read_key", lambda selected: "offline-key")
    monkeypatch.setattr(omlx, "_request_json", request)
    monkeypatch.setattr(omlx_relay, "validate_attestation", validate)
    # The real constructor and real _call run; only local credential/HTTP reads
    # and full attestation validation are replaced by explicit offline evidence.
    worker.relay_ready(SimpleNamespace(pid=333, poll=lambda: None), host, controller,
                       model, work / "relay-ready.json")
    assert calls == [("http://127.0.0.1:8766/relay/attestation", None, "offline-key", 5)]
    assert runner.load(work / "relay-ready.json")["authenticated_get"] is True


@pytest.mark.parametrize("kind", ["post", "wrong_route", "wrong_host"])
def test_startup_observation_requester_cannot_submit_or_redirect_native_work(prepared, monkeypatch, kind):
    from llmstack import omlx, omlx_relay
    worker, _, _ = prepared
    name, work, controller, fixture, host, frozen = worker.setup(worker.plan["models"][0], "Wordfreq")
    write_json(host / "relay-state.json", {"protocol": "omlx-host-relay-v1", "status": "idle",
               "epoch": "fresh", "identity": IDENTITY})
    class Socket:
        def __enter__(self): return self
        def __exit__(self, *args): return None
    monkeypatch.setattr(runner.socket, "create_connection", lambda *a, **k: Socket())
    def forbidden(*a, **k):
        pytest.fail("Invalid route reached the HTTP requester")
    monkeypatch.setattr(omlx, "_request_json", forbidden)
    class Client:
        def __init__(self, model, *, requester):
            self.requester = requester
        def attestation(self):
            url = {"post": "http://host.docker.internal:8766/relay/attestation",
                   "wrong_route": "http://host.docker.internal:8766/relay/request",
                   "wrong_host": "http://external.invalid/relay/attestation"}[kind]
            return self.requester(url, {} if kind == "post" else None, token="offline")
        def close(self): pass
    monkeypatch.setattr(omlx_relay, "OMLXRelayClient", Client)
    with pytest.raises(LocalError, match="only the exact"):
        worker.relay_ready(SimpleNamespace(pid=333, poll=lambda: None), host, controller,
                           worker.plan["models"][0], work / "relay-ready.json")


def readiness_rejection_fixture(worker, monkeypatch, *, fault=None):
    """Saved shape of the actual zero-native Headroom 400 startup rejection."""
    harness = managed_job_fixture(worker, monkeypatch)
    def command(argv, **kwargs):
        code = harness.command(argv, **kwargs)
        if argv[-1] != "loop":
            return code
        work = Path(worker.result["last_stage"]["work"])
        stage = worker.result["last_stage"]["stage"]
        directory = work / stage
        for filename in ("ledger.json", "runtime.json", "state.json", "summary.json"):
            (directory / filename).unlink()
        (directory / "native-budget.lock").touch()
        native = runner.load(directory / "native-budget.json")
        native.update(native_calls=0, input_tokens=0, output_tokens=0)
        if fault == "native_used": native["native_calls"] = 1
        if fault == "bool_counter": native["input_tokens"] = False
        write_json(directory / "native-budget.json", native)
        relay_path = worker.root / ("host-state-" + work.name) / "relay-state.json"
        relay = runner.load(relay_path)
        relay.update(protocol="omlx-host-relay-v1", epoch="fresh", updated_at=100.0)
        write_json(relay_path, relay)
        write_json(work / "relay-ready.json", {"authenticated_get": True, "epoch": "fresh",
                   "identity": IDENTITY, "relay_state_sha256": runner.sha(relay_path)})
        if fault == "relay_operation":
            relay.update(last_completed_operation_id="some-tokenization", updated_at=101.0)
            write_json(relay_path, relay)
        session_path = worker.root / "state" / (work.name + "-" + stage) / "session.json"
        session = runner.load(session_path)
        session.update(phase="not_ready", tool_gate_passed=False,
                       requests={"completed": 0, "errors": 1, "rejected": 1, "truncated": 0,
                                 "prompt_tokens": 0, "completion_tokens": 0, "usage_reported": 0})
        if fault == "requests_used": session["requests"]["completed"] = 1
        write_json(session_path, session)
        events = [
            {"event": "session_start"},
            {"event": "headroom_route_verified"},
            {"event": "activity", "state": "started", "kind": "loop", "activity_id": "owned-loop"},
            {"event": "request_start"},
            {"event": "request", "status": "error", "submitted": False, "http_status": 400},
            {"event": "headroom_route_error", "error": "Headroom returned HTTP 400"},
            {"event": "tool_gate", "passed": False, "error": "Headroom returned HTTP 400"},
            {"event": "activity", "state": "failed", "kind": "loop", "activity_id": "owned-loop"},
        ]
        for event in events:
            event.update(session_id=session["session_id"], model=session["model"],
                         config_sha256=session["config_sha256"])
        if fault == "submitted": events[4]["submitted"] = True
        if fault == "http_uncertain": events[4]["http_status"] = 500
        if fault == "gate_passed": events[6]["passed"] = True
        if fault == "wrong_journal_owner": events[4]["session_id"] = "another-session"
        if fault == "wrong_journal_config": events[4]["config_sha256"] = "0" * 64
        if fault == "wrong_activity": events[-1]["activity_id"] = "other-loop"
        if fault == "duplicate_request": events.insert(5, dict(events[4]))
        if fault == "gate_only": events = [events[6]]
        journal = session_path.parent / "logs" / ("kowalski-" + session["session_id"] + ".jsonl")
        journal.parent.mkdir()
        if fault != "missing_journal":
            journal.write_text("" if fault == "blank_journal" else "".join(json.dumps(event) + "\n" for event in events))
        if fault == "partial_runtime": write_json(directory / "runtime.json", {})
        if fault == "empty_role": write_json(directory / "ledger.json", {})
        if fault == "candidate_edited": (directory / "workspace" / "wordfreq.py").write_text("changed")
        return 3 if fault == "wrong_exit" else code
    monkeypatch.setattr(worker, "command", command)
    return harness


def test_proved_zero_native_readiness_rejection_fails_both_smokes_without_starting_spark(prepared, monkeypatch):
    worker, _, _ = prepared
    harness = readiness_rejection_fixture(worker, monkeypatch)
    assert worker.run() == 2
    assert worker.result["status"] == "smoke_failed"
    assert set(worker.result["wordfreq"]) == {"qwen36", "qwen4"}
    assert worker.result["spark"] == {}
    assert sum(call[-1] == "loop" for call in harness.calls) == 2
    assert sum(call[-1] == "stop" for call in harness.calls) == 2
    assert len(harness.retired) == 2
    for result in worker.result["wordfreq"].values():
        assert result["status"] == "failed"
        assert result["summary"]["status"] == "preflight_failed"
        assert result["summary"]["reason"] == "readiness_rejected_before_roles"
        assert result["summary"]["native_calls"] == result["summary"]["role_calls"] == 0
        directory = Path(result["work"]) / "Wordfreq"
        assert not any((directory / filename).exists() for filename in ("ledger.json", "runtime.json", "state.json", "summary.json"))
        assert runner.load(directory / "native-budget.json")["pending"] is None
        assert runner.inventory(directory / "workspace") == {}


@pytest.mark.parametrize("fault", ["native_used", "bool_counter", "relay_operation", "requests_used",
    "submitted", "http_uncertain", "gate_passed", "wrong_journal_owner", "wrong_journal_config",
    "wrong_activity", "duplicate_request", "gate_only", "missing_journal", "blank_journal",
    "partial_runtime", "empty_role", "candidate_edited", "wrong_exit"])
def test_missing_role_ledger_is_not_enough_to_classify_readiness_failure(prepared, monkeypatch, fault):
    worker, _, _ = prepared
    harness = readiness_rejection_fixture(worker, monkeypatch, fault=fault)
    assert worker.run() == 2
    assert worker.result["status"] == "blocked" and worker.result["wordfreq"] == {}
    assert sum(call[-1] == "loop" for call in harness.calls) == 1
    assert not any(call[-1] == "stop" for call in harness.calls)
    assert not harness.retired


def test_pre_engine_exception_does_not_apply_to_spark(prepared, monkeypatch):
    worker, _, _ = prepared
    harness = readiness_rejection_fixture(worker, monkeypatch)
    with pytest.raises(LocalError, match="pre-engine readiness"):
        worker.run_job(worker.plan["models"][0], "M1")
    assert not any(call[-1] == "stop" for call in harness.calls)
    assert not harness.retired


@pytest.mark.parametrize("stage", ["Wordfreq", "M1"])
def test_real_configuration_lock_is_frozen_before_runtime_acquisition(prepared, stage):
    from llmstack.managed_config import configuration_lock, lock_path
    worker, _, _ = prepared
    name, work, controller, fixture, host, frozen = worker.setup(worker.plan["models"][0], stage)
    config_path = controller / "llmstack_config.json"
    lifecycle_lock = lock_path(config_path)
    assert lifecycle_lock == controller / ".local/kowalski-session.lock"
    assert lifecycle_lock.read_bytes() == b""
    assert frozen["controller"][".local/kowalski-session.lock"] == runner.hashlib.sha256(b"").hexdigest()
    before = runner.inventory(controller)
    with configuration_lock(config_path):
        assert runner.inventory(controller) == before == frozen["controller"]
        with pytest.raises(LocalError, match="owns this configuration"):
            with configuration_lock(config_path):
                pytest.fail("A second managed owner acquired the lock")
    assert runner.inventory(controller) == before
    assert runner.inventory(fixture) == frozen["fixture"]
    assert runner.load(work / "frozen-inputs.json")["controller"] == before


@pytest.mark.parametrize("mutation", ["lock_contents", "extra_local_file", "controller_source", "acceptance"])
def test_frozen_inventory_still_rejects_runtime_or_source_mutations(prepared, monkeypatch, mutation):
    worker, _, _ = prepared
    harness = managed_job_fixture(worker, monkeypatch)
    def command(argv, **kwargs):
        result = harness.command(argv, **kwargs)
        if argv[-1] == "loop":
            work = Path(worker.result["last_stage"]["work"])
            controller = worker.root / "work" / ("controller-" + work.name)
            fixture = worker.root / "fixtures" / work.name / "Wordfreq"
            target = {
                "lock_contents": controller / ".local/kowalski-session.lock",
                "extra_local_file": controller / ".local/unexpected-runtime.json",
                "controller_source": controller / "llmstack/tools/run_three_loop_validation.py",
                "acceptance": fixture / "hidden_tests/test_m1_tokenize.py",
            }[mutation]
            target.write_text("unauthorized mutation")
        return result
    monkeypatch.setattr(worker, "command", command)
    assert worker.run() == 2
    assert worker.result["status"] == "blocked"
    assert "Frozen job controller or acceptance inputs changed" in worker.result["error"]
    assert worker.result["wordfreq"] == {}
    assert sum(call[-1] == "loop" for call in harness.calls) == 1
    assert not any(call[-1] == "stop" for call in harness.calls)
    assert not harness.retired


# ---- 2.18: a plan may allow retries of malformed visual replies ---------------------------------------------------------------------

import hashlib as _hashlib  # noqa: E402


def malformed_attempt(number):
    return {"attempt": number, "error": "Every visual check requires a Boolean and a specific bounded observation.",
            "finish_reason": "stop", "request_id": "r%d" % number, "content": "{}", "content_chars": 2, "content_truncated": False,
            "content_sha256": _hashlib.sha256(b"{}").hexdigest(),
            "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14}}


def retried_fixture(tmp_path, monkeypatch, allowed=2, used=1):
    worker = make_prepared(tmp_path, monkeypatch, visual_retries=allowed)[0]
    work, controller, capture_dir, review_dir, aggregate = visual_fixture(worker)
    aggregate.update(malformed_retries_allowed=allowed, malformed_retries_used=used, max_native_calls=5 * (1 + allowed))
    if used:
        path = review_dir / "desktop-title.json"
        report = runner.load(path)
        report.update(native_post_attempts=1 + used, malformed_attempts=[malformed_attempt(n) for n in range(1, used + 1)],
                      malformed_retries_allowed=allowed)
        write_json(path, report)
        for key in aggregate["usage"]:
            aggregate["usage"][key] += used * {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14}[key]
    write_json(review_dir / "aggregate.json", aggregate)
    return worker, work, controller, review_dir, aggregate


@pytest.mark.parametrize("value,ok", [(0, True), (1, True), (3, True), (4, False), (-1, False), (True, False), ("2", False), (1.5, False)])
def test_the_plan_validates_visual_retries(tmp_path, monkeypatch, value, ok):
    if ok:
        assert make_prepared(tmp_path, monkeypatch, visual_retries=value)[0].plan["visual_retries"] == value
    else:
        with pytest.raises(LocalError, match="visual_retries"):
            make_prepared(tmp_path, monkeypatch, visual_retries=value)


def test_a_retried_review_is_accepted_when_the_plan_allowed_it_and_the_usage_adds_up(tmp_path, monkeypatch):
    worker, work, controller, _, _ = retried_fixture(tmp_path, monkeypatch)
    assert worker.visual_evidence(work, "M1", controller, "qwen36") is True


@pytest.mark.parametrize("fault", ["aggregate_claims_more", "aggregate_silent", "usage_without_failed_attempt", "used_miscounted"])
def test_retry_evidence_must_match_the_plan_and_account_for_every_attempt(tmp_path, monkeypatch, fault):
    worker, work, controller, review_dir, aggregate = retried_fixture(tmp_path, monkeypatch)
    if fault == "aggregate_claims_more":
        aggregate["malformed_retries_allowed"] = 3
    elif fault == "aggregate_silent":
        aggregate.pop("malformed_retries_allowed")
    elif fault == "usage_without_failed_attempt":
        aggregate["usage"]["total_tokens"] -= 14
    else:
        aggregate["malformed_retries_used"] = 0
    write_json(review_dir / "aggregate.json", aggregate)
    with pytest.raises(LocalError):
        worker.visual_evidence(work, "M1", controller, "qwen36")


def test_retries_recorded_in_a_batch_that_did_not_allow_them_are_refused(tmp_path, monkeypatch):
    worker, work, controller, review_dir, aggregate = retried_fixture(tmp_path, monkeypatch)
    worker.plan["visual_retries"] = 0
    with pytest.raises(LocalError):
        worker.visual_evidence(work, "M1", controller, "qwen36")


@pytest.mark.parametrize("retries,expected", [(0, None), (2, "2")])
def test_the_capture_review_is_asked_for_retries_only_when_the_plan_allows_them(tmp_path, monkeypatch, retries, expected):
    worker = make_prepared(tmp_path, monkeypatch, **({"visual_retries": retries} if retries else {}))[0]
    work, controller, capture_dir, review_dir, aggregate = visual_fixture(worker)
    if retries:
        aggregate.update(malformed_retries_allowed=retries, malformed_retries_used=0, max_native_calls=15)
        write_json(review_dir / "aggregate.json", aggregate)
    binding = runner.load(work / "frozen-inputs.json")
    prepared_job = (work.name, work, controller, worker.root / "fixtures" / work.name / "M1",
                    worker.root / ("host-state-" + work.name), {key: binding[key] for key in ("controller", "fixture")})
    harness = managed_job_fixture(worker, monkeypatch, loop_code=0, prepared_job=prepared_job)
    seen = []

    def command(argv, **kwargs):
        if "llmstack.tools.check_spark_capture" in argv:
            seen.append([str(a) for a in argv])
            return 0
        return harness.command(argv, **kwargs)
    monkeypatch.setattr(worker, "command", command)
    monkeypatch.setattr(worker, "accepted", lambda *a, **k: {"status": "accepted", "stage": "M1", "work": str(work), "passed": 12, "total": 12})
    monkeypatch.setattr(worker.helper, "browser_tree_hash", lambda *a: "a" * 64)
    worker.run_job(worker.plan["models"][0], "M1", None)
    (argv,) = seen
    if expected is None:
        assert "--malformed-retries" not in argv
    else:
        assert argv[argv.index("--malformed-retries") + 1] == expected
