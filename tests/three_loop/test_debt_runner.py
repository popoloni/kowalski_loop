"""2.14 technical debt, runner side: acceptance evidence, recovery rounds, chaining across stages and the final status."""
import json
from pathlib import Path

import pytest

from llmstack.m4.common import LocalError, write_json
from llmstack.three_loop import debt as debt_policy
from llmstack.three_loop.reference.config import load as load_project
from llmstack.three_loop.reference.util import digest
from llmstack.tools import run_three_loop_validation as runner
from tests.three_loop.test_validation_runner import IDENTITY, make_prepared, offline  # noqa: F401  (autouse fixture)

ROWS = [f"AC-1.{n}" for n in range(1, 13)]


@pytest.fixture(autouse=True)
def early_debt(monkeypatch):
    # The fixtures here are one-milestone stages; the real policy starts at M3 (tested in test_debt_policy).
    monkeypatch.setattr(debt_policy, "MIN_STAGE", "M1")


@pytest.fixture
def worker(tmp_path, monkeypatch):
    return make_prepared(tmp_path, monkeypatch, debt=True, max_rounds=3)[0]


def rows_for(failing, cls="rules"):
    return [{"id": i, "milestone": "M1", "pass": i not in failing, "status": "failure" if i in failing else "pass",
             "cls": cls, "message": "m"} for i in ROWS]


def evidence(worker, *, failing=("AC-1.3",), job_status="escalated", round_=1, cls="rules", reason="M1:stagnation"):
    """A finished M1 job on disk with every piece of evidence accepted() reads (no visual gate)."""
    model = worker.plan["models"][0]
    name, work, controller, fixture, host, frozen = worker.setup(model, "M1", round_=round_)
    directory = work / "M1"
    (directory / "product").mkdir()
    (directory / "product/index.html").write_text("<html></html>")
    project = load_project(fixture / "threeloop.json")
    rows = rows_for(failing, cls)
    final = {"results": rows, "summary": {"total": 12, "passed": 12 - len(failing), "unmapped": 0}, "scope": ["M1"]}
    baseline = {"results": [{**r, "pass": False, "status": "failure"} for r in rows]}
    limits = runner.load(controller / "llmstack_config.json")["workflow"]["three_loop"]
    limits = {key: limits[key] for key in ("max_attempts", "max_native_calls", "max_total_tokens", "max_run_seconds")}
    steps = {"M1": {"status": "escalated" if job_status == "escalated" else "accepted", "active_attempt": None,
                    "history": [], "reason": reason.split(":")[1] if job_status == "escalated" else "tests_passed_with_debt"}}
    memory = {"log": [], "store": None}
    from llmstack.managed_config import digest as config_digest
    common = runner.load(controller / "llmstack_config.json")
    write_json(directory / "runtime.json", {
        "workflow_engine": "three_loop", "model": common["active_model"], "config_sha256": config_digest(common),
        "cloud_fallback": False, "context_tokens": common["session"]["context_tokens"],
        "output_tokens": common["session"]["output_tokens"], "native_identity": IDENTITY})
    frozen_state = runner.Worker.expected_frozen(project, limits)
    state = {"status": job_status, "steps": steps, "memory": memory, "frozen": frozen_state,
             "baseline": {"matrix": {r["id"]: "M1" for r in rows}, "evidence_sha": digest(baseline)},
             "workspace_sha": worker.helper.engine_tree_hash(directory / "product")}
    summary = {"status": job_status, "reason": reason if job_status == "escalated" else "all_milestones_and_learning_accepted",
               "milestones": steps, "memory": memory, "frozen": frozen_state, "final_verification": final}
    for path, value in (("summary.json", summary), ("state.json", state), ("final_verify.json", final),
                        ("baseline_verify.json", baseline), ("native-budget.json", {"pending": None, "active": False}),
                        ("ledger.json", {"pending": None, "limits": limits})):
        write_json(directory / path, value)
    return work, summary


def basis_entry(worker, round_=1, failing=("AC-1.3",)):
    """An earlier failed round whose summary justifies the debt."""
    work = worker.root / "work" / worker.job_name("qwen36", "M1", round_)
    (work / "M1").mkdir(parents=True, exist_ok=True)
    summary = {"status": "escalated", "final_verification": {"results": rows_for(failing)}}
    write_json(work / "M1/summary.json", summary)
    return {"round": round_, "work": str(work), "failing": sorted(failing), "summary_sha256": runner.sha(work / "M1/summary.json")}


def escalated(worker, **kwargs):
    work, summary = evidence(worker, round_=2, **kwargs)
    return work, {"ids": ["AC-1.3"], "opened": ["AC-1.3"], "carried": [], "basis": [basis_entry(worker)], "job_status": "escalated"}


