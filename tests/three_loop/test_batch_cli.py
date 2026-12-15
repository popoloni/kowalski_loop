"""The generic batch tool: batch files, plans the runner accepts, layout, status, doctor, discover and the command line."""
import json
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from llmstack.m4.common import LocalError
from llmstack.tools import run_three_loop_validation as runner
from llmstack.tools import three_loop_batch as batch
from tests.three_loop.project_fixture import IDENTITY, make_project
from tests.three_loop.test_validation_runner import offline  # noqa: F401  (autouse fixture)


def batch_file(tmp_path, **changes):
    project = tmp_path / "micro/threeloop.json"
    if not project.exists():
        project = make_project(tmp_path)
    key = tmp_path / "omlx.key"
    key.write_text("secret\n")
    target = tmp_path / "weights"
    target.mkdir()
    raw = {"root": str(tmp_path / "runs"), "project": str(project),
           "model": {"api_model": "mlx-community--Fixture-4bit", "target": str(target), "api_key_file": str(key)}}
    raw.update(changes)
    path = tmp_path / "batch.json"
    path.write_text(json.dumps(raw))
    return path


# ---- the batch file --------------------------------------------------------------------------------------------------------------

def test_a_minimal_batch_file_gets_sensible_defaults(tmp_path):
    cfg = batch.load_batch(batch_file(tmp_path))
    assert cfg["profile"] == "project" and cfg["execution"] == {"backend": "local"}
    assert cfg["model"]["label"] == "mlx-community-fixture-4bit" and cfg["model"]["thinking"] == "on"
    assert cfg["model"]["thinking_budget_tokens"] == 4096 and cfg["model"]["context_tokens"] == 65536 and cfg["model"]["max_turns"] == 20
    assert cfg["name_prefix"] == "micro" and Path(cfg["project"]).name == "threeloop.json"


def test_the_project_may_be_given_as_its_folder_and_relative_paths_resolve_from_the_batch_file(tmp_path):
    folder = make_project(tmp_path).parent
    path = batch_file(tmp_path, project=folder.name, root="runs-here")
    cfg = batch.load_batch(path)
    assert cfg["project"] == str(folder / "threeloop.json") and cfg["root"] == str(tmp_path / "runs-here")


@pytest.mark.parametrize("change,message", [
    ({"surprise": 1}, "Unknown key"),
    ({"profile": "x"}, "profile must be"),
    ({"project": "nowhere/threeloop.json"}, "does not exist"),
    ({"execution": {"backend": "docker"}}, "execution.container"),
    ({"execution": {"backend": "vm"}}, "execution must be"),
    ({"profile": "spark"}, "belongs to the project profile"),
    ({"model": {"api_model": "m"}}, "model.target is required"),
    ({"model": {"api_model": "m", "target": "/x", "api_key_file": "/k", "label": "Bad Label"}}, "model.label"),
    ({"model": {"api_model": "m", "target": "/x", "api_key_file": "/k", "thinking": "maybe"}}, "model.thinking"),
    ({"model": {"api_model": "m", "target": "/x", "api_key_file": "/k", "nope": 1}}, "model must be an object"),
])
def test_invalid_batch_files_are_refused_with_a_clear_reason(tmp_path, change, message):
    with pytest.raises(LocalError, match=message):
        batch.load_batch(batch_file(tmp_path, **change))


def test_the_spark_profile_needs_docker_and_no_project(tmp_path):
    raw = json.loads(batch_file(tmp_path).read_text())
    raw.pop("project")
    raw.update(profile="spark", execution={"backend": "local"})
    with pytest.raises(LocalError, match="Docker container"):
        batch.validate_batch(raw, base=tmp_path)
    raw["execution"] = {"backend": "docker", "container": "spark-box"}
    assert batch.validate_batch(raw, base=tmp_path)["profile"] == "spark"


# ---- the plan ------------------------------------------------------------------------------------------------------------------------

def plan_for(tmp_path, name="micro-01", flags=None, **changes):
    cfg = batch.load_batch(batch_file(tmp_path, **changes))
    batch.ensure_layout(cfg)
    return cfg, batch.build_plan(cfg, name, flags=flags)


