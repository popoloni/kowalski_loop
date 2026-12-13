"""C1 (runner side): library selection and seeding in setup, frozen-input records and promotion rules."""
import json
from pathlib import Path

import pytest

from llmstack.m4.common import write_json
from llmstack.three_loop import engine
from llmstack.three_loop.l3_library import L3Library
from llmstack.three_loop.reference import config
from llmstack.three_loop.reference.util import tree_hash
from llmstack.tools import run_three_loop_validation as runner
from tests.three_loop.test_engine import Executor, LIMITS, project, run  # noqa: F401
from tests.three_loop.test_l3_seed import LESSON, add_seed
from tests.three_loop.test_validation_runner import make_prepared, offline  # noqa: F401  (autouse fixture)

REV = "2.15-work-item-rotation"


def library_with(tmp_path, *, gate="accepted", model="qwen4", project_name="spark-run-2d-M1", stage="M1", batch="earlier"):
    library = L3Library(tmp_path / "lib")
    store = tmp_path / "store"
    store.mkdir(exist_ok=True)
    (store / "lessons.md").write_text(LESSON)
    return library, library.promote(project_name, model, store, batch=batch, job=f"{batch}-{model}-m1", stage=stage,
                                    round=1, gate=gate, controller_revision=REV)


def test_setup_seeds_the_fixture_from_the_library_and_records_the_seed(tmp_path, monkeypatch):
    _, version = library_with(tmp_path)
    worker, _, _ = make_prepared(tmp_path / "w", monkeypatch, l3_carry=True, l3_library=str(tmp_path / "lib"))
    model = next(m for m in worker.plan["models"] if m["label"] == "qwen4")
    name, work, controller, fixture, host, frozen = worker.setup(model, "M1")
    assert (fixture / "l3-seed" / "lessons.md").read_text() == LESSON
    memory = runner.load(fixture / "threeloop.json")["memory"]
    assert (memory["seed_store"], memory["seed_gate"], memory["seed_version"]) == ("l3-seed", "accepted", version["version"])
    binding = runner.load(work / "frozen-inputs.json")
    assert binding["l3_seed"] == {"version": version["version"], "store_sha": version["store_sha"],
                                  "gate": "accepted", "source_job": "earlier-qwen4-m1"}
    assert "l3-seed/lessons.md" in runner.inventory(fixture)


def test_setup_never_seeds_across_models_and_records_null_when_there_is_no_seed(tmp_path, monkeypatch):
    library_with(tmp_path, model="qwen36")
    worker, _, _ = make_prepared(tmp_path / "w", monkeypatch, l3_carry=True, l3_library=str(tmp_path / "lib"))
    model = next(m for m in worker.plan["models"] if m["label"] == "qwen4")
    name, work, controller, fixture, host, frozen = worker.setup(model, "M1")
    assert not (fixture / "l3-seed").exists() and "seed_store" not in runner.load(fixture / "threeloop.json")["memory"]
    assert runner.load(work / "frozen-inputs.json")["l3_seed"] is None


def test_l3_carry_off_changes_nothing_in_the_frozen_inputs(tmp_path, monkeypatch):
    library_with(tmp_path)
    worker, _, _ = make_prepared(tmp_path / "w", monkeypatch, l3_library=str(tmp_path / "lib"))
    model = next(m for m in worker.plan["models"] if m["label"] == "qwen4")
    name, work, controller, fixture, host, frozen = worker.setup(model, "M1")
    assert "l3_seed" not in runner.load(work / "frozen-inputs.json") and not (fixture / "l3-seed").exists()
    assert "seed_store" not in runner.load(fixture / "threeloop.json")["memory"]


def test_plan_validation_of_the_l3_keys(tmp_path, monkeypatch):
    with pytest.raises(runner.LocalError, match="l3_carry"):
        make_prepared(tmp_path / "a", monkeypatch, l3_carry="yes")
    with pytest.raises(runner.LocalError, match="absolute"):
        make_prepared(tmp_path / "b", monkeypatch, l3_library="relative/lib")


def test_expected_frozen_matches_the_engine_with_a_seed_and_detects_a_changed_seed(project, tmp_path):
    folder = add_seed(project, recheck_seed=False)
    summary = run(project, tmp_path, Executor())
    cfg = config.load(project)
    assert summary["frozen"] == runner.Worker.expected_frozen(cfg, LIMITS)
    (folder / "lessons.md").write_text(LESSON + "Altered.\n")
    assert summary["frozen"] != runner.Worker.expected_frozen(config.load(project), LIMITS)


def test_expected_frozen_has_no_memory_term_without_a_seed(project, tmp_path):
    summary = run(project, tmp_path, Executor())
    assert "memory_seed" not in summary["frozen"]
    assert summary["frozen"] == runner.Worker.expected_frozen(config.load(project), LIMITS)