def test_an_escalated_stage_with_a_constant_failure_is_accepted_with_debt_and_records_its_basis(worker):
    work, record = escalated(worker)
    outcome = worker.accepted(work, "M1", debt=record)
    assert outcome["status"] == "accepted_with_debt" and (outcome["passed"], outcome["total"]) == (11, 12)
    assert outcome["debt"] == {"ids": ["AC-1.3"], "opened": ["AC-1.3"], "carried": [], "basis": record["basis"],
                               "job_status": "escalated"}


def test_the_same_evidence_without_a_debt_record_is_still_refused(worker):
    work, _ = escalated(worker)
    with pytest.raises(LocalError, match="no complete independent acceptance evidence"):
        worker.accepted(work, "M1")


def test_debt_is_refused_when_the_plan_does_not_enable_it(tmp_path, monkeypatch):
    plain = make_prepared(tmp_path, monkeypatch)[0]
    work, record = escalated(plain)
    with pytest.raises(LocalError, match="not enabled"):
        plain.accepted(work, "M1", debt=record)


@pytest.mark.parametrize("fault,message", [
    ("wider_ids", "differs from the stage evidence"),
    ("not_opened", "differs from the stage evidence|not justified"),
    ("no_basis", "lacks the earlier rounds"),
    ("basis_summary_changed", "basis evidence differs"),
    ("basis_other_failure", "basis evidence differs|not justified"),
    ("basis_wrong_round", "consecutive rounds"),
    ("basis_outside_batch", "outside this batch"),
])
def test_a_debt_record_that_the_evidence_does_not_justify_is_refused(worker, fault, message):
    work, record = escalated(worker)
    basis = record["basis"][0]
    if fault == "wider_ids":
        record["ids"] = ["AC-1.3", "AC-1.4"]
    elif fault == "not_opened":
        record["opened"] = []
    elif fault == "no_basis":
        record["basis"] = []
    elif fault == "basis_summary_changed":
        write_json(Path(basis["work"]) / "M1/summary.json", {"status": "escalated", "final_verification": {"results": rows_for(["AC-1.3"])}, "x": 1})
    elif fault == "basis_other_failure":
        record["basis"] = [basis_entry(worker, 1, failing=("AC-1.4",))]
    elif fault == "basis_wrong_round":
        record["basis"] = [{**basis, "round": 5}]
    else:
        record["basis"] = [{**basis, "work": str(worker.root / "elsewhere")}]
    with pytest.raises(LocalError, match=message):
        worker.accepted(work, "M1", debt=record)


@pytest.mark.parametrize("failing,cls", [(("AC-1.3", "AC-1.4", "AC-1.5"), "rules"), (("AC-1.3",), "visual")])
def test_policy_limits_are_enforced_again_at_acceptance(worker, failing, cls):
    work, _ = evidence(worker, round_=2, failing=failing, cls=cls)
    record = {"ids": list(failing), "opened": list(failing), "carried": [], "basis": [basis_entry(worker, 1, failing)],
              "job_status": "escalated"}
    with pytest.raises(LocalError, match="not justified"):
        worker.accepted(work, "M1", debt=record)


def test_a_completed_stage_may_keep_only_the_debt_it_inherited(worker):
    work, _ = evidence(worker, job_status="completed", failing=("AC-1.3",))
    inherited = {"ids": ["AC-1.3"], "carried": ["AC-1.3"], "opened": [], "basis": [], "job_status": "completed"}
    outcome = worker.accepted(work, "M1", debt=inherited)
    assert outcome["status"] == "accepted_with_debt" and outcome["debt"]["opened"] == [] and outcome["debt"]["carried"] == ["AC-1.3"]
    with pytest.raises(LocalError, match="no complete independent acceptance evidence"):
        worker.accepted(work, "M1", debt={**inherited, "ids": ["AC-1.9"], "carried": ["AC-1.9"]})


def test_repaired_debt_gives_a_plain_accepted_stage(worker):
    work, _ = evidence(worker, job_status="completed", failing=())
    inherited = {"ids": ["AC-1.3"], "carried": ["AC-1.3"], "opened": [], "basis": [], "job_status": "completed"}
    outcome = worker.accepted(work, "M1", debt=inherited)
    assert outcome["status"] == "accepted" and "debt" not in outcome and outcome["passed"] == outcome["total"] == 12


def test_a_completed_stage_cannot_open_new_debt(worker):
    work, _ = evidence(worker, job_status="completed", failing=("AC-1.3",))
    with pytest.raises(LocalError, match="inherited"):
        worker.accepted(work, "M1", debt={"ids": ["AC-1.3"], "carried": [], "opened": ["AC-1.3"], "basis": [], "job_status": "completed"})


