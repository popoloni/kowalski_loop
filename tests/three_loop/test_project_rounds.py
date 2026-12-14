"""The project profile: independent acceptance, the round loop with checkpoints and technical debt, and resuming a batch."""
import json
from pathlib import Path

import pytest

from llmstack.m4.common import LocalError, write_json
from llmstack.three_loop.reference.util import tree_hash
from llmstack.tools import run_three_loop_validation as runner
from tests.three_loop.project_fixture import (ALL, IDS, add_checkpoint, make_project_worker, second_batch, write_accepted_job,
                                              write_job)
from tests.three_loop.test_validation_runner import offline  # noqa: F401  (autouse fixture)

DEBT = {"min_stage": "M1"}


def link_for(opener_work, summary_path_sha, basis, ids=("AC-2.1",), milestone="M2", carried=()):
    return {"ids": list(ids), "opened": [i for i in ids if i not in carried], "carried": list(carried), "from": str(opener_work),
            "summary_sha256": summary_path_sha, "basis": basis, "milestone": milestone}


def entry(work, number, failing=("AC-2.1",), milestone="M2"):
    return {"round": number, "work": str(work), "summary_sha256": runner.sha(work / "project/summary.json"),
            "failing": list(failing), "milestone": milestone}


def debt_chain(worker):
    """Two escalated rounds at M2 with the same failing criterion, and the link the second one opens."""
    first, _ = write_job(worker, 1, "escalated", "M2", ("AC-2.1",))
    second, _ = write_job(worker, 2, "escalated", "M2", ("AC-2.1",))
    return first, second, link_for(second, runner.sha(second / "project/summary.json"), [entry(first, 1)])


# ---- acceptance -------------------------------------------------------------------------------------------------------------

def test_a_completed_project_job_is_accepted_from_its_own_evidence(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch)
    work, _ = write_accepted_job(worker, 1)
    outcome = worker.accepted(work, runner.PROJECT_STAGE)
    assert outcome["status"] == "accepted" and outcome["passed"] == outcome["total"] == len(ALL)


@pytest.mark.parametrize("fault,message", [
    ("product_changed", "differs from its verified tree"),
    ("not_completed", "no complete independent acceptance evidence"),
    ("totals", "differs from its verified tree or its totals"),
    ("wrong_milestones", "no complete independent acceptance evidence"),
    ("fixture_changed", "do not match the frozen job"),
])
def test_acceptance_refuses_changed_or_incomplete_project_evidence(tmp_path, monkeypatch, fault, message):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch)
    work, summary = write_accepted_job(worker, 1)
    directory = work / "project"
    if fault == "product_changed":
        (directory / "product/app.txt").write_text("edited after verification\n")
    elif fault == "not_completed":
        state = runner.load(directory / "state.json"); state["status"] = "escalated"; write_json(directory / "state.json", state)
    elif fault == "totals":
        for name in ("summary.json", "final_verify.json"):
            path = directory / name
            data = runner.load(path)
            target = data["final_verification"] if name == "summary.json" else data
            target["summary"]["passed"] -= 1
            write_json(path, data)
    elif fault == "wrong_milestones":
        for name in ("summary.json", "state.json"):
            path = directory / name
            data = runner.load(path)
            (data["milestones"] if name == "summary.json" else data["steps"]).pop("M3")
            write_json(path, data)
    else:
        (worker.root / "fixtures" / work.name / "project/SPEC.md").write_text("changed\n")
    with pytest.raises(LocalError, match=message):
        worker.accepted(work, runner.PROJECT_STAGE)


def test_inherited_debt_that_follows_from_earlier_rounds_is_accepted_as_debt(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch, debt=DEBT)
    first, second, link = debt_chain(worker)
    inherited = {"ids": ["AC-2.1"], "link": link}
    work, _ = write_accepted_job(worker, 3, ("AC-2.1",), inherited=inherited)
    carrying = {"ids": ["AC-2.1"], "carried": ["AC-2.1"], "opened": [], "basis": [], "job_status": "completed"}
    outcome = worker.accepted(work, runner.PROJECT_STAGE, debt=carrying)
    assert outcome["status"] == "accepted_with_debt" and (outcome["passed"], outcome["total"]) == (len(ALL) - 1, len(ALL))
    assert outcome["debt"]["ids"] == ["AC-2.1"] and outcome["debt"]["opened"] == []


