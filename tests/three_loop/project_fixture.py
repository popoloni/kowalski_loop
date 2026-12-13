"""Shared helpers for the generic `project` profile tests: a tiny project, an offline worker and fake job evidence."""
import copy
import json
import shutil
import sys
from pathlib import Path

from llmstack.m4.common import write_json
from llmstack.three_loop.reference.util import digest, tree_hash
from llmstack.tools import run_three_loop_validation as runner

IDENTITY = {"pid": 123, "create_time": 100.0, "namespace": "macos-host"}
SPEC = ("# micro\n\nA tiny project.\n\n## M1 — One\n- **AC-1.1** Thing one.\n- **AC-1.2** Thing two.\n\n"
        "## M2 — Two\n- **AC-2.1** Thing three.\n- **AC-2.2** Thing four.\n\n## M3 — Three\n- **AC-3.1** Thing five.\n- **AC-3.2** Thing six.\n")
IDS = {"M1": ["AC-1.1", "AC-1.2"], "M2": ["AC-2.1", "AC-2.2"], "M3": ["AC-3.1", "AC-3.2"]}
ALL = [i for ids in IDS.values() for i in ids]


def make_project(tmp_path):
    """A frozen-style project folder: threeloop.json, SPEC.md, seed/ and hidden_tests/."""
    folder = tmp_path / "micro"
    for name in ("seed", "hidden_tests"):
        (folder / name).mkdir(parents=True)
    (folder / "seed/README.md").write_text("seed\n")
    (folder / "hidden_tests/placeholder.txt").write_text("tests\n")
    (folder / "SPEC.md").write_text(SPEC)
    config = {"project": "micro", "spec": "SPEC.md", "seed": "seed", "verify": {"tests": "hidden_tests"},
              "memory": {"enabled": True}}
    (folder / "threeloop.json").write_text(json.dumps(config))
    return folder / "threeloop.json"


def model_entry(backend="local", label="micro"):
    from llmstack.managed_config import default_config
    cfg = default_config()
    api = "fixture-model"
    direct = {"type": "omlx", "api_model": api, "ownership": "external", "target": "/host/model", "api_key_file": "/tmp/key",
              "base_url": "http://127.0.0.1:8000/v1"}
    relay = {**direct, "transport": "host-relay-v1", "base_url": "http://host.docker.internal:8766/v1",
             "api_key_file": "/run/secrets/relay.key"}
    cfg.update(active_model=label)
    cfg["models"] = {label: relay if backend == "docker" else direct}
    cfg["resources"] = {"enabled": True, "target_ram_gib": 64, "os_reserve_gib": 8, "native_limit_gib": 50, "mlx_memory_gib": 50,
                        "mlx_cache_mib": 256, "poll_seconds": .2, "max_swap_growth_gib": 1, "min_host_available_gib": 2}
    cfg["headroom"] = {"enabled": True, "executable": "/headroom/bin/headroom", "port": 8789, "guard_port": 8788}
    cfg["session"].update(context_tokens=65536, context_profile="local-64g", output_tokens=8192, auto_probe=False)
    cfg["claude"].update(max_turns=20)
    cfg["workflow"] = {"startup": "serve"}
    return {"label": label, "host_model": {"api_model": api}, "config": cfg}


def make_project_worker(tmp_path, monkeypatch, *, backend="local", **plan_extra):
    root, source = tmp_path / "run", tmp_path / "source"
    for folder in ("work", "fixtures", "state"):
        (root / folder).mkdir(parents=True)
    (source / "llmstack/tools").mkdir(parents=True)
    shutil.copy2(Path(runner.__file__), source / "llmstack/tools/run_three_loop_validation.py")
    recorder = tmp_path / "record.sh"
    recorder.write_text("# offline recorder fixture\n")
    project = make_project(tmp_path)
    plan = {"name": "batch-one", "root": str(root), "source": str(source), "python": sys.executable, "recorder": str(recorder),
            "profile": "project", "project": {"config": str(project)},
            "execution": {"backend": backend, **({"container": "offline"} if backend == "docker" else {})},
            "models": [model_entry(backend)], **plan_extra}
    plan_path = tmp_path / "plan.json"
    write_json(plan_path, plan)
    monkeypatch.setattr(runner, "native_guard", lambda *a, **k: {
        "identity": dict(IDENTITY), "settings": {"test": True}, "settings_proof": {}, "memory": {}, "version": "fixture"})
    monkeypatch.setattr(runner, "check_container", lambda name: None)
    return runner.Worker(runner.prepare(plan_path)), plan, plan_path


def job_summary(status, milestone=None, failing=(), reason_suffix="stagnation"):
    steps, seen = {}, False
    for name, ids in IDS.items():
        if status == "completed" or (milestone and not seen and name != milestone):
            steps[name] = {"status": "accepted", "active_attempt": None, "history": [], "reason": "all_tests_passed"}
        elif milestone == name:
            steps[name] = {"status": "escalated", "active_attempt": None, "history": [], "reason": reason_suffix}
            seen = True
    rows = [{"id": i, "milestone": m, "pass": i not in failing, "status": "pass" if i not in failing else "failure", "cls": "rules", "message": "m"}
            for m, ids in IDS.items() for i in ids]
    return {"status": status, "reason": f"{milestone}:{reason_suffix}" if milestone else "all_milestones_and_learning_accepted",
            "milestones": steps, "memory": {"log": [], "store": None}, "final_verification": {"results": rows,
            "summary": {"passed": sum(r["pass"] for r in rows), "total": len(rows), "unmapped": 0}}}