# ---- recovery rounds --------------------------------------------------------------------------------------------

def failed_outcome(worker, round_, failing, stage="M1", status="escalated"):
    work = worker.root / "work" / worker.job_name("qwen36", stage, round_)
    (work / stage).mkdir(parents=True, exist_ok=True)
    summary = {"status": status, "reason": f"{stage}:stagnation", "milestones": {stage: {"status": "escalated"}},
               "final_verification": {"results": rows_for(failing)}}
    write_json(work / stage / "summary.json", summary)
    return {"status": "failed", "stage": stage, "work": str(work), "returncode": 2, "summary": summary}


def debt_outcome(worker, round_, ids=("AC-1.3",)):
    return {"status": "accepted_with_debt", "stage": "M1", "work": str(worker.root / "work" / worker.job_name("qwen36", "M1", round_)),
            "passed": 11, "total": 12,
            "debt": {"ids": list(ids), "opened": list(ids), "carried": [], "basis": [], "job_status": "escalated"}}


def recovery(worker, monkeypatch, script):
    """script: round -> (failing ids of a failed loop round) | outcome dict. Returns the calls made to run_job."""
    calls = []

    def run_job(model, stage, previous=None, round_=1, hints=(), seed_from=None, seed_source=None, *, inherited=None, prior=()):
        calls.append({"round": round_, "prior": [(e["round"], e["failing"]) for e in prior], "inherited": inherited})
        step = script[round_]
        return failed_outcome(worker, round_, step) if isinstance(step, (list, tuple)) else step

    monkeypatch.setattr(worker, "run_job", run_job)
    return calls


def test_two_rounds_with_the_same_failure_offer_the_first_as_basis_and_stop_retrying(worker, monkeypatch):
    script = {1: ["AC-1.3"], 2: debt_outcome(worker, 2)}
    calls = recovery(worker, monkeypatch, script)
    outcome = worker.run_with_recovery(worker.plan["models"][0], "M1")
    assert outcome["status"] == "accepted_with_debt" and len(outcome["recovered_after"]) == 1
    assert [c["round"] for c in calls] == [1, 2]
    assert calls[0]["prior"] == [] and calls[1]["prior"] == [(1, ["AC-1.3"])]


def test_consecutive_failed_rounds_accumulate_and_only_the_latest_is_compared(worker, monkeypatch):
    calls = recovery(worker, monkeypatch, {1: ["AC-1.3"], 2: ["AC-1.4"], 3: debt_outcome(worker, 3, ("AC-1.4",))})
    worker.run_with_recovery(worker.plan["models"][0], "M1")
    assert [c["prior"] for c in calls] == [[], [(1, ["AC-1.3"])], [(1, ["AC-1.3"]), (2, ["AC-1.4"])]]
    assert debt_policy.propose("M1", runner.STAGES, failed_outcome(worker, 3, ["AC-1.4"])["summary"], [],
                               [{"failing": ["AC-1.3"]}, {"failing": ["AC-1.4"]}])[1] is None
    assert debt_policy.propose("M1", runner.STAGES, failed_outcome(worker, 3, ["AC-1.5"])["summary"], [],
                               [{"failing": ["AC-1.3"]}, {"failing": ["AC-1.4"]}]) == (None, "failing_set_not_constant")


def test_a_round_without_loop_evidence_breaks_the_chain(worker, monkeypatch):
    rejected = worker.root / "work" / "r2"
    write_json(rejected / "M1-vision-review/aggregate.json", {"failed_checks": []})
    rejection = {"status": "failed", "stage": "M1", "work": str(rejected), "reason": "conclusive_visual_rejection"}
    calls = recovery(worker, monkeypatch, {1: ["AC-1.3"], 2: rejection, 3: ["AC-1.3"]})
    outcome = worker.run_with_recovery(worker.plan["models"][0], "M1")
    assert outcome["status"] == "failed" and [c["prior"] for c in calls] == [[], [(1, ["AC-1.3"])], []]


def test_without_the_debt_option_run_job_gets_no_debt_arguments(tmp_path, monkeypatch):
    plain = make_prepared(tmp_path, monkeypatch, max_rounds=2)[0]
    seen = []

    def run_job(model, stage, previous=None, round_=1, hints=(), seed_from=None, seed_source=None):
        seen.append(round_)
        return {"status": "failed", "stage": stage, "work": str(plain.root / "work" / "x"), "summary": {"status": "escalated"}}

    monkeypatch.setattr(plain, "run_job", run_job)
    plain.run_with_recovery(plain.plan["models"][0], "M1")
    assert seen == [1, 2]