def test_the_generated_plan_is_accepted_by_the_runner_for_the_local_backend(tmp_path, monkeypatch):
    cfg, plan = plan_for(tmp_path)
    runner.validate_plan(plan)
    assert plan["profile"] == "project" and plan["execution"] == {"backend": "local"} and "container" not in plan
    entry = plan["models"][0]["config"]["models"][plan["models"][0]["label"]]
    assert entry["base_url"] == "http://127.0.0.1:8000/v1" and "transport" not in entry
    assert plan["models"][0]["host_model"]["thinking_mode"] == "on" and plan["python"] == cfg["python"]


@pytest.mark.parametrize("backend", ["local", "docker"])
def test_the_generated_config_carries_the_approvals_that_three_loop_run_requires(tmp_path, backend):
    # Found live: without them `llmstack loop` stops at once with "Set workflow.workspace_approved ...".
    changes = {"execution": {"backend": "docker", "container": "tl"}} if backend == "docker" else {}
    _, plan = plan_for(tmp_path, **changes)
    workflow = plan["models"][0]["config"]["workflow"]
    assert [workflow.get(k) for k in ("workspace_approved", "allow_verification_code", "allow_agent_edits")] == [True, True, True]


def test_the_generated_plan_is_accepted_by_the_runner_for_the_docker_backend(tmp_path):
    cfg, plan = plan_for(tmp_path, execution={"backend": "docker", "container": "box"})
    runner.validate_plan(plan)
    entry = plan["models"][0]["config"]["models"][plan["models"][0]["label"]]
    assert entry["transport"] == "host-relay-v1" and entry["base_url"] == "http://host.docker.internal:8766/v1"
    assert entry["api_key_file"] == "/run/secrets/relay.key" and plan["container"] == "box"
    assert plan["models"][0]["host_model"]["base_url"] == "http://127.0.0.1:8000/v1"


def test_a_generated_plan_prepares_and_sets_up_a_job_end_to_end(tmp_path, monkeypatch):
    cfg, plan = plan_for(tmp_path)
    monkeypatch.setattr(runner, "native_guard", lambda *a, **k: {"identity": dict(IDENTITY), "settings": {}, "settings_proof": {}, "memory": {}, "version": "x"})
    path = batch.write_plan(cfg, plan)
    worker = runner.Worker(runner.prepare(path))
    name, work, controller, fixture, host, frozen = worker.setup(worker.plan["models"][0], runner.PROJECT_STAGE)
    stage_config = runner.load(fixture / "threeloop.json")
    assert stage_config["agent"]["workspace_map"] is True and stage_config["agent"]["embed_spec"] is True
    assert stage_config["agent"]["rotate_work_items"] is True and stage_config["progress"]["noop_limit"] == 3
    assert runner.load(controller / "llmstack_config.json")["session"]["context_tokens"] == 65536


def test_options_are_layered_defaults_then_batch_file_then_flags(tmp_path):
    cfg, plan = plan_for(tmp_path, options={"max_rounds": 4, "debt": {"max_total": 5}, "engine_options": {"noop_limit": 6}},
                         flags={"max_rounds": 2, "engine_options": {"rotate_work_items": False}, "resume_from": "micro-00"})
    assert plan["max_rounds"] == 2 and plan["debt"] == {"max_total": 5} and plan["resume_from"] == {"batch": "micro-00"}
    assert plan["engine_options"]["noop_limit"] == 6 and plan["engine_options"]["rotate_work_items"] is False
    assert plan["engine_options"]["attempt_digest"] is True and plan["round_seed"] == "best_checkpoint" and plan["l3_carry"] is True


def test_debt_can_be_switched_off_and_the_spec_is_embedded_only_when_small(tmp_path):
    (tmp_path / "a").mkdir()
    _, off = plan_for(tmp_path / "a", flags={"debt": False})
    assert "debt" not in off
    (tmp_path / "b").mkdir()
    project = make_project(tmp_path / "b")
    (project.parent / "SPEC.md").write_text("x" * 50_000)
    cfg = batch.load_batch(batch_file(tmp_path / "b", project=str(project)))
    plan = batch.build_plan(cfg, "micro-01")
    assert plan["engine_options"]["workspace_map"] is True and "embed_spec" not in plan["engine_options"]


