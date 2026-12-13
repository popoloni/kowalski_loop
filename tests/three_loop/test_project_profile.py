"""The generic `project` profile and the docker|local execution backend: plans, frozen snapshot, job setup and command lines."""
import copy
import json
from pathlib import Path

import pytest

from llmstack.m4.common import LocalError, write_json
from llmstack.three_loop.reference.util import tree_hash
from llmstack.tools import run_three_loop_validation as runner
from tests.three_loop.project_fixture import IDS, IDENTITY, make_project_worker, model_entry
from tests.three_loop.test_validation_runner import offline  # noqa: F401  (autouse fixture)


def plan_of(tmp_path, monkeypatch, **extra):
    return make_project_worker(tmp_path, monkeypatch, **extra)[1]


# ---- plans ---------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("backend", ["local", "docker"])
def test_a_project_plan_is_valid_for_either_backend(tmp_path, monkeypatch, backend):
    runner.validate_plan(plan_of(tmp_path, monkeypatch, backend=backend))


@pytest.mark.parametrize("change,message", [
    ({"profile": "other"}, "profile must be"),
    ({"project": {"config": "relative/threeloop.json"}}, "project must be"),
    ({"project": {"config": "/nonexistent/threeloop.json"}}, "project must be"),
    ({"reuse_wordfreq": {"micro": {"batch": "x"}}}, "belong to the spark profile"),
    ({"execution": {"backend": "podman"}}, "execution must be"),
    ({"execution": {"backend": "docker"}}, "needs an existing container"),
])
def test_invalid_project_plans_are_refused(tmp_path, monkeypatch, change, message):
    plan = {**plan_of(tmp_path, monkeypatch), **change}
    with pytest.raises(LocalError, match=message):
        runner.validate_plan(plan)


def test_labels_are_free_for_the_project_profile_but_still_closed_for_spark(tmp_path, monkeypatch):
    plan = plan_of(tmp_path, monkeypatch)
    plan["models"][0]["label"] = "Bad Label"
    with pytest.raises(LocalError, match="lowercase"):
        runner.validate_plan(plan)
    spark = {**plan_of(tmp_path / "s", monkeypatch), "profile": "spark"}
    with pytest.raises(LocalError, match="qwen36 and qwen4"):
        runner.validate_plan(spark)


@pytest.mark.parametrize("backend,mutation,message", [
    ("local", lambda m: m["config"]["models"]["micro"].update(transport="host-relay-v1"), "talks to oMLX directly"),
    ("docker", lambda m: m["config"]["models"]["micro"].pop("transport"), "container relay profile"),
    ("local", lambda m: m["host_model"].update(api_model="other"), "same explicit api_model"),
    ("local", lambda m: m["config"]["models"]["micro"].update(api_key="secret"), "key-file references"),
    ("local", lambda m: m["config"]["claude"].update(max_turns=61), "turn limit"),
    ("local", lambda m: m["config"]["session"].update(context_tokens=4096), "at least 8192"),
    ("local", lambda m: m["config"]["session"].update(auto_probe=True), "own startup probes"),
])
def test_project_model_policy_keeps_the_safety_rules(tmp_path, monkeypatch, backend, mutation, message):
    plan = plan_of(tmp_path, monkeypatch, backend=backend)
    mutation(plan["models"][0])
    with pytest.raises(LocalError, match=message):
        runner.validate_plan(plan)


# ---- the frozen snapshot -------------------------------------------------------------------------------------------------

def test_prepare_freezes_the_project_with_the_controller_and_not_the_spark_examples(tmp_path, monkeypatch):
    worker, plan, _ = make_project_worker(tmp_path, monkeypatch)
    snapshot = Path(worker.plan["source"])
    frozen_config = Path(worker.plan["project"]["config"])
    assert frozen_config == snapshot / "project/threeloop.json" and frozen_config.is_file()
    assert (snapshot / "project/SPEC.md").is_file() and (snapshot / "project/hidden_tests/placeholder.txt").is_file()
    assert not (snapshot / "examples").exists() and worker.helper is None and worker.profile == "project"
    assert "project/SPEC.md" in runner.inventory(snapshot)