# ---- chaining across stages and the final status ----------------------------------------------------------------

def chain(worker, monkeypatch, outcomes):
    """outcomes: stage -> status/record for the qwen36 series; everything else is accepted. Returns inheritance per stage."""
    inherited, calls = {}, []

    def run_job(model, stage, previous=None, round_=1, hints=(), seed_from=None, seed_source=None, *, inherited=None, prior=()):
        calls.append((model["label"], stage))
        if model["label"] == "qwen36":
            inherits[stage] = inherited
        base = {"stage": stage, "work": str(worker.root / "work" / f"{worker.plan['name']}-{model['label']}-{stage.lower()}")}
        record = outcomes.get(stage) if model["label"] == "qwen36" else None
        if record is None or record == "accepted":
            return {"status": "accepted", **base}
        if record == "failed":
            return {"status": "failed", **base}
        return {"status": "accepted_with_debt", **base, "debt": {"ids": record, "opened": record, "carried": [],
                                                                  "basis": [], "job_status": "escalated"}}

    inherits = inherited
    monkeypatch.setattr(worker, "run_job", run_job)
    return inherited, calls


def test_the_debt_of_one_stage_is_handed_to_the_next_and_open_debt_is_never_a_plain_success(worker, monkeypatch):
    inherited, calls = chain(worker, monkeypatch, {"M4": ["AC-4.7"], "M5": ["AC-4.7"], "M6": ["AC-4.7"]})
    assert worker.run() == 3
    assert worker.result["status"] == "completed_with_debt"
    assert inherited["M4"] is None and inherited["M5"]["ids"] == ["AC-4.7"] and inherited["M6"]["ids"] == ["AC-4.7"]
    assert [r["status"] for r in worker.result["spark"]["qwen36"]][3:] == ["accepted_with_debt"] * 3


def test_debt_repaired_before_the_last_stage_gives_a_plain_completed_run(worker, monkeypatch):
    inherited, _ = chain(worker, monkeypatch, {"M4": ["AC-4.7"]})
    assert worker.run() == 0 and worker.result["status"] == "completed"
    assert inherited["M5"]["ids"] == ["AC-4.7"] and inherited["M6"] is None


def test_a_failed_stage_after_debt_ends_the_series_as_a_bounded_failure(worker, monkeypatch):
    inherited, calls = chain(worker, monkeypatch, {"M4": ["AC-4.7"], "M5": "failed"})
    assert worker.run() == 2 and worker.result["status"] == "bounded_failure"
    assert ("qwen36", "M6") not in calls


def test_without_the_option_the_run_never_passes_inheritance(tmp_path, monkeypatch):
    plain = make_prepared(tmp_path, monkeypatch)[0]
    seen = []

    def run_job(model, stage, previous=None, *_):
        seen.append(_)
        return {"status": "accepted", "stage": stage, "work": str(plain.root / "work" / f"{plain.plan['name']}-{model['label']}-{stage.lower()}")}

    monkeypatch.setattr(plain, "run_job", run_job)
    assert plain.run() == 0 and plain.result["status"] == "completed"
    assert all(len(extra) <= 4 for extra in seen)


def quality_record(worker, **kwargs):
    work, _ = evidence(worker, round_=2, cls="quality", **kwargs)
    return work, {"ids": ["AC-1.3"], "opened": ["AC-1.3"], "carried": [], "basis": [basis_entry(worker, 1)], "job_status": "escalated"}


def test_a_quality_criterion_is_refused_at_acceptance_unless_the_plan_allows_the_class(worker, tmp_path, monkeypatch):
    work, record = quality_record(worker)
    with pytest.raises(LocalError, match="not justified"):
        worker.accepted(work, "M1", debt=record)
    allowing = make_prepared(tmp_path / "allowing", monkeypatch, debt={"allow_classes": ["quality"]}, max_rounds=3)[0]
    work, record = quality_record(allowing)
    assert allowing.accepted(work, "M1", debt=record)["status"] == "accepted_with_debt"


@pytest.mark.parametrize("bad", [{"allow_classes": ["visual"]}, {"allow_classes": "quality"}, {"allow_classes": ["rules"]},
                                 {"allow_classes": ["quality", "quality"]}])
def test_the_plan_may_name_allowed_classes_and_nothing_else(tmp_path, monkeypatch, bad):
    with pytest.raises(LocalError):
        make_prepared(tmp_path, monkeypatch, debt=bad)


# ---- run_job: the escalated job closes with debt only through the full gate -----------------------------------------

from tests.three_loop.test_validation_runner import managed_job_fixture, reject_positive_visual, visual_fixture  # noqa: E402

BASIS = {"round": 1, "work": "w", "summary_sha256": "x", "failing": ["AC-1.3"]}