# ---- promotion --------------------------------------------------------------------------------------------------

def fake_job(worker, stage, *, memory, reason="M1:stagnation", batch_job=None):
    job = batch_job or f"{worker.plan['name']}-qwen4-{stage.lower()}"
    work = worker.root / "work" / job
    store = work / stage / "memory" / "mem_abc"
    store.mkdir(parents=True)
    (store / "lessons.md").write_text(LESSON)
    write_json(work / stage / "summary.json", {"status": "escalated", "reason": reason,
                                              "memory": {**memory, "store": "/work/" + job + f"/{stage}/memory/mem_abc"}})
    fixture = worker.root / "fixtures" / job / stage
    fixture.mkdir(parents=True)
    write_json(fixture / "threeloop.json", {"project": f"spark-run-2d-{stage}"})
    return {"status": "accepted", "stage": stage, "work": str(work)}


@pytest.fixture
def carrying(tmp_path, monkeypatch):
    worker, _, _ = make_prepared(tmp_path, monkeypatch, l3_carry=True, l3_library=str(tmp_path / "lib"))
    return worker, next(m for m in worker.plan["models"] if m["label"] == "qwen4")


def test_an_accepted_stage_promotes_its_adopted_store(carrying):
    worker, model = carrying
    outcome = fake_job(worker, "M1", memory={"log": []})
    entry = worker.promote_job(model, "M1", 1, outcome)
    assert entry["gate"] == "accepted" and entry["stage"] == "M1" and entry["controller_revision"] == REV
    assert worker.result["l3"][0]["version"] == entry["version"]


def test_a_visually_rejected_stage_is_never_promoted_as_accepted(carrying):
    worker, model = carrying
    outcome = {**fake_job(worker, "M1", memory={"log": []}, reason="all_milestones_and_learning_accepted"),
               "status": "failed", "reason": "conclusive_visual_rejection"}
    entry = worker.promote_job(model, "M1", 1, outcome)
    assert entry["gate"] == "failed_round"
    assert worker.library.select("spark-run-2d-M2", "qwen4") is None


@pytest.mark.parametrize("reason", ["M3:stagnation", "M3:attempt_budget_exhausted", "M3:turn_budget_no_edits"])
def test_failed_rounds_promote_as_failed_round_and_only_a_retry_of_that_stage_sees_them(carrying, reason):
    worker, model = carrying
    outcome = {**fake_job(worker, "M3", memory={"log": []}, reason=reason), "status": "failed"}
    entry = worker.promote_job(model, "M3", 1, outcome)
    assert entry["gate"] == "failed_round"
    assert worker.library.select("spark-run-2d-M3", "qwen4", stage="M3", batch=worker.plan["name"], round_=1) is None
    assert worker.library.select("spark-run-2d-M3", "qwen4", stage="M3", batch=worker.plan["name"], round_=2)["version"] == entry["version"]
    assert worker.library.select("spark-run-2d-M4", "qwen4", stage="M4", batch=worker.plan["name"], round_=2) is None


@pytest.mark.parametrize("reason", ["M3:executor_failed:request_rejected", "M3:duration_budget_low"])
def test_infrastructure_style_failures_are_never_promoted(carrying, reason):
    worker, model = carrying
    outcome = {**fake_job(worker, "M3", memory={"log": []}, reason=reason), "status": "failed"}
    assert worker.promote_job(model, "M3", 1, outcome) is None


def test_a_store_that_is_only_the_inherited_seed_is_not_promoted_again(carrying):
    worker, model = carrying
    job = f"{worker.plan['name']}-qwen4-m1"
    outcome = fake_job(worker, "M1", memory={"log": [], "seed": {"stores": ["/work/" + job + "/M1/memory/mem_abc"]}})
    assert worker.promote_job(model, "M1", 1, outcome) is None


def test_failure_learning_store_is_promoted_as_failed_round(carrying):
    worker, model = carrying
    outcome = {**fake_job(worker, "M3", memory={"log": []}), "status": "failed"}
    job = Path(outcome["work"]).name
    summary = runner.load(Path(outcome["work"]) / "M3" / "summary.json")
    summary["memory"]["store"] = None
    summary["memory"]["failure_learning"] = {"status": "accepted", "candidate_store": f"/work/{job}/M3/memory/mem_abc"}
    write_json(Path(outcome["work"]) / "M3" / "summary.json", summary)
    assert worker.promote_job(model, "M3", 1, outcome)["gate"] == "failed_round"


def test_promotion_is_a_noop_when_l3_carry_is_off(tmp_path, monkeypatch):
    worker, _, _ = make_prepared(tmp_path, monkeypatch)
    model = worker.plan["models"][0]
    assert worker.promote_job(model, "M1", 1, fake_job(worker, "M1", memory={"log": []}, batch_job="x-qwen36-m1")) is None
    assert not (tmp_path / "run" / "l3-library").exists()