# ---- job setup, both backends ------------------------------------------------------------------------------------------------

def setup_job(worker, **kwargs):
    return worker.setup(worker.plan["models"][0], runner.PROJECT_STAGE, None, kwargs.pop("round_", 1), (), kwargs.pop("seed_from", None),
                        kwargs.pop("seed_source", None), **kwargs)


def test_local_jobs_use_host_paths_and_start_no_relay_state(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch)
    name, work, controller, fixture, host, frozen = setup_job(worker)
    cfg = runner.load(controller / "llmstack_config.json")
    root = worker.root
    assert cfg["dev_root"] == str(root / "work" / name / "project/workspace")
    assert cfg["workflow"]["three_loop"]["project_config"] == str(root / "fixtures" / name / "project/threeloop.json")
    assert cfg["workflow"]["three_loop"]["run_dir"] == str(root / "work" / name / "project")
    assert cfg["session"]["state_dir"] == str(root / "state" / f"{name}-project")
    assert cfg["models"]["micro"]["base_url"] == "http://127.0.0.1:8000/v1"
    assert name == "batch-one-micro-project" and (fixture / "SPEC.md").is_file() and (fixture / "seed/README.md").is_file()


def test_docker_jobs_keep_the_container_paths(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch, backend="docker")
    name, work, controller, fixture, host, frozen = setup_job(worker)
    cfg = runner.load(controller / "llmstack_config.json")
    assert cfg["dev_root"] == f"/work/{name}/project/workspace"
    assert cfg["workflow"]["three_loop"]["project_config"] == f"/fixtures/{name}/project/threeloop.json"
    assert cfg["session"]["state_dir"] == f"/state/{name}-project"


def test_a_round_seed_replaces_the_projects_seed_and_the_original_folder_is_untouched(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch)
    checkpoint = tmp_path / "checkpoint"
    checkpoint.mkdir()
    (checkpoint / "app.txt").write_text("best so far\n")
    name, work, controller, fixture, host, frozen = setup_job(worker, round_=2, seed_from=checkpoint,
                                                              seed_source={"kind": "best_checkpoint", "round": 1, "snapshot_sha": "a" * 64, "evidence_sha": "b" * 64})
    assert (fixture / "seed/app.txt").read_text() == "best so far\n" and not (fixture / "seed/README.md").exists()
    assert (Path(worker.plan["project"]["config"]).parent / "seed/README.md").is_file()
    assert runner.load(work / "frozen-inputs.json")["seed_source"]["kind"] == "best_checkpoint"


def test_only_the_single_project_stage_exists_and_it_never_takes_a_predecessor(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch)
    with pytest.raises(LocalError, match="one stage"):
        worker.setup(worker.plan["models"][0], "M1", None, 1, (), None, None)
    with pytest.raises(LocalError, match="one stage"):
        worker.setup(worker.plan["models"][0], runner.PROJECT_STAGE, tmp_path, 1, (), None, None)


def test_inherited_debt_is_frozen_into_the_project_config_with_its_link(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch, debt=True)
    link = {"ids": ["AC-2.1"], "opened": ["AC-2.1"], "carried": [], "from": "/x", "summary_sha256": "c" * 64, "basis": [], "milestone": "M2"}
    name, work, controller, fixture, host, frozen = setup_job(worker, inherited={"ids": ["AC-2.1"], "link": link})
    assert runner.load(fixture / "threeloop.json")["progress"]["debt_ids"] == ["AC-2.1"]
    assert runner.load(work / "frozen-inputs.json")["debt_inherited"] == link


def test_budgets_come_from_the_plan_when_given(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch, budget={"max_native_calls": 123, "max_total_tokens": 456000, "max_run_seconds": 789})
    name, work, controller, *_ = setup_job(worker)
    limits = runner.load(controller / "llmstack_config.json")["workflow"]["three_loop"]
    assert (limits["max_native_calls"], limits["max_total_tokens"], limits["max_run_seconds"]) == (123, 456000, 789)


# ---- command lines and identity ------------------------------------------------------------------------------------------------