def debt_job(worker, monkeypatch, *, loop_code=2, visual=True, failing=("AC-1.3",), cls="rules", reason="M1:stagnation", inherited=None, prior=(BASIS,)):
    work, controller, capture_dir, review_dir, aggregate = visual_fixture(worker)
    if not visual:
        reject_positive_visual(review_dir, aggregate)
        write_json(review_dir / "aggregate.json", aggregate)
    binding = runner.load(work / "frozen-inputs.json")
    prepared_job = (work.name, work, controller, worker.root / "fixtures" / work.name / "M1",
                    worker.root / ("host-state-" + work.name), {key: binding[key] for key in ("controller", "fixture")})
    harness = managed_job_fixture(worker, monkeypatch, loop_code=loop_code, prepared_job=prepared_job)
    summary = {"status": "escalated" if loop_code else "completed", "reason": reason if loop_code else "all_milestones_and_learning_accepted",
               "milestones": {"M1": {"status": "escalated" if loop_code else "accepted"}},
               "final_verification": {"results": rows_for(failing, cls)}}
    monkeypatch.setattr(worker, "settled_job", lambda *a, **k: summary)
    accepted_calls = []

    def accepted(work_, stage, *, visual=False, debt=None):
        accepted_calls.append({"visual": visual, "debt": debt})
        outcome = {"status": "accepted_with_debt" if failing else "accepted", "stage": stage, "work": str(work_),
                   "passed": 12 - len(failing), "total": 12}
        return {**outcome, "debt": {"ids": list(failing), "opened": list(debt["ids"]) if debt and debt["job_status"] == "escalated" else [],
                                    "carried": [], "basis": debt["basis"], "job_status": debt["job_status"]}} if failing and debt else outcome

    monkeypatch.setattr(worker, "accepted", accepted)
    monkeypatch.setattr(worker.helper, "browser_tree_hash", lambda *a: "a" * 64)
    actual = worker.command

    def command(argv, **kwargs):
        if "llmstack.tools.check_spark_capture" in argv:
            harness.calls.append(tuple(str(a) for a in argv))
            return 0 if visual else 1
        return harness.command(argv, **kwargs)

    monkeypatch.setattr(worker, "command", command)
    outcome = worker.run_job(worker.plan["models"][0], "M1", None, 1, (), None, None, inherited=inherited, prior=list(prior))
    return outcome, accepted_calls, harness, work


def test_an_escalated_job_with_a_constant_failure_passes_the_visual_gate_and_closes_with_debt(worker, monkeypatch):
    outcome, calls, harness, work = debt_job(worker, monkeypatch)
    assert outcome["status"] == "accepted_with_debt" and outcome["debt"]["opened"] == ["AC-1.3"]
    assert [c["visual"] for c in calls] == [False, True]
    assert all(c["debt"]["job_status"] == "escalated" and c["debt"]["basis"] == [BASIS] and c["debt"]["ids"] == ["AC-1.3"] for c in calls)
    assert sum("llmstack.tools.check_spark_capture" in call for call in harness.calls) == 1
    assert runner.load(work / "M1-gate.json")["status"] == "accepted_with_debt"


def test_a_visual_rejection_of_a_debt_product_is_a_plain_failure_without_debt(worker, monkeypatch):
    outcome, calls, _, work = debt_job(worker, monkeypatch, visual=False)
    assert outcome["status"] == "failed" and outcome["reason"] == "conclusive_visual_rejection" and "debt" not in outcome
    assert [c["visual"] for c in calls] == [False] and runner.load(work / "M1-gate.json")["status"] == "failed"


@pytest.mark.parametrize("kwargs,why", [({"cls": "visual"}, "ineligible_class"), ({"prior": ()}, "failing_set_not_constant"),
                                        ({"failing": ("AC-1.3", "AC-1.4", "AC-1.5")}, "too_many_failing_criteria"),
                                        ({"reason": "M1:executor_failed:request_rejected"}, "ineligible_reason")])
def test_an_ineligible_stage_fails_exactly_as_before_and_never_reaches_the_vision_gate(worker, monkeypatch, kwargs, why):
    outcome, calls, harness, work = debt_job(worker, monkeypatch, **kwargs)
    assert outcome["status"] == "failed" and outcome["debt_refused"] == why and outcome["returncode"] == 2
    assert calls == [] and not any("llmstack.tools.check_spark_capture" in call for call in harness.calls)
    assert not (work / "M1-gate.json").exists()