@pytest.mark.parametrize("fault,message", [
    ("wrong_ids", "not justified"),
    ("summary_changed", "differs from the recorded job"),
    ("other_milestone", "same milestone|not justified|differs"),
    ("basis_missing", "lacks the earlier rounds"),
    ("basis_failing_changed", "basis evidence differs"),
    ("basis_is_the_opener", "other rounds"),
    ("foreign_source", "outside this batch"),
])
def test_inherited_debt_the_earlier_rounds_do_not_justify_is_refused(tmp_path, monkeypatch, fault, message):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch, debt=DEBT)
    first, second, link = debt_chain(worker)
    if fault == "wrong_ids":
        link["ids"] = ["AC-2.1", "AC-1.1"]
    elif fault == "summary_changed":
        write_json(second / "project/summary.json", {**runner.load(second / "project/summary.json"), "extra": 1})
    elif fault == "other_milestone":
        link["milestone"] = "M3"
    elif fault == "basis_missing":
        link["basis"] = []
    elif fault == "basis_failing_changed":
        link["basis"][0]["failing"] = ["AC-2.2"]
    elif fault == "basis_is_the_opener":
        link["basis"] = [entry(second, 2)]
    else:
        link["from"] = str(tmp_path / "elsewhere")
    work, _ = write_accepted_job(worker, 3, ("AC-2.1",), inherited={"ids": ["AC-2.1"], "link": link})
    carrying = {"ids": ["AC-2.1"], "carried": ["AC-2.1"], "opened": [], "basis": [], "job_status": "completed"}
    with pytest.raises(LocalError, match=message):
        worker.accepted(work, runner.PROJECT_STAGE, debt=carrying)


def test_inherited_debt_needs_the_debt_option_in_the_plan(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch, debt=DEBT)
    first, second, link = debt_chain(worker)
    work, _ = write_accepted_job(worker, 3, ("AC-2.1",), inherited={"ids": ["AC-2.1"], "link": link})
    worker.plan["debt"] = False
    carrying = {"ids": ["AC-2.1"], "carried": ["AC-2.1"], "opened": [], "basis": [], "job_status": "completed"}
    with pytest.raises(LocalError, match="not enabled"):
        worker.accepted(work, runner.PROJECT_STAGE, debt=carrying)


# ---- the round loop ------------------------------------------------------------------------------------------------------------

def script_jobs(worker, monkeypatch, script):
    """Replace run_job: script[n-1] = ("completed"|"escalated", milestone, failing). Returns what each job was given."""
    given = []

    def run_job(model, stage, previous=None, round_=1, hints=(), seed_from=None, seed_source=None, *, inherited=None, prior=()):
        kind, milestone, failing = script[round_ - 1]
        given.append({"round": round_, "seed_from": seed_from, "seed_source": seed_source, "inherited": inherited, "hints": list(hints)})
        if kind == "completed":
            work, _ = write_job(worker, round_, "completed", None, failing, inherited=inherited)
            record = {"status": "accepted_with_debt" if failing else "accepted", "stage": stage, "work": str(work),
                      "passed": len(ALL) - len(failing), "total": len(ALL)}
            if failing:
                record["debt"] = {"ids": list(failing), "opened": [], "carried": list(failing), "basis": [], "job_status": "completed"}
            return record
        work, summary = write_job(worker, round_, "escalated", milestone, failing, inherited=inherited)
        add_checkpoint(work, milestone, failing_ids=failing)
        return {"status": "failed", "stage": stage, "work": str(work), "returncode": 2, "summary": summary}

    monkeypatch.setattr(worker, "run_job", run_job)
    monkeypatch.setattr(worker, "promote_job", lambda *a: None)
    return given


def test_a_project_that_completes_in_one_job_is_a_plain_success(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch)
    script_jobs(worker, monkeypatch, [("completed", None, ())])
    assert worker.run() == 0 and worker.result["status"] == "completed"
    assert worker.result["project"]["micro"]["status"] == "accepted"


