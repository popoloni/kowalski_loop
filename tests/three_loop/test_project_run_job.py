"""run_job for the project profile: the local backend starts no relay and runs the venv python; docker keeps the relay."""
import pytest

from llmstack.tools import run_three_loop_validation as runner
from tests.three_loop.project_fixture import ALL, IDENTITY, make_project_worker
from tests.three_loop.test_validation_runner import managed_job_fixture, offline  # noqa: F401  (autouse fixture)


def start_job(worker, monkeypatch, *, loop_code):
    model = worker.plan["models"][0]
    prepared = worker.setup(model, runner.PROJECT_STAGE)
    name, work, controller, fixture, host, frozen = prepared
    harness = managed_job_fixture(worker, monkeypatch, loop_code=loop_code, prepared_job=prepared)
    monkeypatch.setattr(worker, "accepted", lambda work_, stage, *, visual=False, debt=None: {
        "status": "accepted", "stage": stage, "work": str(work_), "passed": len(ALL), "total": len(ALL)})
    monkeypatch.setattr(runner, "native_guard", lambda root, host_model, *a, **k: {"identity": IDENTITY, "settings": {}})
    return harness, worker.run_job(model, runner.PROJECT_STAGE)


def test_a_local_project_job_starts_no_relay_and_runs_the_venv_python_in_the_frozen_controller(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch)
    harness, outcome = start_job(worker, monkeypatch, loop_code=0)
    assert outcome["status"] == "accepted"
    assert not any("llmstack.omlx_host" in str(part) for call in harness.calls for part in call)
    harness.calls = [call for call in harness.calls if call[0] != "wait"]
    verbs = [call[-1] for call in harness.calls]
    assert verbs.count("serve") == verbs.count("loop") == verbs.count("stop") == 1 and verbs.count("status") >= 2
    assert all(call[0] == "/usr/bin/env" and worker.plan["python"] in call for call in harness.calls)
    controller = worker.root / "work" / f"controller-{worker.job_name('micro', runner.PROJECT_STAGE)}"
    assert set(harness.cwds) == {controller} and len(harness.processes) == 1 and harness.retired == []
    assert not (worker.root / ("host-state-" + worker.job_name("micro", runner.PROJECT_STAGE)) / "relay-state.json").exists()


def test_a_docker_project_job_still_starts_the_host_relay_first(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch, backend="docker")
    harness, outcome = start_job(worker, monkeypatch, loop_code=0)
    assert outcome["status"] == "accepted"
    assert any("llmstack.omlx_host" in str(part) for call in harness.calls for part in call)
    assert any(call[:2] == ("docker", "exec") for call in harness.calls) and harness.cwds == []
    assert len(harness.processes) == 2


def test_an_escalated_project_job_is_a_failed_round_with_its_summary_and_no_debt_decision(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch, debt=True)
    harness, outcome = start_job(worker, monkeypatch, loop_code=2)
    assert outcome["status"] == "failed" and outcome["returncode"] == 2 and "debt_refused" not in outcome
    assert outcome["summary"]["status"] == "escalated"