def test_an_allowed_quality_class_lets_the_job_close_with_debt_through_the_vision_gate(tmp_path, monkeypatch):
    allowing = make_prepared(tmp_path, monkeypatch, debt={"allow_classes": ["quality"]}, max_rounds=3)[0]
    outcome, calls, _, _ = debt_job(allowing, monkeypatch, cls="quality")
    assert outcome["status"] == "accepted_with_debt" and outcome["debt"]["opened"] == ["AC-1.3"] and [c["visual"] for c in calls] == [False, True]


def test_without_the_option_an_escalated_job_is_a_plain_failure(tmp_path, monkeypatch):
    plain = make_prepared(tmp_path, monkeypatch)[0]
    outcome, calls, _, _ = debt_job(plain, monkeypatch)
    assert outcome["status"] == "failed" and "debt_refused" not in outcome and calls == []


def test_a_completed_job_keeps_only_inherited_debt(worker, monkeypatch):
    inherited = {"ids": ["AC-1.3"], "opened": [], "carried": ["AC-1.3"], "basis": [], "job_status": "completed"}
    outcome, calls, _, _ = debt_job(worker, monkeypatch, loop_code=0, inherited=inherited, prior=())
    assert outcome["status"] == "accepted_with_debt"
    assert [c["debt"] for c in calls] == [{"ids": ["AC-1.3"], "carried": ["AC-1.3"], "opened": [], "basis": [], "job_status": "completed"}] * 2


# ---- plan validation, setup, resume and promotion ---------------------------------------------------------------------

@pytest.mark.parametrize("value,message", [
    ("yes", "Boolean or an object"), (1, "Boolean or an object"), ({"max_per_stage": 0}, "positive integer"),
    ({"max_total": True}, "positive integer"), ({"max_total": 2.5}, "positive integer"), ({"extra": 1}, "may only set"),
    ({"max_per_stage": 3, "max_total": 2}, "must not exceed"), ({"max_total": 11}, "at most 10"),
    ({"min_stage": "M9"}, "min_stage must be one of"), ({"min_stage": 3}, "min_stage must be one of")])
def test_invalid_debt_plan_values_are_refused(tmp_path, monkeypatch, value, message):
    with pytest.raises(LocalError, match=message):
        make_prepared(tmp_path, monkeypatch, debt=value)


@pytest.mark.parametrize("value", [True, False, {}, {"max_per_stage": 1}, {"max_total": 5, "min_stage": "M5"}])
def test_valid_debt_plan_values_are_accepted(tmp_path, monkeypatch, value):
    assert make_prepared(tmp_path, monkeypatch, debt=value)[0].plan["debt"] == value


def stub_preparation(worker, monkeypatch):
    """prepare_stage builds the M1 fixture whatever the stage, and records the keyword arguments it was given."""
    captured, original = {}, worker.helper.prepare_stage

    def prepare_stage(stage, out, previous_run=None, **kwargs):
        captured.update(kwargs, stage=stage)
        return original("M1", out, None, **{k: v for k, v in kwargs.items() if k != "previous_debt"})

    monkeypatch.setattr(worker.helper, "prepare_stage", prepare_stage)
    return captured


def test_setup_freezes_inherited_debt_into_the_stage_config_and_inputs(worker, monkeypatch):
    model = worker.plan["models"][0]
    previous = worker.root / "work" / f"{worker.plan['name']}-qwen36-m1"
    previous.mkdir(parents=True)
    inherited = {"ids": ["AC-1.3"], "opened": ["AC-1.3"], "carried": [], "basis": [], "job_status": "escalated"}
    verified = []
    monkeypatch.setattr(worker, "accepted", lambda work, stage, *, visual=False, debt=None: verified.append((stage, visual, debt)))
    captured = stub_preparation(worker, monkeypatch)
    name, work, controller, fixture, host, frozen = worker.setup(model, "M2", previous, inherited=inherited)
    assert verified == [("M1", True, inherited)]
    assert captured["previous_debt"] == {"ids": ["AC-1.3"], "job_status": "escalated"}
    assert runner.load(fixture / "threeloop.json")["progress"]["debt_ids"] == ["AC-1.3"]
    assert runner.load(work / "frozen-inputs.json")["debt_inherited"] == {"ids": ["AC-1.3"], "from": str(previous)}
    assert "threeloop.json" in runner.inventory(fixture)


def test_setup_without_inherited_debt_adds_nothing(worker, monkeypatch):
    name, work, controller, fixture, host, frozen = worker.setup(worker.plan["models"][0], "M1")
    assert "debt_ids" not in runner.load(fixture / "threeloop.json")["progress"]
    assert "debt_inherited" not in runner.load(work / "frozen-inputs.json")