def test_a_failed_round_is_retried_from_the_best_checkpoint_of_the_stalled_milestone(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch, max_rounds=3, round_seed="best_checkpoint")
    given = script_jobs(worker, monkeypatch, [("escalated", "M2", ("AC-2.1",)), ("completed", None, ())])
    assert worker.run() == 0
    assert given[0]["seed_from"] is None and given[1]["seed_from"].name == "snapshot"
    assert given[1]["seed_source"]["kind"] == "best_checkpoint" and given[1]["seed_source"]["round"] == 1
    assert "Round 1 stopped" in given[1]["hints"][0] and "index.html" not in given[1]["hints"][0]
    assert [e["status"] for e in worker.result["project_jobs"]["micro"]] == ["escalated", "completed"]
    assert worker.result["recovery"][0]["milestone"] == "M2"


def test_predecessor_rounds_restart_from_the_same_seed(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch, max_rounds=3, round_seed="predecessor")
    given = script_jobs(worker, monkeypatch, [("escalated", "M2", ("AC-2.1",)), ("completed", None, ())])
    worker.run()
    assert given[1]["seed_from"] is None


def test_the_round_budget_counts_jobs_stalled_at_the_same_milestone(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch, max_rounds=2)
    given = script_jobs(worker, monkeypatch, [("escalated", "M1", ("AC-1.1",)), ("escalated", "M2", ("AC-2.1",)),
                                               ("escalated", "M2", ("AC-2.1",)), ("completed", None, ())])
    assert worker.run() == 2 and len(given) == 3 and worker.result["status"] == "bounded_failure"
    assert worker.result["project"]["micro"]["status"] == "failed" and worker.result["project"]["micro"]["rounds"] == 3


def test_one_round_by_default_means_one_job(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch)
    given = script_jobs(worker, monkeypatch, [("escalated", "M2", ("AC-2.1",)), ("completed", None, ())])
    assert worker.run() == 2 and len(given) == 1


def test_two_rounds_with_the_same_failure_open_debt_and_the_next_job_continues_past_it(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch, max_rounds=3, debt=DEBT)
    given = script_jobs(worker, monkeypatch, [("escalated", "M2", ("AC-2.1",)), ("escalated", "M2", ("AC-2.1",)),
                                               ("completed", None, ("AC-2.1",))])
    assert worker.run() == 3 and worker.result["status"] == "completed_with_debt"
    assert given[0]["inherited"] is None and given[1]["inherited"] is None
    link = given[2]["inherited"]["link"]
    second = worker.root / "work" / worker.job_name("micro", "project", 2)
    assert link["ids"] == ["AC-2.1"] and link["milestone"] == "M2" and link["from"] == str(second)
    assert link["summary_sha256"] == runner.sha(second / "project/summary.json") and [b["round"] for b in link["basis"]] == [1]
    assert given[2]["seed_from"] == second / "project/product" and given[2]["seed_source"]["kind"] == "debt_continuation"
    assert worker.result["project_jobs"]["micro"][1]["link_opened"] == link
    assert worker.result["project"]["micro"]["status"] == "accepted_with_debt"


def test_debt_never_opens_when_the_failing_sets_differ_or_the_option_is_off(tmp_path, monkeypatch):
    differing, _, _ = make_project_worker(tmp_path / "a", monkeypatch, max_rounds=2, debt=DEBT)
    given = script_jobs(differing, monkeypatch, [("escalated", "M2", ("AC-2.1",)), ("escalated", "M2", ("AC-2.2",))])
    assert differing.run() == 2 and all(g["inherited"] is None for g in given)
    off, _, _ = make_project_worker(tmp_path / "b", monkeypatch, max_rounds=3)
    given = script_jobs(off, monkeypatch, [("escalated", "M2", ("AC-2.1",))] * 3)
    assert off.run() == 2 and len(given) == 3 and all(g["inherited"] is None for g in given)


def test_debt_is_never_opened_before_the_default_minimum_milestone(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch, max_rounds=2, debt=True)   # default: third milestone onwards
    given = script_jobs(worker, monkeypatch, [("escalated", "M2", ("AC-2.1",))] * 2)
    assert worker.run() == 2 and all(g["inherited"] is None for g in given)
    late, _, _ = make_project_worker(tmp_path / "late", monkeypatch, max_rounds=3, debt=True)
    given = script_jobs(late, monkeypatch, [("escalated", "M3", ("AC-3.1",)), ("escalated", "M3", ("AC-3.1",)), ("completed", None, ("AC-3.1",))])
    assert late.run() == 3 and given[2]["inherited"]["link"]["milestone"] == "M3"


