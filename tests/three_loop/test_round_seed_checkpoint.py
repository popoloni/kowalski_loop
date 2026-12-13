"""C3: optional round seeding from the best checkpoint of a failed round, with every integrity check."""
import json
from pathlib import Path

import pytest

from llmstack.m4.common import write_json
from llmstack.three_loop.reference.util import digest, tree_hash
from llmstack.tools import run_three_loop_validation as runner
from tests.three_loop.test_validation_runner import make_prepared, offline  # noqa: F401  (autouse fixture)


def failed_round(worker, *, stage="M3", job=None, initial=30, best=35, total=41, earlier_failure=False,
                 evidence_rows=None):
    """A finished failed job on disk: state.json step, best snapshot, best evidence and initial verification."""
    job = job or f"{worker.plan['name']}-qwen4-{stage.lower()}"
    work = worker.root / "work" / job
    episodes = work / stage / "episodes" / stage
    snapshot = episodes / "attempt_02" / "snapshot"
    (snapshot / "js").mkdir(parents=True)
    (snapshot / "index.html").write_text("<html></html>")
    (snapshot / "js" / "sim.js").write_text("var x = 1;\n")
    evidence = {"results": evidence_rows or [{"id": "AC-3.1", "milestone": stage, "pass": False}]}
    write_json(episodes / "attempt_02" / "verify.json", evidence)
    write_json(episodes / "initial_verify.json", {"results": (
        [{"id": f"AC-{n}", "milestone": stage, "pass": True} for n in range(initial)]
        + [{"id": f"AC-x{n}", "milestone": stage, "pass": False} for n in range(total - initial)])})
    failing = [{"id": "AC-3.1", "milestone": stage, "pass": False}]
    if earlier_failure:
        failing.append({"id": "AC-1.1", "milestone": "M1", "pass": False})
    step = {"best_snapshot": f"/work/{job}/{stage}/episodes/{stage}/attempt_02/snapshot",
            "best_workspace_sha": tree_hash(snapshot), "best_passed": best, "total": total,
            "best_evidence": f"/work/{job}/{stage}/episodes/{stage}/attempt_02/verify.json",
            "best_evidence_sha": digest(evidence), "best_failing": failing}
    write_json(work / stage / "state.json", {"steps": {stage: step}})
    return {"status": "failed", "stage": stage, "work": str(work)}, snapshot, episodes / "attempt_02" / "verify.json", job


@pytest.fixture
def worker(tmp_path, monkeypatch):
    return make_prepared(tmp_path, monkeypatch, round_seed="best_checkpoint")[0]


def test_a_valid_checkpoint_is_selected_with_its_hashes(worker):
    outcome, snapshot, evidence, _ = failed_round(worker)
    candidate, reason = worker.checkpoint_candidate(outcome)
    assert reason is None and candidate["passed"] == 35 and candidate["total"] == 41
    assert candidate["snapshot"] == snapshot
    assert candidate["snapshot_sha"] == tree_hash(snapshot) and candidate["evidence_sha"] == digest(json.loads(evidence.read_text()))


def test_a_checkpoint_with_an_earlier_milestone_failure_is_refused(worker):
    outcome, *_ = failed_round(worker, earlier_failure=True)
    assert worker.checkpoint_candidate(outcome) == (None, "earlier_milestone_failure")
    assert worker.best_failed_seed(outcome) is None


def test_a_tampered_snapshot_is_refused(worker):
    outcome, snapshot, *_ = failed_round(worker)
    (snapshot / "js" / "sim.js").write_text("var x = 2;\n")
    assert worker.checkpoint_candidate(outcome) == (None, "snapshot_hash_mismatch")


def test_a_tampered_evidence_file_is_refused(worker):
    outcome, snapshot, evidence, _ = failed_round(worker)
    evidence.write_text(json.dumps({"results": [{"id": "AC-3.1", "milestone": "M3", "pass": True}]}))
    assert worker.checkpoint_candidate(outcome) == (None, "evidence_hash_mismatch")