def test_more_inherited_debt_than_the_policy_allows_cannot_be_frozen(worker, monkeypatch):
    previous = worker.root / "work" / f"{worker.plan['name']}-qwen36-m1"
    previous.mkdir(parents=True)
    monkeypatch.setattr(worker, "accepted", lambda *a, **k: None)
    stub_preparation(worker, monkeypatch)
    inherited = {"ids": [f"AC-{n}" for n in range(11)], "opened": [], "carried": [], "basis": [], "job_status": "completed"}
    with pytest.raises(ValueError, match="at most 10"):
        worker.setup(worker.plan["models"][0], "M2", previous, inherited=inherited)


class Earlier:
    """The resumed batch: its result rows and an accepted() that returns what the recorded stage evidence says."""

    def __init__(self, folder, rows):
        self.batch, self.calls = folder, []
        write_json(folder / "result.json", {"spark": {"qwen36": rows}})

    def accepted(self, work, stage, *, visual=False, debt=None):
        self.calls.append((stage, debt))
        if debt is None:
            return {"status": "accepted", "stage": stage, "work": str(work)}
        return {"status": "accepted_with_debt", "stage": stage, "work": str(work), "debt": debt}


def resumable(worker, monkeypatch, tmp_path, rows):
    folder = tmp_path / "earlier"
    folder.mkdir()
    earlier = Earlier(folder, rows)
    worker.plan["resume_from"] = {"batch": "earlier-batch"}
    monkeypatch.setattr(worker, "resumed_worker", lambda: earlier)
    return earlier


def stage_row(stage, status="accepted", **debt):
    row = {"status": status, "stage": stage, "work": f"/w/{stage}"}
    if debt:
        row["debt"] = {"opened": [], "carried": [], "basis": [], **debt}
    return row


def test_resume_reverifies_debt_stages_with_their_own_records_and_hands_the_last_debt_on(worker, monkeypatch, tmp_path):
    rows = [stage_row("M1"), stage_row("M2"),
            stage_row("M3", "accepted_with_debt", ids=["AC-3.1"], opened=["AC-3.1"], job_status="escalated"),
            stage_row("M4", "accepted_with_debt", ids=["AC-3.1"], carried=["AC-3.1"], job_status="completed"),
            {"status": "failed", "stage": "M5", "work": "/w/M5"}]
    earlier = resumable(worker, monkeypatch, tmp_path, rows)
    done, best = worker.resume_state(worker.plan["models"][0])
    assert [o["stage"] for o in done] == ["M1", "M2", "M3", "M4"] and best is None
    assert [d["job_status"] if d else None for _, d in earlier.calls] == [None, None, "escalated", "completed"]
    assert done[-1]["debt"]["ids"] == ["AC-3.1"] and all(o["reused_from"] == "earlier-batch" for o in done)


@pytest.mark.parametrize("rows", [
    [stage_row("M1"), stage_row("M2", "accepted_with_debt", ids=["AC-2.1"], carried=["AC-9.9"], job_status="completed")],
    [stage_row("M1"), {"status": "accepted_with_debt", "stage": "M2", "work": "/w/M2"}],
    [stage_row("M1"), stage_row("M2", "accepted", ids=["AC-2.1"], job_status="escalated")],
])
def test_resume_refuses_debt_that_does_not_follow_from_the_previous_stage(worker, monkeypatch, tmp_path, rows):
    resumable(worker, monkeypatch, tmp_path, rows)
    with pytest.raises(LocalError, match="does not follow"):
        worker.resume_state(worker.plan["models"][0])


def promotable(worker, status, summary_status, reason):
    from tests.three_loop.test_l3_runner import fake_job
    outcome = fake_job(worker, "M3", memory={"log": []}, reason=reason)
    path = Path(outcome["work"]) / "M3/summary.json"
    record = runner.load(path)
    write_json(path, {**record, "status": summary_status})
    return {**outcome, "status": status}


def test_a_debt_stage_that_completed_promotes_its_lessons_as_accepted(tmp_path, monkeypatch):
    carrying = make_prepared(tmp_path, monkeypatch, debt=True, l3_carry=True, l3_library=str(tmp_path / "lib"))[0]
    model = next(m for m in carrying.plan["models"] if m["label"] == "qwen4")
    outcome = promotable(carrying, "accepted_with_debt", "completed", "all_milestones_and_learning_accepted")
    assert carrying.promote_job(model, "M3", 1, outcome)["gate"] == "accepted"


def test_a_debt_stage_that_escalated_promotes_only_as_a_failed_round(tmp_path, monkeypatch):
    carrying = make_prepared(tmp_path, monkeypatch, debt=True, l3_carry=True, l3_library=str(tmp_path / "lib"))[0]
    model = next(m for m in carrying.plan["models"] if m["label"] == "qwen4")
    outcome = promotable(carrying, "accepted_with_debt", "escalated", "M3:stagnation")
    assert carrying.promote_job(model, "M3", 1, outcome)["gate"] == "failed_round"