def test_debt_carried_by_a_later_stall_keeps_the_earlier_link_in_force(tmp_path, monkeypatch):
    worker, _, _ = make_project_worker(tmp_path, monkeypatch, max_rounds=2, debt=DEBT)
    given = script_jobs(worker, monkeypatch, [("escalated", "M1", ("AC-1.1",)), ("escalated", "M1", ("AC-1.1",)),
                                               ("escalated", "M2", ("AC-1.1", "AC-2.1")), ("escalated", "M2", ("AC-1.1", "AC-2.1")),
                                               ("completed", None, ("AC-1.1", "AC-2.1"))])
    assert worker.run() == 3
    assert given[2]["inherited"]["ids"] == ["AC-1.1"] and given[4]["inherited"]["ids"] == ["AC-1.1", "AC-2.1"]
    assert given[4]["inherited"]["link"]["carried"] == ["AC-1.1"] and given[4]["inherited"]["link"]["opened"] == ["AC-2.1"]


# ---- resume -------------------------------------------------------------------------------------------------------------------------------

def earlier_result(worker, jobs, **extra):
    write_json(worker.batch / "result.json", {"status": "blocked", "project_jobs": {"micro": jobs}, **extra})


def test_resume_seeds_from_the_checkpoint_of_the_last_recorded_job(tmp_path, monkeypatch):
    first, _, _ = make_project_worker(tmp_path, monkeypatch, max_rounds=3)
    work, _ = write_job(first, 1, "escalated", "M2", ("AC-2.1",))
    snapshot = add_checkpoint(work, "M2", initial=3, best=3)    # no progress over its own start: still the best product there is
    earlier_result(first, [{"round": 1, "work": str(work), "status": "escalated", "milestone": "M2", "failing": ["AC-2.1"],
                            "summary_sha256": runner.sha(work / "project/summary.json")}])
    second = second_batch(first, "batch-two", resume_from={"batch": "batch-one"})
    seed, source, link = second.resume_project_state(second.plan["models"][0])
    assert seed["snapshot"] == snapshot and seed["passed"] == 3 and link is None
    assert source["kind"] == "best_checkpoint" and source["round"] == "batch-one round 1"


def test_resume_uses_the_job_that_was_running_when_the_batch_stopped(tmp_path, monkeypatch):
    first, _, _ = make_project_worker(tmp_path, monkeypatch)
    work, _ = write_job(first, 1, "escalated", "M3", ("AC-3.1",))
    snapshot = add_checkpoint(work, "M3")
    earlier_result(first, [], last_stage={"model": "micro", "stage": "project", "round": 1, "work": str(work)})
    second = second_batch(first, "batch-two", resume_from={"batch": "batch-one"})
    seed, source, link = second.resume_project_state(second.plan["models"][0])
    assert seed["snapshot"] == snapshot and link is None


def test_resume_without_any_job_starts_from_the_projects_own_seed(tmp_path, monkeypatch):
    first, _, _ = make_project_worker(tmp_path, monkeypatch)
    earlier_result(first, [])
    second = second_batch(first, "batch-two", resume_from={"batch": "batch-one"})
    assert second.resume_project_state(second.plan["models"][0]) == (None, None, None)


def test_a_batch_that_already_completed_cannot_be_resumed(tmp_path, monkeypatch):
    first, _, _ = make_project_worker(tmp_path, monkeypatch)
    earlier_result(first, [], project={"micro": {"status": "accepted"}})
    second = second_batch(first, "batch-two", resume_from={"batch": "batch-one"})
    with pytest.raises(LocalError, match="nothing to continue"):
        second.resume_project_state(second.plan["models"][0])