def test_thinking_off_zeroes_the_budget_and_headroom_is_optional(tmp_path):
    _, plan = plan_for(tmp_path, model={"api_model": "m1", "target": str(tmp_path), "api_key_file": str(tmp_path / "omlx.key"),
                                        "thinking": "off"})
    config = plan["models"][0]["config"]
    assert config["thinking_mode"] == "off" and config["thinking_budget_tokens"] == 0 and config["headroom"] == {}
    _, with_headroom = plan_for(tmp_path / "h", headroom={"executable": "/opt/headroom"})
    assert with_headroom["models"][0]["config"]["headroom"]["executable"] == "/opt/headroom"


def test_bad_names_and_existing_batches_are_refused(tmp_path):
    cfg, plan = plan_for(tmp_path)
    with pytest.raises(LocalError, match="batch name"):
        batch.build_plan(cfg, "Bad Name")
    batch.write_plan(cfg, plan)
    with pytest.raises(FileExistsError):
        batch.write_plan(cfg, plan)
    (Path(cfg["root"]) / "work" / "micro-07").mkdir()
    with pytest.raises(LocalError, match="already exists"):
        batch.write_plan(cfg, {**plan, "name": "micro-07"})


# ---- layout and names --------------------------------------------------------------------------------------------------------------------

def test_layout_creates_the_folders_the_recorder_and_the_relay_key_once(tmp_path):
    cfg = batch.load_batch(batch_file(tmp_path, execution={"backend": "docker", "container": "box"}))
    batch.ensure_layout(cfg)
    root = Path(cfg["root"])
    assert all((root / name).is_dir() for name in ("work", "fixtures", "state", "plans", "work/home"))
    recorder = root / "record-command.sh"
    assert recorder.read_text().startswith("#!/bin/zsh") and os.access(recorder, os.X_OK)
    key = root / "client-secret/relay.key"
    assert stat.S_IMODE(key.stat().st_mode) == 0o600 and len(key.read_text().strip()) == 64
    first = key.read_text()
    batch.ensure_layout(cfg)
    assert key.read_text() == first
    local = batch.load_batch(batch_file(tmp_path / "other"))
    batch.ensure_layout(local)
    assert not (Path(local["root"]) / "client-secret").exists() and not (Path(local["root"]) / "work/home").exists()


def test_the_next_batch_name_skips_used_ones(tmp_path):
    cfg = batch.load_batch(batch_file(tmp_path))
    batch.ensure_layout(cfg)
    assert batch.next_name(cfg) == "micro-01"
    (Path(cfg["root"]) / "work/micro-01").mkdir()
    (Path(cfg["root"]) / "plans/micro-02.json").write_text("{}")
    assert batch.next_name(cfg) == "micro-03"


# ---- status ------------------------------------------------------------------------------------------------------------------------------------

def test_status_summarizes_jobs_outcomes_and_suggests_the_next_step(tmp_path):
    cfg = batch.load_batch(batch_file(tmp_path))
    batch.ensure_layout(cfg)
    folder = Path(cfg["root"]) / "work/micro-01"
    folder.mkdir()
    (folder / "result.json").write_text(json.dumps({
        "status": "blocked", "controller_revision": "x", "settings": {"max_turns": 20}, "error": "Host relay port 8766 is already occupied; no service was started.",
        "last_stage": {"work": str(folder / "micro-01-m-project"), "stage": "project", "round": 2},
        "project_jobs": {"m": [{"round": 1, "status": "escalated", "milestone": "M2", "failing": ["AC-2.1"]},
                               {"round": 2, "status": "escalated", "milestone": "M2", "failing": ["AC-2.1"], "link_opened": {"ids": []}}]}}))
    text = batch.status_text(Path(cfg["root"]), None)
    assert "batch micro-01: blocked" in text and "job 2: escalated at M2 failing 1  (debt opened)" in text
    assert "next: A relay of an earlier batch still listens on 8766" in text