def test_a_missing_evidence_file_is_refused(worker):
    outcome, snapshot, evidence, _ = failed_round(worker)
    evidence.unlink()
    assert worker.checkpoint_candidate(outcome) == (None, "evidence_hash_mismatch")


def test_no_progress_over_the_predecessor_is_refused(worker):
    outcome, *_ = failed_round(worker, initial=35, best=35)
    assert worker.checkpoint_candidate(outcome) == (None, "no_progress_over_predecessor")


def test_visual_rejections_and_wordfreq_are_never_checkpoints(worker):
    outcome, *_ = failed_round(worker)
    assert worker.checkpoint_candidate({**outcome, "reason": "conclusive_visual_rejection"})[1] == "visual_rejection_has_no_failing_tests"
    wordfreq, *_ = failed_round(worker, stage="Wordfreq")
    assert worker.checkpoint_candidate(wordfreq)[1] == "wordfreq_is_not_reseeded"


@pytest.mark.parametrize("name", ["fresh", "best", "predecessor", "best_checkpoint"])
def test_both_the_new_and_the_original_round_seed_names_are_valid(tmp_path, monkeypatch, name):
    worker = make_prepared(tmp_path, monkeypatch, round_seed=name)[0]
    assert worker.round_seed_mode() == ("best_checkpoint" if name in ("best", "best_checkpoint") else "predecessor")


def test_an_unknown_round_seed_name_is_refused(tmp_path, monkeypatch):
    with pytest.raises(runner.LocalError, match="round_seed"):
        make_prepared(tmp_path, monkeypatch, round_seed="newest")


def test_setup_seeds_the_fixture_from_the_checkpoint_and_records_everything(worker):
    outcome, snapshot, evidence, job = failed_round(worker)
    candidate, _ = worker.checkpoint_candidate(outcome)
    seed_source = {"kind": "best_checkpoint", "round": 1, "snapshot_sha": candidate["snapshot_sha"],
                   "evidence_sha": candidate["evidence_sha"], "fallback_reason": None}
    model = next(m for m in worker.plan["models"] if m["label"] == "qwen4")
    name, work, controller, fixture, host, frozen = worker.setup(model, "M1", None, 2, (), snapshot, seed_source)
    assert tree_hash(fixture / "seed") == tree_hash(snapshot)
    assert runner.load(work / "frozen-inputs.json")["seed_source"] == seed_source
    prep = runner.load(fixture / "preparation.json")
    assert prep["seed_sha256"] == worker.helper.engine_tree_hash(fixture / "seed")
    assert prep["seed_checkpoint"] == {"round": 1, "snapshot_sha": candidate["snapshot_sha"], "evidence_sha": candidate["evidence_sha"]}
    assert prep["config_sha256"] == runner.sha(fixture / "threeloop.json")


def test_predecessor_mode_records_a_seed_source_only_when_the_option_is_set(tmp_path, monkeypatch):
    plain = make_prepared(tmp_path / "a", monkeypatch)[0]
    model = next(m for m in plain.plan["models"] if m["label"] == "qwen4")
    work = plain.setup(model, "M1")[1]
    assert "seed_source" not in runner.load(work / "frozen-inputs.json")
    configured = make_prepared(tmp_path / "b", monkeypatch, round_seed="predecessor")[0]
    model = next(m for m in configured.plan["models"] if m["label"] == "qwen4")
    work = configured.setup(model, "M1", None, 1, (), None, {"kind": "predecessor", "round": None, "snapshot_sha": None,
                                                             "evidence_sha": None, "fallback_reason": None})[1]
    assert runner.load(work / "frozen-inputs.json")["seed_source"]["kind"] == "predecessor"