# ---- configurable thresholds and the off switch ------------------------------------------------------------------------

def plan_with(tmp_path, monkeypatch, **debt):
    return make_prepared(tmp_path, monkeypatch, debt=debt, max_rounds=3)[0]


TWO = ("AC-1.3", "AC-1.4")


def two_failing(worker):
    work, _ = evidence(worker, round_=2, failing=TWO)
    return work, {"ids": list(TWO), "opened": list(TWO), "carried": [], "basis": [basis_entry(worker, 1, TWO)], "job_status": "escalated"}


def test_two_new_criteria_are_accepted_by_default_and_refused_when_the_plan_allows_only_one(tmp_path, monkeypatch):
    default = plan_with(tmp_path / "a", monkeypatch)  # debt: {} = every default
    work, record = two_failing(default)
    assert default.accepted(work, "M1", debt=record)["status"] == "accepted_with_debt"
    strict = plan_with(tmp_path / "b", monkeypatch, max_per_stage=1)
    work, record = two_failing(strict)
    with pytest.raises(LocalError, match="not justified"):
        strict.accepted(work, "M1", debt=record)


def test_the_plan_threshold_applies_when_a_job_decides_whether_to_open_debt(tmp_path, monkeypatch):
    strict = plan_with(tmp_path, monkeypatch, max_per_stage=1)
    outcome, calls, harness, _ = debt_job(strict, monkeypatch, failing=TWO, prior=({**BASIS, "failing": list(TWO)},))
    assert outcome["status"] == "failed" and outcome["debt_refused"] == "too_many_failing_criteria" and calls == []


def test_a_later_min_stage_in_the_plan_refuses_debt_in_an_earlier_stage(tmp_path, monkeypatch):
    late = plan_with(tmp_path, monkeypatch, min_stage="M2")
    outcome, calls, _, _ = debt_job(late, monkeypatch)
    assert outcome["status"] == "failed" and outcome["debt_refused"] == "stage_too_early" and calls == []


def test_a_larger_total_in_the_plan_lets_the_job_carry_more(tmp_path, monkeypatch):
    roomy = plan_with(tmp_path, monkeypatch, max_per_stage=3, max_total=4)
    three = ("AC-1.3", "AC-1.4", "AC-1.5")
    outcome, calls, _, _ = debt_job(roomy, monkeypatch, failing=three, prior=({**BASIS, "failing": list(three)},))
    assert outcome["status"] == "accepted_with_debt" and sorted(calls[0]["debt"]["ids"]) == list(three)


@pytest.mark.parametrize("off", [False, None])
def test_debt_off_keeps_the_previous_behaviour_everywhere(tmp_path, monkeypatch, off):
    extra = {} if off is None else {"debt": False}
    plain = make_prepared(tmp_path / "job", monkeypatch, max_rounds=2, **extra)[0]
    outcome, calls, _, _ = debt_job(plain, monkeypatch)
    assert outcome["status"] == "failed" and "debt_refused" not in outcome and calls == []
    other = make_prepared(tmp_path / "evidence", monkeypatch, max_rounds=2, **extra)[0]
    work, record = escalated(other)
    with pytest.raises(LocalError, match="not enabled"):
        other.accepted(work, "M1", debt=record)


def test_the_batch_records_which_thresholds_it_ran_with(tmp_path, monkeypatch):
    custom = plan_with(tmp_path, monkeypatch, max_per_stage=1, max_total=2, min_stage="M4")
    assert custom.debt_limits() == {"max_per_stage": 1, "max_total": 2, "min_stage": "M4", "allow_classes": []}
    assert runner.load(custom.manifest_path)["plan"]["debt"] == {"max_per_stage": 1, "max_total": 2, "min_stage": "M4"}
    allowing = plan_with(tmp_path / "allowing", monkeypatch, allow_classes=["quality"])
    assert allowing.debt_limits()["allow_classes"] == ["quality"]
    assert runner.load(allowing.manifest_path)["plan"]["debt"] == {"allow_classes": ["quality"]}


def test_acceptance_without_debt_still_works_with_a_helper_frozen_before_2_14(worker, monkeypatch):
    """A resumed batch re-verifies stages with the prepare_stage helper frozen in that older batch (two-argument functions)."""
    work, _ = evidence(worker, job_status="completed", failing=())
    current = worker.helper
    monkeypatch.setattr(current, "verify_previous", lambda previous_run, prior_stage: None)
    monkeypatch.setattr(current, "_all_pass", lambda report, stage: None)
    assert worker.accepted(work, "M1")["status"] == "accepted"