def test_status_without_a_batch_or_a_result_says_so(tmp_path):
    cfg = batch.load_batch(batch_file(tmp_path))
    batch.ensure_layout(cfg)
    assert "No batch found" in batch.status_text(Path(cfg["root"]), None)
    (Path(cfg["root"]) / "work/micro-01").mkdir()
    assert "no result.json yet" in batch.status_text(Path(cfg["root"]), "micro-01")


def test_a_bounded_failure_suggests_resuming(tmp_path):
    cfg = batch.load_batch(batch_file(tmp_path))
    folder = Path(cfg["root"]) / "work/micro-01"
    folder.mkdir(parents=True)
    (folder / "result.json").write_text(json.dumps({"status": "bounded_failure"}))
    assert "--resume-from micro-01" in batch.status_text(Path(cfg["root"]), "micro-01")


# ---- doctor --------------------------------------------------------------------------------------------------------------------------------------

def test_doctor_reports_the_project_the_model_server_and_leftovers(tmp_path, monkeypatch):
    cfg = batch.load_batch(batch_file(tmp_path))
    monkeypatch.setattr(batch, "check_omlx", lambda cfg_: (True, "oMLX fine"))
    monkeypatch.setattr(batch, "port_free", lambda port: True)
    monkeypatch.setattr(batch, "batch_processes", lambda: ([], []))
    monkeypatch.setattr(batch.shutil, "which", lambda name, path=None: "/usr/bin/" + name)
    monkeypatch.setattr(batch.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="2.1.332 (Claude Code)", stderr=""))
    rows = {check: (ok, detail) for check, ok, detail in batch.doctor(cfg)}
    assert rows["project config and SPEC"][0] is True and "3 milestones: M1 (2 criteria), M2 (2 criteria), M3 (2 criteria)" in rows["project config and SPEC"][1]
    assert rows["claude CLI on PATH"][0] is True and rows["oMLX"] == (True, "oMLX fine")
    assert rows["another batch is running"] == (True, "none") and rows["orphan relay/session processes"] == (None, "none")
    assert batch.print_doctor(batch.doctor(cfg)) == 0


def claude_rows(tmp_path, monkeypatch, version, **changes):
    cfg = batch.load_batch(batch_file(tmp_path, **changes))
    monkeypatch.setattr(batch, "check_omlx", lambda cfg_: (True, "ok"))
    monkeypatch.setattr(batch, "port_free", lambda port: True)
    monkeypatch.setattr(batch, "batch_processes", lambda: ([], []))
    seen = {}
    monkeypatch.setattr(batch.shutil, "which", lambda name, path=None: seen.update(path=path) or "/bin/" + name)
    monkeypatch.setattr(batch.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=version, stderr=""))
    return {check: (ok, detail) for check, ok, detail in batch.doctor(cfg)}, seen


def test_doctor_fails_on_a_claude_older_than_the_verified_client(tmp_path, monkeypatch):
    # Found live: Claude Code 2.1.293 started the loop but every attempt died with "Configured Read limits require >=2.1.332".
    rows, _ = claude_rows(tmp_path, monkeypatch, "2.1.293 (Claude Code)")
    ok, detail = rows["claude CLI on PATH"]
    assert ok is False and "2.1.293" in detail and "2.1.332" in detail
    assert claude_rows(tmp_path / "again", monkeypatch, "2.1.346 (Claude Code)")[0]["claude CLI on PATH"][0] is True


def test_doctor_looks_for_claude_on_the_path_the_jobs_will_use(tmp_path, monkeypatch):
    rows, seen = claude_rows(tmp_path, monkeypatch, "2.1.332 (Claude Code)", execution={"backend": "local", "env": {"PATH": "/opt/tools/bin:/usr/bin"}})
    assert seen["path"] == "/opt/tools/bin:/usr/bin" and rows["claude CLI on PATH"][0] is True