def test_round_two_uses_the_checkpoint_and_falls_back_with_a_recorded_reason(worker, monkeypatch):
    good, *_ = failed_round(worker, stage="M3")
    bad, bad_snapshot, *_ = failed_round(worker, stage="M3", job=f"{worker.plan['name']}-qwen4-m3-r2", best=36)
    (bad_snapshot / "js" / "sim.js").write_text("tampered\n")
    seen, outcomes = [], [good, bad, {"status": "accepted", "stage": "M3", "work": good["work"]}]
    worker.plan["max_rounds"] = 3
    monkeypatch.setattr(worker, "run_job", lambda model, stage, previous=None, round_=1, hints=(), seed_from=None, seed_source=None:
                        (seen.append((round_, seed_from, seed_source)), outcomes.pop(0))[1])
    monkeypatch.setattr(worker, "promote_job", lambda *a: None)
    worker.run_with_recovery(worker.plan["models"][1], "M3", None)
    assert seen[0][2] == {"kind": "predecessor", "round": None, "snapshot_sha": None, "evidence_sha": None, "fallback_reason": None}
    assert seen[1][2]["kind"] == "best_checkpoint" and seen[1][2]["round"] == 1 and seen[1][1] is not None
    assert seen[2][2]["kind"] == "best_checkpoint"  # round 2's checkpoint is tampered, round 1's still valid and still the best
    assert seen[2][2]["round"] == 1


def test_a_round_that_started_from_a_checkpoint_and_could_not_improve_it_still_seeds_a_resumed_batch(worker):
    # batch 26's M4 rounds all began from a 51/52 checkpoint and ended at 51/52: no progress over their own start
    outcome, snapshot, *_ = failed_round(worker, stage="M3", initial=35, best=35)
    assert worker.checkpoint_candidate(outcome) == (None, "no_progress_over_predecessor")
    candidate = worker.best_failed_seed(outcome, require_progress=False)
    assert candidate["snapshot"] == snapshot and candidate["passed"] == 35


def test_resuming_still_refuses_a_tampered_or_earlier_failing_checkpoint_without_the_progress_rule(worker):
    outcome, snapshot, *_ = failed_round(worker, initial=35, best=35, earlier_failure=True)
    assert worker.checkpoint_candidate(outcome, require_progress=False) == (None, "earlier_milestone_failure")
    outcome, snapshot, *_ = failed_round(worker, job="other-qwen4-m3", initial=35, best=35)
    (snapshot / "js" / "sim.js").write_text("var x = 2;\n")
    assert worker.checkpoint_candidate(outcome, require_progress=False) == (None, "snapshot_hash_mismatch")


class Resumed:
    """An earlier batch that was stopped (blocked) after finishing some rounds of its failed stage."""

    def __init__(self, folder, result):
        self.batch = folder
        write_json(folder / "result.json", result)

    def accepted(self, work, stage, *, visual=False, debt=None):
        return {"status": "accepted", "stage": stage, "work": str(work)}


def resume_with(worker, monkeypatch, tmp_path, result):
    folder = tmp_path / "earlier"
    folder.mkdir(parents=True)
    worker.plan["resume_from"] = {"batch": "earlier-batch"}
    monkeypatch.setattr(worker, "resumed_worker", lambda: Resumed(folder, result))
    return worker.resume_state(worker.plan["models"][1])


def test_a_batch_that_stopped_before_recording_its_failed_stage_still_seeds_the_resume_from_its_recorded_rounds(worker, monkeypatch, tmp_path):
    one, _, _, _ = failed_round(worker, job="earlier-qwen4-m3", initial=30, best=33)
    two, snapshot, _, _ = failed_round(worker, job="earlier-qwen4-m3-r2", initial=33, best=33)
    rows = [{"status": "accepted", "stage": "M1", "work": "/w/M1"}, {"status": "accepted", "stage": "M2", "work": "/w/M2"}]
    recovery = [{"model": "qwen4", "stage": "M3", "round": 2, "status": "failed", "work": two["work"]},
                {"model": "qwen4", "stage": "M3", "round": 1, "status": "failed", "work": one["work"]},
                {"model": "qwen36", "stage": "M3", "round": 1, "status": "failed", "work": "/ignored"}]
    done, best = resume_with(worker, monkeypatch, tmp_path, {"spark": {"qwen4": rows}, "recovery": recovery})
    assert [o["stage"] for o in done] == ["M1", "M2"]
    assert best["passed"] == 33 and best["round"] == "earlier-batch round 2" and best["snapshot"] == snapshot