def write_job(worker, number, status="escalated", milestone="M2", failing=("AC-2.1",), *, inherited=None, product_text=None):
    """A finished project job on disk (summary, state, frozen inputs, product) as the runner records it after setup()."""
    model = worker.plan["models"][0]
    name, work, controller, fixture, host, frozen = worker.setup(model, runner.PROJECT_STAGE, None, number, (), None, None,
                                                                 **({"inherited": inherited} if inherited else {}))
    directory = work / runner.PROJECT_STAGE
    (directory / "product").mkdir()
    (directory / "product/app.txt").write_text(product_text or f"product of job {number}\n")
    summary = job_summary(status, milestone if status == "escalated" else None, failing)
    state = {"status": status, "steps": summary["milestones"], "memory": summary["memory"],
             "workspace_sha": tree_hash(directory / "product")}
    write_json(directory / "summary.json", summary)
    write_json(directory / "state.json", state)
    write_json(directory / "final_verify.json", summary["final_verification"])
    return work, summary


def add_checkpoint(work, milestone, *, initial=4, best=5, total=6, failing_ids=("AC-2.1",)):
    """The best-checkpoint evidence the engine leaves for an escalated milestone (paths as a local run records them)."""
    directory = work / runner.PROJECT_STAGE
    episodes = directory / "episodes" / milestone
    snapshot = episodes / "attempt_02" / "snapshot"
    snapshot.mkdir(parents=True)
    (snapshot / "app.txt").write_text(f"checkpoint of {work.name}\n")
    evidence = {"results": [{"id": i, "milestone": milestone, "pass": False} for i in failing_ids]}
    write_json(episodes / "attempt_02" / "verify.json", evidence)
    write_json(episodes / "initial_verify.json", {"results": (
        [{"id": f"p{n}", "milestone": milestone, "pass": True} for n in range(initial)]
        + [{"id": f"f{n}", "milestone": milestone, "pass": False} for n in range(total - initial)])})
    state = runner.load(directory / "state.json")
    state["steps"][milestone].update(
        best_snapshot=str(snapshot), best_workspace_sha=tree_hash(snapshot), best_passed=best, total=total,
        best_evidence=str(episodes / "attempt_02" / "verify.json"), best_evidence_sha=digest(evidence),
        best_failing=[{"id": i, "milestone": milestone, "pass": False} for i in failing_ids])
    write_json(directory / "state.json", state)
    return snapshot


def write_accepted_job(worker, number, failing=(), *, inherited=None):
    """A completed project job with every piece of evidence accepted() reads."""
    from llmstack.managed_config import digest as config_digest
    from llmstack.three_loop.reference.config import load as load_project
    model = worker.plan["models"][0]
    work, summary = write_job(worker, number, "completed", None, failing, inherited=inherited)
    name = work.name
    controller, fixture = worker.root / "work" / f"controller-{name}", worker.root / "fixtures" / name / runner.PROJECT_STAGE
    directory = work / runner.PROJECT_STAGE
    rows = summary["final_verification"]["results"]
    baseline = {"results": [{**r, "pass": False, "status": "failure"} for r in rows]}
    common = runner.load(controller / "llmstack_config.json")
    limits = {k: common["workflow"]["three_loop"][k] for k in ("max_attempts", "max_native_calls", "max_total_tokens", "max_run_seconds")}
    state = runner.load(directory / "state.json")
    state["frozen"] = summary["frozen"] = runner.Worker.expected_frozen(load_project(fixture / "threeloop.json"), limits)
    state["baseline"] = {"matrix": {r["id"]: r["milestone"] for r in rows}, "evidence_sha": digest(baseline)}
    summary["memory"] = state["memory"]
    write_json(directory / "state.json", state)
    write_json(directory / "summary.json", summary)
    for filename, value in (("baseline_verify.json", baseline), ("native-budget.json", {"pending": None, "active": False}),
                            ("ledger.json", {"pending": None, "limits": limits}),
                            ("runtime.json", {"workflow_engine": "three_loop", "model": common["active_model"],
                                              "config_sha256": config_digest(common), "cloud_fallback": False,
                                              "context_tokens": common["session"]["context_tokens"],
                                              "output_tokens": common["session"]["output_tokens"], "native_identity": IDENTITY})):
        write_json(directory / filename, value)
    return work, summary


def second_batch(first, name, **extra):
    """Prepare another batch in the same runs root (for resume tests)."""
    plan = copy.deepcopy(first.plan)
    plan.update(name=name, source=str(Path(first.root).parent / "source"), project={"config": str(Path(first.root).parent / "micro/threeloop.json")}, **extra)
    path = Path(first.root).parent / f"plan-{name}.json"
    write_json(path, plan)
    return runner.Worker(runner.prepare(path))