def test_doctor_fails_on_a_missing_claude_a_busy_port_and_orphans(tmp_path, monkeypatch, capsys):
    cfg = batch.load_batch(batch_file(tmp_path))
    monkeypatch.setattr(batch, "check_omlx", lambda cfg_: (False, "oMLX is not reachable"))
    monkeypatch.setattr(batch, "port_free", lambda port: False)
    monkeypatch.setattr(batch, "batch_processes", lambda: ([], ["pid 9: llmstack.omlx_host --port 8766"]))
    monkeypatch.setattr(batch.shutil, "which", lambda name, path=None: None)
    monkeypatch.setattr(batch.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""))
    assert batch.print_doctor(batch.doctor(cfg)) == 1
    out = capsys.readouterr().out
    assert "[FAIL] claude CLI on PATH" in out and "[FAIL] oMLX" in out and "[FAIL] port 8790 free" in out
    assert "[FAIL] orphan relay/session processes" in out and "pid 9" in out and "no batch is running" in out


def test_doctor_checks_the_container_for_the_docker_backend(tmp_path, monkeypatch):
    cfg = batch.load_batch(batch_file(tmp_path, execution={"backend": "docker", "container": "box"}))
    monkeypatch.setattr(batch, "check_omlx", lambda cfg_: (True, "ok"))
    monkeypatch.setattr(batch, "port_free", lambda port: True)
    monkeypatch.setattr(batch, "batch_processes", lambda: ([], []))
    monkeypatch.setattr(batch.shutil, "which", lambda name, path=None: "/usr/bin/" + name)

    def run(argv, **kwargs):
        if argv[:2] == ["docker", "inspect"]:
            return SimpleNamespace(returncode=0, stdout="true\n", stderr="")
        if argv[:2] == ["docker", "exec"]:
            return SimpleNamespace(returncode=0, stdout="/usr/local/bin/python\n/usr/local/bin/claude\nPython 3.12\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(batch.subprocess, "run", run)
    monkeypatch.setattr(batch, "container_claude_version", lambda container: "2.1.332 (Claude Code)", raising=False)
    rows = {check: ok for check, ok, _ in batch.doctor(cfg)}
    assert rows["docker container running"] is True and rows["container has python and claude"] is True and rows["relay port 8766 free"] is True
    assert rows["claude in the container"] is True


def test_doctor_fails_on_an_old_claude_inside_the_container(tmp_path, monkeypatch):
    cfg = batch.load_batch(batch_file(tmp_path, execution={"backend": "docker", "container": "box"}))
    monkeypatch.setattr(batch, "check_omlx", lambda cfg_: (True, "ok"))
    monkeypatch.setattr(batch, "port_free", lambda port: True)
    monkeypatch.setattr(batch, "batch_processes", lambda: ([], []))
    monkeypatch.setattr(batch.shutil, "which", lambda name, path=None: "/usr/bin/" + name)
    answers = {"inspect": "true\n", "which": "/usr/local/bin/python\n/usr/local/bin/claude\n"}
    monkeypatch.setattr(batch.subprocess, "run", lambda argv, **k: SimpleNamespace(
        returncode=0, stdout="2.1.293 (Claude Code)" if "--version" in argv else answers["inspect" if argv[1] == "inspect" else "which"], stderr=""))
    rows = {check: (ok, detail) for check, ok, detail in batch.doctor(cfg)}
    assert rows["claude in the container"][0] is False and "2.1.293" in rows["claude in the container"][1]


# ---- discover and docker -------------------------------------------------------------------------------------------------------------------------

def test_discover_prints_a_model_block_and_writes_the_key_only_on_request(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    (home / ".omlx").mkdir(parents=True)
    (home / ".omlx/settings.json").write_text(json.dumps({"auth": {"api_key": "sekret"}}))
    snapshot = home / ".cache/huggingface/hub/models--org--Fixture-4bit/snapshots/abc123"
    snapshot.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)

    class Response:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return json.dumps({"data": [{"id": "org--Fixture-4bit"}]}).encode()

    monkeypatch.setattr("urllib.request.urlopen", lambda request, timeout=0: Response())
    key_file = tmp_path / "omlx.key"
    args = SimpleNamespace(url="http://127.0.0.1:8000/v1", model=None, key_file=str(key_file), write_key=False)
    assert batch.discover(args) == 0
    block = json.loads(capsys.readouterr().out)["model"]
    assert block["api_model"] == "org--Fixture-4bit" and block["target"] == str(snapshot) and not key_file.exists()
    args.write_key = True
    batch.discover(args)
    assert key_file.read_text() == "sekret\n" and stat.S_IMODE(key_file.stat().st_mode) == 0o600


def test_discover_without_a_key_or_with_an_unknown_model_fails_clearly(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "empty")
    monkeypatch.delenv("OMLX_API_KEY", raising=False)
    args = SimpleNamespace(url="http://127.0.0.1:8000/v1", model=None, key_file=str(tmp_path / "k"), write_key=False)
    with pytest.raises(LocalError, match="No oMLX API key"):
        batch.discover(args)


def test_docker_commands_follow_the_verified_container_shape(tmp_path):
    cfg = batch.load_batch(batch_file(tmp_path, execution={"backend": "docker", "container": "box"}))
    commands = batch.docker_commands(cfg, "three-loop:local")
    run = commands["run"]
    assert run[:4] == ["docker", "run", "-d", "--name"] and "box" in run and "--cap-drop" in run and "ALL" in run
    assert "--add-host" in run and "host.docker.internal:host-gateway" in run
    assert f"{Path(cfg['root']) / 'work'}:/work" in run and f"{Path(cfg['root']) / 'client-secret'}:/run/secrets:ro" in run
    assert commands["build"][:2] == ["docker", "build"] and commands["build"][-1].endswith("docker/three-loop")


# ---- command line --------------------------------------------------------------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def no_batch_running(monkeypatch):
    monkeypatch.setattr(batch, "batch_processes", lambda: ([], []))


def test_init_writes_the_plan_and_start_prepares_then_runs_the_worker(tmp_path, monkeypatch, capsys):
    path = batch_file(tmp_path)
    assert batch.main(["init", str(path), "--name", "micro-09", "--max-rounds", "2", "--debt", "off"]) == 0
    plan = json.loads((tmp_path / "runs/plans/micro-09.json").read_text())
    assert plan["max_rounds"] == 2 and "debt" not in plan
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(batch.subprocess, "run", run)
    assert batch.main(["start", str(path), "--resume-from", "micro-09"]) == 0
    prepare, worker = [shlex_part for shlex_part in (call[-1] for call in calls)]
    assert "run_three_loop_validation prepare" in prepare and "run_three_loop_validation run" in worker and "micro-01" in worker
    assert json.loads((tmp_path / "runs/plans/micro-01.json").read_text())["resume_from"] == {"batch": "micro-09"}


def test_start_stops_at_the_first_failing_step_and_reports_its_code(tmp_path, monkeypatch):
    path = batch_file(tmp_path)
    codes = iter([3])
    monkeypatch.setattr(batch.subprocess, "run", lambda argv, **kw: SimpleNamespace(returncode=next(codes)))
    assert batch.main(["start", str(path)]) == 3


def test_errors_are_printed_without_a_traceback(tmp_path, capsys):
    assert batch.main(["init", str(tmp_path / "missing.json")]) == 2
    assert "Cannot read the batch file" in capsys.readouterr().err


def test_relative_batch_paths_resolve_from_the_callers_directory(tmp_path, monkeypatch, capsys):
    path = batch_file(tmp_path)
    monkeypatch.setenv("THREE_LOOP_CALLER_DIR", str(tmp_path))
    monkeypatch.chdir("/")
    assert batch.main(["init", path.name, "--name", "micro-03"]) == 0
    assert (tmp_path / "runs/plans/micro-03.json").is_file()


def test_the_launcher_script_keeps_the_callers_directory_and_uses_the_venv_python():
    script = (Path(batch.REPO) / "bin/three_loop_batch.bash").read_text()
    assert 'THREE_LOOP_CALLER_DIR="$PWD"' in script and "llmstack.tools.three_loop_batch" in script and "_python.bash" in script
    assert os.access(Path(batch.REPO) / "bin/three_loop_batch.bash", os.X_OK)


def test_resume_is_start_with_the_batch_to_continue(tmp_path, monkeypatch):
    path = batch_file(tmp_path)
    calls = []
    monkeypatch.setattr(batch.subprocess, "run", lambda argv, **kw: calls.append(argv) or SimpleNamespace(returncode=0))
    assert batch.main(["resume", str(path), "--from", "micro-04", "--max-rounds", "5"]) == 0
    plan = json.loads((tmp_path / "runs/plans/micro-01.json").read_text())
    assert plan["resume_from"] == {"batch": "micro-04"} and plan["max_rounds"] == 5 and len(calls) == 2
    with pytest.raises(SystemExit):
        batch.main(["resume", str(path)])


# ---- the shipped examples ---------------------------------------------------------------------------------------------------------------------------

EXAMPLES = Path(__file__).resolve().parents[2] / "examples/three-loop"


def example_cfg(path, tmp_path, monkeypatch):
    raw = json.loads(path.read_text())
    raw["root"] = str(tmp_path / "runs")
    (tmp_path / "weights").mkdir(exist_ok=True)
    (tmp_path / "k").write_text("x")
    raw["model"].update(target=str(tmp_path / "weights"), api_key_file=str(tmp_path / "k"))
    if "project" in raw:
        raw["project"] = str(path.parent / "threeloop.json")
    return batch.validate_batch(raw, base=path.parent)


def test_the_micro_example_batch_file_yields_a_plan_the_runner_accepts(tmp_path, monkeypatch):
    cfg = example_cfg(EXAMPLES / "micro-textkit/batch.example.json", tmp_path, monkeypatch)
    batch.ensure_layout(cfg)
    plan = batch.build_plan(cfg, "micro-01")
    runner.validate_plan(plan)
    assert plan["debt"] == {"min_stage": "M2"} and plan["max_rounds"] == 3 and plan["profile"] == "project"


def test_the_spark_example_batch_file_yields_a_plan_the_runner_accepts(tmp_path, monkeypatch):
    cfg = example_cfg(EXAMPLES / "spark-run-2d/batch.example.json", tmp_path, monkeypatch)
    cfg["options"]["reuse_wordfreq"] = "qwen4-offline-05"
    batch.ensure_layout(cfg)
    plan = batch.build_plan(cfg, "spark-01")
    runner.validate_plan(plan)
    assert plan["profile"] == "spark" and plan["reuse_wordfreq"] == {"qwen4": {"batch": "qwen4-offline-05"}} and plan["prompt_aids"] is True
    assert plan["models"][0]["host_model"]["visual_profile"]["revision"] == "qwen4-installed-current-v1"
    assert plan["container"] == "kowalski-spark" and "project" not in plan


def test_underscore_keys_are_comments_in_a_batch_file(tmp_path):
    cfg = batch.load_batch(batch_file(tmp_path, _note="hello", model={"_why": "x", "api_model": "m1", "target": str(tmp_path),
                                                                      "api_key_file": str(tmp_path / "omlx.key")}))
    assert "_note" not in cfg and "_why" not in cfg["model"]


def test_a_running_batch_fails_doctor_but_its_own_relay_is_not_called_an_orphan(tmp_path, monkeypatch, capsys):
    cfg = batch.load_batch(batch_file(tmp_path))
    monkeypatch.setattr(batch, "check_omlx", lambda cfg_: (True, "ok"))
    monkeypatch.setattr(batch, "port_free", lambda port: True)
    monkeypatch.setattr(batch, "batch_processes", lambda: (["pid 5: run_three_loop_validation _worker x"], ["pid 6: llmstack.omlx_host"]))
    monkeypatch.setattr(batch.shutil, "which", lambda name, path=None: "/usr/bin/" + name)
    monkeypatch.setattr(batch.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""))
    assert batch.print_doctor(batch.doctor(cfg)) == 1
    out = capsys.readouterr().out
    assert "[FAIL] another batch is running" in out and "[info] orphan relay/session processes" in out and "belong to the running batch" in out