def test_local_commands_run_the_venv_python_from_the_frozen_controller(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch, execution_env=None) if False else make_project_worker(tmp_path, monkeypatch)
    argv, extra = worker.exec_argv("batch-one-micro-project", "python", "-m", "llmstack", "serve")
    controller = worker.root / "work/controller-batch-one-micro-project"
    assert argv[0] == "/usr/bin/env" and argv[-4:] == [worker.plan["python"], "-m", "llmstack", "serve"]
    assert f"PYTHONPATH={controller}" in argv and extra == {"cwd": controller}


def test_docker_commands_keep_their_exact_shape(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch, backend="docker")
    argv, extra = worker.exec_argv("job", "python", "-m", "llmstack", "loop")
    assert argv[:4] == ["docker", "exec", "-w", "/work/controller-job"] and argv[-4:] == ["/usr/local/bin/python", "-m", "llmstack", "loop"]
    assert argv[-5] == "offline" and extra == {}


def test_extra_environment_reaches_local_commands(tmp_path, monkeypatch):
    plan = plan_of(tmp_path, monkeypatch)
    plan["execution"]["env"] = {"NODE_PATH": "/opt/node_modules"}
    write_json(tmp_path / "plan2.json", {**plan, "name": "batch-two"})
    worker = runner.Worker(runner.prepare(tmp_path / "plan2.json"))
    argv, _ = worker.exec_argv("job", "node", "x.mjs")
    assert "NODE_PATH=/opt/node_modules" in argv and argv[-2:] == ["node", "x.mjs"]


def test_recorded_paths_map_back_to_the_host_for_both_backends(tmp_path, monkeypatch):
    docker, _, _ = make_project_worker(tmp_path / "d", monkeypatch, backend="docker")
    assert docker.from_recorded("/work/job/project/x") == docker.root / "work/job/project/x"
    local, _, _ = make_project_worker(tmp_path / "l", monkeypatch)
    inside = local.root / "work/job/project/x"
    assert local.from_recorded(str(inside)) == inside
    with pytest.raises(ValueError):
        local.from_recorded("/etc/passwd")


def test_the_native_identity_comes_from_the_relay_or_the_direct_listener(tmp_path, monkeypatch):
    docker, _, _ = make_project_worker(tmp_path / "d", monkeypatch, backend="docker")
    assert docker.record_identity({"host_backend_identity": IDENTITY, "backend_pid": 5}) == IDENTITY
    local, _, _ = make_project_worker(tmp_path / "l", monkeypatch)
    assert local.record_identity({"backend_pid": 123, "backend_create_time": 100.0}) == {"pid": 123, "create_time": 100.0}
    assert runner.same_identity(local.record_identity({"backend_pid": 123, "backend_create_time": 100.0}), IDENTITY)


def test_the_local_environment_check_needs_the_venv_python_and_the_claude_cli(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch)
    monkeypatch.setattr(runner.shutil, "which", lambda name: None)
    with pytest.raises(LocalError, match="Claude CLI"):
        worker.check_environment()
    monkeypatch.setattr(runner.shutil, "which", lambda name: "/usr/bin/claude")
    worker.check_environment()
    worker.plan["python"] = "/nonexistent/python"
    with pytest.raises(LocalError, match="venv python"):
        worker.check_environment()


@pytest.mark.parametrize("budget", [{"max_native_calls": 0}, {"max_native_calls": 10001}, {"max_total_tokens": "1"}, {"max_run_seconds": True},
                                    {"unknown": 5}, [1]])
def test_invalid_plan_budgets_are_refused(tmp_path, monkeypatch, budget):
    plan = {**plan_of(tmp_path, monkeypatch), "budget": budget}
    with pytest.raises(LocalError, match="budget may set"):
        runner.validate_plan(plan)


def test_workspace_map_and_embed_spec_can_be_set_through_engine_options(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch, engine_options={"workspace_map": True, "embed_spec": True, "symbol_index": True})
    name, work, controller, fixture, host, frozen = setup_job(worker)
    agent = runner.load(fixture / "threeloop.json")["agent"]
    assert agent["workspace_map"] is True and agent["embed_spec"] is True and agent["symbol_index"] is True