def test_resume_continues_past_debt_the_last_job_opened_after_checking_the_whole_chain(tmp_path, monkeypatch):
    first, _, _ = make_project_worker(tmp_path, monkeypatch, debt=DEBT)
    one, two, link = debt_chain(first)
    earlier_result(first, [{"round": 1, "work": str(one), "status": "escalated", "milestone": "M2", "failing": ["AC-2.1"],
                            "summary_sha256": runner.sha(one / "project/summary.json")},
                           {"round": 2, "work": str(two), "status": "escalated", "milestone": "M2", "failing": ["AC-2.1"],
                            "summary_sha256": runner.sha(two / "project/summary.json"), "link_opened": link}])
    second = second_batch(first, "batch-two", resume_from={"batch": "batch-one"}, debt=DEBT)
    seed, source, resumed_link = second.resume_project_state(second.plan["models"][0])
    assert resumed_link == link and seed["snapshot"] == two / "project/product" and source["kind"] == "debt_continuation"


def test_resume_refuses_debt_whose_chain_or_product_was_altered(tmp_path, monkeypatch):
    first, _, _ = make_project_worker(tmp_path, monkeypatch, debt=DEBT)
    one, two, link = debt_chain(first)
    jobs = [{"round": 1, "work": str(one), "status": "escalated", "milestone": "M2", "failing": ["AC-2.1"],
             "summary_sha256": runner.sha(one / "project/summary.json")},
            {"round": 2, "work": str(two), "status": "escalated", "milestone": "M2", "failing": ["AC-2.1"],
             "summary_sha256": runner.sha(two / "project/summary.json"), "link_opened": {**link, "ids": ["AC-2.1", "AC-1.1"]}}]
    earlier_result(first, jobs)
    second = second_batch(first, "batch-two", resume_from={"batch": "batch-one"}, debt=DEBT)
    with pytest.raises(LocalError, match="not justified"):
        second.resume_project_state(second.plan["models"][0])
    jobs[1]["link_opened"] = link
    earlier_result(first, jobs)
    (two / "project/product/app.txt").write_text("changed\n")
    with pytest.raises(LocalError, match="differs from its verified tree"):
        second.resume_project_state(second.plan["models"][0])


def test_a_resumed_batch_continues_the_job_numbering_in_its_own_names(tmp_path, monkeypatch):
    first, _, _ = make_project_worker(tmp_path, monkeypatch)
    work, _ = write_job(first, 1, "escalated", "M2", ("AC-2.1",))
    add_checkpoint(work, "M2")
    earlier_result(first, [{"round": 1, "work": str(work), "status": "escalated", "milestone": "M2", "failing": ["AC-2.1"],
                            "summary_sha256": runner.sha(work / "project/summary.json")}])
    second = second_batch(first, "batch-two", resume_from={"batch": "batch-one"}, max_rounds=2)
    given = []

    def run_job(model, stage, previous=None, round_=1, hints=(), seed_from=None, seed_source=None, **kw):
        given.append((round_, seed_from))
        done, _ = write_job(second, round_, "completed", None, ())
        return {"status": "accepted", "stage": stage, "work": str(done), "passed": 6, "total": 6}

    monkeypatch.setattr(second, "run_job", run_job)
    monkeypatch.setattr(second, "promote_job", lambda *a: None)
    assert second.run() == 0
    assert given[0][0] == 1 and given[0][1].name == "snapshot" and "batch-two-micro-project" in str(Path(runner.load(second.batch / "result.json")["project"]["micro"]["work"]))


# ---- metrics ---------------------------------------------------------------------------------------------------------------

def test_a_completed_project_job_is_measured_per_attempted_milestone(tmp_path, monkeypatch):
    # Found live: a job that completes has no single stalled milestone, so its metrics came out empty.
    worker, _, _ = make_project_worker(tmp_path, monkeypatch)
    asked = []
    attempts = {"M1": 2, "M2": 0, "M3": 1}
    monkeypatch.setattr(worker, "job_metrics", lambda outcome, stage, milestone=None: asked.append(milestone) or {"attempts": attempts[milestone]})
    outcome = {"work": str(tmp_path / "work/micro-01-qwen4-project")}
    done = worker.project_job_metrics(outcome, {"milestone": None}, ["M1", "M2", "M3"])
    assert sorted(done) == ["micro-01-qwen4-project:M1", "micro-01-qwen4-project:M3"]   # M2 was accepted without an attempt
    stalled = worker.project_job_metrics(outcome, {"milestone": "M2"}, ["M1", "M2", "M3"])
    assert sorted(stalled) == ["micro-01-qwen4-project"] and asked[-1] == "M2" and len(asked) == 4