def test_start_and_resume_refuse_while_another_batch_worker_runs_but_init_does_not(tmp_path, monkeypatch, capsys):
    path = batch_file(tmp_path)
    monkeypatch.setattr(batch, "batch_processes", lambda: (["pid 5: run_three_loop_validation _worker m"], []))
    monkeypatch.setattr(batch.subprocess, "run", lambda *a, **k: pytest.fail("no worker must start"))
    assert batch.main(["start", str(path)]) == 2 and batch.main(["resume", str(path), "--from", "micro-01"]) == 2
    assert "already running" in capsys.readouterr().err
    assert batch.main(["init", str(path)]) == 0


def written_plan(tmp_path, name, *flags, **changes):
    path = batch_file(tmp_path, **changes)
    assert batch.main(["init", str(path), "--name", name, *flags]) == 0
    return json.loads((Path(json.loads(path.read_text())["root"]) / "plans" / f"{name}.json").read_text())


def test_debt_classes_can_be_allowed_from_the_batch_file_or_flags(tmp_path):
    assert written_plan(tmp_path / "a", "micro-01", options={"debt": {"allow_classes": ["quality"]}})["debt"] == {"allow_classes": ["quality"]}
    plan = written_plan(tmp_path / "b", "micro-02", "--debt-allow-class", "quality", "--debt-allow-class", "real-play")
    assert plan["debt"] == {"allow_classes": ["quality", "real-play"]}
    mixed = written_plan(tmp_path / "c", "micro-03", "--debt-max-total", "4", "--debt-allow-class", "quality")
    assert mixed["debt"] == {"max_total": 4, "allow_classes": ["quality"]}
    runner.validate_plan(mixed)