def test_a_batch_without_any_recorded_round_resumes_without_a_checkpoint(worker, monkeypatch, tmp_path):
    rows = [{"status": "accepted", "stage": "M1", "work": "/w/M1"}]
    done, best = resume_with(worker, monkeypatch, tmp_path, {"spark": {"qwen4": rows}})
    assert [o["stage"] for o in done] == ["M1"] and best is None


def test_inherited_debt_is_not_an_earlier_milestone_regression_but_any_other_earlier_failure_still_is(worker):
    # M5 rounds of batch 29: AC-4.7 (an M4 criterion) was inherited debt and kept failing in every checkpoint
    outcome, snapshot, *_ = failed_round(worker, earlier_failure=True)
    work = Path(outcome["work"])
    assert worker.checkpoint_candidate(outcome) == (None, "earlier_milestone_failure")
    write_json(work / "frozen-inputs.json", {"debt_inherited": {"ids": ["AC-1.1"], "from": "x"}})
    candidate, reason = worker.checkpoint_candidate(outcome)
    assert reason is None and candidate["snapshot"] == snapshot
    write_json(work / "frozen-inputs.json", {"debt_inherited": {"ids": ["AC-9.9"], "from": "x"}})
    assert worker.checkpoint_candidate(outcome) == (None, "earlier_milestone_failure")
    (work / "frozen-inputs.json").write_text("not json")
    assert worker.checkpoint_candidate(outcome) == (None, "earlier_milestone_failure")


def test_a_round_that_was_running_when_the_batch_stopped_still_offers_its_best_checkpoint(worker, monkeypatch, tmp_path):
    finished, _, _, _ = failed_round(worker, job="earlier-qwen4-m3", initial=30, best=33)
    running, snapshot, _, _ = failed_round(worker, job="earlier-qwen4-m3-r2", initial=33, best=36)
    rows = [{"status": "accepted", "stage": "M1", "work": "/w/M1"}, {"status": "accepted", "stage": "M2", "work": "/w/M2"}]
    recovery = [{"model": "qwen4", "stage": "M3", "round": 1, "status": "failed", "work": finished["work"]}]
    last = {"model": "qwen4", "stage": "M3", "round": 2, "work": running["work"]}
    done, best = resume_with(worker, monkeypatch, tmp_path, {"spark": {"qwen4": rows}, "recovery": recovery, "last_stage": last})
    assert best["passed"] == 36 and best["snapshot"] == snapshot and best["round"] == "earlier-batch round 2"


def test_the_interrupted_round_is_not_counted_twice_and_other_stages_or_models_are_ignored(worker, monkeypatch, tmp_path):
    one, snapshot, _, _ = failed_round(worker, job="earlier-qwen4-m3", initial=30, best=33)
    rows = [{"status": "accepted", "stage": "M1", "work": "/w/M1"}, {"status": "accepted", "stage": "M2", "work": "/w/M2"}]
    recovery = [{"model": "qwen4", "stage": "M3", "round": 1, "status": "failed", "work": one["work"]}]
    same = {"model": "qwen4", "stage": "M3", "round": 1, "work": one["work"]}
    assert resume_with(worker, monkeypatch, tmp_path / "a", {"spark": {"qwen4": rows}, "recovery": recovery, "last_stage": same})[1]["passed"] == 33
    other = {"model": "qwen36", "stage": "M3", "round": 2, "work": "/nowhere"}
    assert resume_with(worker, monkeypatch, tmp_path / "b", {"spark": {"qwen4": rows}, "recovery": [], "last_stage": other})[1] is None
    later = {"model": "qwen4", "stage": "M5", "round": 1, "work": "/nowhere"}
    assert resume_with(worker, monkeypatch, tmp_path / "c", {"spark": {"qwen4": rows}, "recovery": [], "last_stage": later})[1] is None