def test_a_debt_class_that_may_never_be_waived_is_refused_by_the_flag_and_the_file(tmp_path):
    with pytest.raises(SystemExit):
        batch.main(["init", str(batch_file(tmp_path / "a")), "--debt-allow-class", "visual"])
    _, plan = plan_for(tmp_path / "b", options={"debt": {"allow_classes": ["visual"]}})
    with pytest.raises(LocalError, match="never be waived"):
        runner.validate_plan(plan)


def spark_file(tmp_path, **changes):
    path = batch_file(tmp_path)
    raw = json.loads(path.read_text())
    raw.pop("project")
    raw["model"]["label"] = "qwen36"
    raw.update(profile="spark", execution={"backend": "docker", "container": "box"}, **changes)
    path.write_text(json.dumps(raw))
    return path


def init_plan(path, name, *flags):
    assert batch.main(["init", str(path), "--name", name, *flags]) == 0
    return json.loads((Path(json.loads(path.read_text())["root"]) / "plans" / f"{name}.json").read_text())


def test_visual_retries_come_from_the_batch_file_or_the_flag_and_stay_off_by_default(tmp_path):
    assert "visual_retries" not in init_plan(spark_file(tmp_path / "a"), "spark-01")
    flagged = init_plan(spark_file(tmp_path / "b"), "spark-02", "--visual-retries", "2")
    assert flagged["visual_retries"] == 2
    filed = init_plan(spark_file(tmp_path / "c", options={"visual_retries": 1}), "spark-03")
    assert filed["visual_retries"] == 1
    assert "visual_retries" not in init_plan(spark_file(tmp_path / "e", options={"visual_retries": 1}), "spark-04", "--visual-retries", "0")


def test_visual_retries_are_refused_for_the_project_profile_which_has_no_visual_gate(tmp_path):
    _, plan = plan_for(tmp_path, options={"visual_retries": 1})
    with pytest.raises(LocalError, match="visual_retries"):
        runner.validate_plan(plan)
    with pytest.raises(SystemExit):
        batch.main(["init", str(batch_file(tmp_path / "x")), "--visual-retries", "9"])


def test_explore_after_comes_from_the_flag_or_the_batch_file_and_is_off_by_default(tmp_path):
    assert "explore_after" not in written_plan(tmp_path / "a", "micro-01")["engine_options"]
    flagged = written_plan(tmp_path / "b", "micro-02", "--explore-after", "2")
    assert flagged["engine_options"]["explore_after"] == 2
    filed = written_plan(tmp_path / "c", "micro-03", options={"engine_options": {"explore_after": 3}})
    assert filed["engine_options"]["explore_after"] == 3
    runner.validate_plan(flagged)
    for bad in ("1", "10"):
        with pytest.raises(SystemExit):
            batch.main(["init", str(batch_file(tmp_path / ("x" + bad))), "--explore-after", bad])
