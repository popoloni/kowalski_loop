from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from llmstack.m4.common import LocalError
from llmstack.three_loop import engine
from llmstack.three_loop.engine import run_project
from llmstack.three_loop.ledger import Ledger
from llmstack.three_loop.reference import verify


LIMITS = {"max_run_seconds": 7200, "max_native_calls": 200,
          "max_total_tokens": 2_000_000, "max_attempts": 4}


@pytest.fixture
def project(tmp_path):
    base = tmp_path / "project"
    base.mkdir()
    (base / "seed").mkdir()
    (base / "seed" / "score.txt").write_text("0")
    (base / "tests").mkdir()
    (base / "tests" / "frozen.txt").write_text("trusted tests")
    (base / "SPEC.md").write_text("## M1 — First\n- **AC-1** First works.\n\n## M2 — Second\n- **AC-2** Second works.\n")
    config = base / "threeloop.json"
    config.write_text(json.dumps({"project": "fixture", "spec": "SPEC.md", "seed": "seed",
                                  "verify": {"tests": "tests"}, "memory": {"enabled": False}}))
    return config


def make_result(**overrides):
    return {"ok": True, "stop": "success", "summary": "changed score",
            "usage": {"input_tokens": 10, "output_tokens": 2, "native_calls": 1},
            "duration_s": 0.01, **overrides}


class Executor:
    def __init__(self, scores=(1, 2)):
        self.scores = iter(scores)
        self.calls = []

    def run(self, role, prompt, workspace, out, timeout_s=None):
        self.calls.append({"role": role, "prompt": prompt, "workspace": workspace,
                           "out": out, "timeout_s": timeout_s,
                           "score_before": (workspace / "score.txt").read_text()})
        (workspace / "score.txt").write_text(str(next(self.scores)))
        return make_result()


class Verifier:
    def __init__(self):
        self.calls = []

    def __call__(self, cfg, workspace, scope, out):
        self.calls.append((workspace, scope, out))
        score = int((workspace / "score.txt").read_text())
        rows = [{"id": f"test_m{n}_works", "milestone": f"M{n}", "pass": score >= n,
                 "message": f"score must reach {n}", "details": "", "cls": "score"}
                for n in (1, 2) if scope is None or f"M{n}" in scope]
        return {"results": rows, "summary": {"passed": sum(r["pass"] for r in rows), "total": len(rows)}}


def run(project, tmp_path, executor=None, verifier=None, **kwargs):
    return run_project(project, tmp_path / "run", executor or Executor(),
                       limits=kwargs.pop("limits", LIMITS), verifier=verifier or Verifier(), **kwargs)


def enable_memory(project):
    raw = json.loads(project.read_text())
    raw["memory"]["enabled"] = True
    project.write_text(json.dumps(raw))


def mock_memory(monkeypatch, learner):
    from llmstack import three_loop
    monkeypatch.setattr(three_loop, "memory", SimpleNamespace(learn=learner), raising=False)


def test_cumulative_acceptance_and_exact_usage(project, tmp_path):
    executor, verifier = Executor(), Verifier()
    events = []
    result = run(project, tmp_path, executor, verifier, observer=lambda name, data: events.append(name))
    assert result["status"] == "completed"
    assert list(result["milestones"]) == ["M1", "M2"]
    assert result["budget"]["native_calls"] == 2
    assert result["budget"]["input_tokens"] == 20
    assert result["budget"]["output_tokens"] == 4
    assert verifier.calls[0][1] is None
    assert verifier.calls[-1][1] == ["M1", "M2"]
    assert all(0 < c["timeout_s"] <= 900 for c in executor.calls)
    assert events.count("role_started") == 2
    assert (tmp_path / "run" / "product" / "score.txt").read_text() == "2"


def test_verified_seed_advances_without_rebuilding_earlier_milestone(project, tmp_path):
    (project.parent / "seed" / "score.txt").write_text("1")
    executor = Executor((2,))
    result = run(project, tmp_path, executor)
    assert result["status"] == "completed"
    assert len(executor.calls) == 1
    assert "Current milestone: M2" in executor.calls[0]["prompt"]
    assert result["milestones"]["M1"]["attempts"] == 0
    assert result["milestones"]["M1"]["reason"] == "initial_workspace_verified"
    assert result["final_verification"]["summary"]["passed"] == 2


def test_fully_verified_seed_needs_no_executor_or_fabricated_learning(project, tmp_path, monkeypatch):
    (project.parent / "seed" / "score.txt").write_text("2")
    enable_memory(project)

    def no_learning(*args, **kwargs):
        raise AssertionError("There are no new coding attempts to learn from")

    mock_memory(monkeypatch, no_learning)
    executor = Executor(())
    result = run(project, tmp_path, executor)
    assert result["status"] == "completed"
    assert not executor.calls
    assert not result["memory"]["log"]
    assert result["budget"]["native_calls"] == 0
    assert result["final_verification"]["summary"]["passed"] == 2


def test_later_stage_regressions_still_restore_the_verified_seed(project, tmp_path):
    (project.parent / "seed" / "score.txt").write_text("1")
    executor = Executor((0, 2))
    result = run(project, tmp_path, executor)
    assert result["status"] == "completed"
    assert [call["score_before"] for call in executor.calls] == ["1", "1"]
    first = result["milestones"]["M2"]["history"][0]
    assert first["regressions"] == ["test_m1_works"]
    assert result["final_verification"]["summary"]["passed"] == 2


class FiveCriterionVerifier:
    """A milestone needs five independently reported criteria, not agent claims."""

    def __call__(self, cfg, workspace, scope, out):
        score = int((workspace / "score.txt").read_text())
        rows = [{"id": f"test_m1_criterion_{number}", "milestone": "M1",
                 "pass": score >= number, "cls": "tokenize", "details": "",
                 "message": "tokenize must preserve the straight apostrophe in can't"
                 if number == 5 else f"criterion_{number} must pass"}
                for number in range(1, 6)]
        return {"results": rows, "summary": {"passed": sum(row["pass"] for row in rows), "total": 5}}


def test_bounded_handoff_accepts_only_when_all_tests_pass(project, tmp_path):
    (project.parent / "SPEC.md").write_text("## M1 — Tokenizer\n- **AC-1** All five criteria pass.\n")

    class BoundedExecutor(Executor):
        def run(self, *args, **kwargs):
            result = super().run(*args, **kwargs)
            return {**result, "stop": "bounded_handoff", "client_stop": "error_max_turns",
                    "client_is_error": True, "turns": 20,
                    "usage": {"input_tokens": 200, "output_tokens": 20, "native_calls": 20}}

    executor = BoundedExecutor((5,))
    result = run(project, tmp_path, executor, FiveCriterionVerifier())
    assert result["status"] == "completed"
    assert len(executor.calls) == 1
    assert result["milestones"]["M1"]["status"] == "accepted"
    assert result["milestones"]["M1"]["history"][0]["passed"] == 5
    assert result["final_verification"]["summary"] == {"passed": 5, "total": 5}
    assert result["budget"]["native_calls"] == 20
    evidence = json.loads((tmp_path / "run/episodes/M1/attempt_01/executor.json").read_text())
    assert evidence["stop"] == "bounded_handoff"
    assert evidence["client_stop"] == "error_max_turns"
    assert evidence["client_is_error"] is True


def test_bounded_handoff_four_of_five_retries_via_l2_and_preserves_usage(project, tmp_path):
    (project.parent / "SPEC.md").write_text("## M1 — Tokenizer\n- **AC-1** All five criteria pass.\n")

    class BoundedThenFinished(Executor):
        def run(self, *args, **kwargs):
            result = super().run(*args, **kwargs)
            if len(self.calls) == 1:
                return {**result, "stop": "bounded_handoff", "client_stop": "error_max_turns",
                        "client_is_error": True, "turns": 20,
                        "usage": {"input_tokens": 200, "output_tokens": 20, "native_calls": 20}}
            return result

    executor = BoundedThenFinished((4, 5))
    result = run(project, tmp_path, executor, FiveCriterionVerifier())
    assert result["status"] == "completed"
    assert [call["score_before"] for call in executor.calls] == ["0", "4"]
    assert "test_m1_criterion_5" in executor.calls[1]["prompt"]
    assert "straight apostrophe" in executor.calls[1]["prompt"]
    step = result["milestones"]["M1"]
    assert step["status"] == "accepted" and step["attempts"] == 2
    assert [(row["passed"], row["total"]) for row in step["history"]] == [(4, 5), (5, 5)]
    assert [call["role"] for call in executor.calls] == ["build", "build"]
    assert result["budget"]["role_calls"] == 2
    assert result["budget"]["native_calls"] == 21
    assert result["budget"]["input_tokens"] == 210
    assert result["budget"]["output_tokens"] == 22
    ledger = json.loads((tmp_path / "run/ledger.json").read_text())
    assert [entry["stop"] for entry in ledger["entries"]] == ["bounded_handoff", "success"]


def test_session_precreated_empty_workspace_is_safe(project, tmp_path):
    (tmp_path / "run" / "workspace").mkdir(parents=True)
    assert run(project, tmp_path)["status"] == "completed"


def test_unowned_nonempty_workspace_is_never_overwritten(project, tmp_path):
    workspace = tmp_path / "run" / "workspace"
    workspace.mkdir(parents=True)
    (workspace / "existing.txt").write_text("keep this")
    with pytest.raises(LocalError, match="Nonempty workspace"):
        run(project, tmp_path)
    assert (workspace / "existing.txt").read_text() == "keep this"


def test_completed_resume_reverifies_product_without_model(project, tmp_path):
    run(project, tmp_path)
    executor, verifier = Executor(()), Verifier()
    result = run(project, tmp_path, executor, verifier)
    assert result["status"] == "completed"
    assert not executor.calls
    assert len(verifier.calls) == 1
    assert verifier.calls[0][0].name == "product"
    (tmp_path / "run" / "product" / "score.txt").write_text("0")
    result = run(project, tmp_path, executor, verifier)
    assert result["status"] == "verification_failed"
    assert not executor.calls


def test_frozen_config_and_tests_refuse_resume(project, tmp_path):
    run(project, tmp_path)
    (project.parent / "tests" / "frozen.txt").write_text("changed")
    with pytest.raises(LocalError, match="Frozen"):
        run(project, tmp_path, Executor(()))


def test_changed_budget_cannot_renew_run(project, tmp_path):
    run(project, tmp_path)
    with pytest.raises(LocalError, match="Frozen"):
        run(project, tmp_path, limits={**LIMITS, "max_native_calls": 201})


def test_lock_excludes_second_controller(project, tmp_path):
    with engine._run_lock(tmp_path / "run"):
        with pytest.raises(LocalError, match="Another controller"):
            run(project, tmp_path)
    assert (tmp_path / "run" / "run.lock").exists()


@pytest.mark.parametrize("change", ["missing", "duplicate", "remapped", "all_skipped", "unmapped"])
def test_test_matrix_must_match_baseline(project, tmp_path, change):
    original = Verifier()

    def verifier(cfg, workspace, scope, out):
        result = original(cfg, workspace, scope, out)
        if out.name == "final_verify.json":
            rows = result["results"]
            if change == "missing":
                rows.pop()
            elif change == "duplicate":
                rows.append(dict(rows[0]))
            elif change == "remapped":
                rows[0]["milestone"] = "M2"
            elif change == "all_skipped":
                for row in rows:
                    row.update(status="skipped", **{"pass": True})
            else:
                rows[0]["milestone"] = None
            result["summary"] = {"passed": sum(r["pass"] for r in rows), "total": len(rows)}
        return result

    result = run(project, tmp_path, verifier=verifier)
    assert result["status"] == "verification_failed"
    assert result["reason"] == "final_verifier_error"


@pytest.mark.parametrize("error", [verify.VerifierError, RuntimeError])
def test_final_verifier_exception_never_completed(project, tmp_path, error):
    original = Verifier()

    def verifier(cfg, workspace, scope, out):
        if out.name == "final_verify.json":
            raise error("runner failed")
        return original(cfg, workspace, scope, out)

    result = run(project, tmp_path, verifier=verifier)
    assert result["status"] == "verification_failed"
    assert result["final_verification"]["error"] == "runner failed"


def test_best_state_restored_and_one_repair_strategy(project, tmp_path):
    executor = Executor((1, 0, 0, 2))
    result = run(project, tmp_path, executor)
    assert result["status"] == "completed"
    assert [c["role"] for c in executor.calls] == ["build", "build", "build", "repair"]
    assert [c["score_before"] for c in executor.calls] == ["0", "1", "1", "1"]
    assert result["milestones"]["M2"]["switches"] == 1
    assert result["milestones"]["M2"]["history"][0]["regressions"] == ["test_m1_works"]


def test_stagnation_does_not_invoke_nested_retries(project, tmp_path):
    executor = Executor((0, 0, 0, 0))
    result = run(project, tmp_path, executor)
    assert result["status"] == "escalated"
    assert len(executor.calls) == 3
    assert [c["role"] for c in executor.calls] == ["build", "build", "repair"]


@pytest.fixture
def checkpoint_project(project):
    (project.parent / "SPEC.md").write_text("## M1 — Repair\n- **AC-1** All five criteria pass.\n")
    (project.parent / "seed/score.txt").write_text("4")
    return project


class CheckpointVerifier(FiveCriterionVerifier):
    """Different edits can leave the same criterion failing for a new reason."""

    def __call__(self, cfg, workspace, scope, out):
        value = (workspace / "score.txt").read_text()
        if value == "swap":
            rows = [{"id": f"test_m1_criterion_{number}", "milestone": "M1",
                     "pass": number != 1, "message": "first criterion regressed", "cls": "repair"}
                    for number in range(1, 6)]
            return {"results": rows, "summary": {"passed": 4, "total": 5}}
        report = super().__call__(cfg, workspace, scope, out)
        for row in report["results"]:
            if not row["pass"]:
                row["message"] = f"Remaining failure after candidate {value!r}"
        return report


def test_equal_verified_edit_is_next_repair_checkpoint(checkpoint_project, tmp_path):
    executor = Executor(("04", 5))
    result = run(checkpoint_project, tmp_path, executor, CheckpointVerifier())
    assert result["status"] == "completed"
    assert [call["score_before"] for call in executor.calls] == ["4", "04"]
    assert "Remaining failure after candidate '04'" in executor.calls[1]["prompt"]
    step = result["milestones"]["M1"]
    first, second = step["history"]
    assert first["retained_equal"] is True and first["checkpoint_updated"] is True
    assert first["improved"] is False and first["passed"] == 4
    assert second["retained_equal"] is False and second["improved"] is True
    snapshot = tmp_path / "run/episodes/M1/attempt_01/snapshot"
    assert (snapshot / "score.txt").read_text() == "04"
    assert first["candidate_sha"] == engine.tree_hash(snapshot)
    assert result["budget"]["role_calls"] == result["budget"]["native_calls"] == 2
    assert result["budget"]["input_tokens"] == 20
    assert result["budget"]["output_tokens"] == 4


def test_equal_verified_edits_still_stagnate_with_durable_latest_checkpoint(checkpoint_project, tmp_path):
    executor = Executor(("04", "004", "0004", "00004"))
    result = run(checkpoint_project, tmp_path, executor, CheckpointVerifier())
    assert result["status"] == "escalated" and result["reason"] == "M1:stagnation"
    step = result["milestones"]["M1"]
    assert step["attempts"] == 3 and step["plateau"] == 3 and step["switches"] == 1
    assert [call["role"] for call in executor.calls] == ["build", "build", "repair"]
    assert [call["score_before"] for call in executor.calls] == ["4", "04", "004"]
    assert all(row["retained_equal"] and not row["improved"] for row in step["history"])
    assert step["best_passed"] == 4
    assert (Path(step["best_snapshot"]) / "score.txt").read_text() == "0004"
    assert step["best_failing"][0]["message"] == "Remaining failure after candidate '0004'"
    report = json.loads(Path(step["best_evidence"]).read_text())
    assert step["best_evidence_sha"] == engine.digest(report)
    state = json.loads((tmp_path / "run/state.json").read_text())
    assert state["workspace_sha"] == step["best_workspace_sha"] == engine.tree_hash(Path(step["best_snapshot"]))
    assert (tmp_path / "run/product/score.txt").read_text() == "0004"
    assert result["final_verification"]["summary"] == {"passed": 4, "total": 5}
    assert result["budget"]["native_calls"] == 3
    resumed_executor = Executor(())
    resumed = run(checkpoint_project, tmp_path, resumed_executor, CheckpointVerifier())
    assert resumed["status"] == "escalated" and not resumed_executor.calls
    assert resumed["milestones"]["M1"]["best_workspace_sha"] == step["best_workspace_sha"]



def set_plateau_limit(project, value):
    raw = json.loads(project.read_text())
    raw["progress"] = {"plateau_limit": value}
    project.write_text(json.dumps(raw))


def test_raised_plateau_limit_allows_changed_evidence_until_later_full_pass(checkpoint_project, tmp_path):
    set_plateau_limit(checkpoint_project, 4)
    executor = Executor(("04", "004", "0004", 5))
    result = run(checkpoint_project, tmp_path, executor, CheckpointVerifier())
    assert result["status"] == "completed"
    step = result["milestones"]["M1"]
    assert step["attempts"] == 4 and step["switches"] == 0
    assert [row["passed"] for row in step["history"]] == [4, 4, 4, 5]
    assert all(row["retained_equal"] and not row["improved"] for row in step["history"][:3])
    assert len({row["fingerprint"] for row in step["history"][:3]}) == 3
    assert [call["score_before"] for call in executor.calls] == ["4", "04", "004", "0004"]
    assert result["final_verification"]["summary"] == {"passed": 5, "total": 5}
    assert result["budget"]["native_calls"] == result["budget"]["role_calls"] == 4
    assert result["budget"]["input_tokens"] == 40 and result["budget"]["output_tokens"] == 8
    assert json.loads((tmp_path / "run/ledger.json").read_text())["limits"] == LIMITS


def test_raised_plateau_limit_keeps_repeated_failure_stop(checkpoint_project, tmp_path):
    set_plateau_limit(checkpoint_project, 6)
    executor = Executor(("04", "004", "0004", 5))
    result = run(checkpoint_project, tmp_path, executor, FiveCriterionVerifier())
    step = result["milestones"]["M1"]
    assert result["status"] == "escalated" and result["reason"] == "M1:stagnation"
    assert step["attempts"] == step["plateau"] == step["repeat_count"] == 3
    assert step["switches"] == 1
    assert [call["role"] for call in executor.calls] == ["build", "build", "repair"]
    assert all(row["retained_equal"] for row in step["history"])
    assert result["budget"]["native_calls"] == 3
    assert (tmp_path / "run/product/score.txt").read_text() == "0004"


def test_raised_plateau_limit_does_not_extend_original_attempt_budget(checkpoint_project, tmp_path):
    set_plateau_limit(checkpoint_project, 6)
    executor = Executor(("04", "004", "0004", "00004", 5))
    result = run(checkpoint_project, tmp_path, executor, CheckpointVerifier())
    step = result["milestones"]["M1"]
    assert result["status"] == "escalated" and result["reason"] == "M1:attempt_budget_exhausted"
    assert step["attempts"] == step["plateau"] == 4 and step["repeat_count"] == 1
    assert result["budget"]["native_calls"] == result["budget"]["role_calls"] == 4
    assert result["final_verification"]["summary"] == {"passed": 4, "total": 5}
    resumed = Executor(())
    again = run(checkpoint_project, tmp_path, resumed, CheckpointVerifier())
    assert not resumed.calls and again["budget"] == result["budget"]
    assert again["milestones"]["M1"]["attempts"] == 4


def test_plateau_policy_cannot_change_when_resuming_existing_run(checkpoint_project, tmp_path):
    executor = Executor(("04", "004", "0004"))
    run(checkpoint_project, tmp_path, executor, CheckpointVerifier())
    state_path, ledger_path = tmp_path / "run/state.json", tmp_path / "run/ledger.json"
    before = state_path.read_bytes(), ledger_path.read_bytes()
    set_plateau_limit(checkpoint_project, 6)
    resumed = Executor(())
    with pytest.raises(LocalError, match="Frozen spec/tests/config/seed/budget changed"):
        run(checkpoint_project, tmp_path, resumed, CheckpointVerifier())
    assert not resumed.calls
    assert (state_path.read_bytes(), ledger_path.read_bytes()) == before


@pytest.mark.parametrize("value", [0, -1, True, False, 2.0, "2", None, [], {}])
def test_invalid_plateau_limit_fails_before_run_creation(project, tmp_path, value):
    set_plateau_limit(project, value)
    executor = Executor(())
    with pytest.raises(ValueError, match=r"progress\.plateau_limit must be a positive integer"):
        run(project, tmp_path, executor)
    assert not executor.calls and not (tmp_path / "run").exists()


@pytest.mark.parametrize("value", [None, [], "invalid", 2])
def test_invalid_progress_object_fails_before_run_creation(project, tmp_path, value):
    raw = json.loads(project.read_text())
    raw["progress"] = value
    project.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match=r"progress\.plateau_limit must be a positive integer"):
        run(project, tmp_path, Executor(()))
    assert not (tmp_path / "run").exists()


def test_equal_verdict_retention_does_not_increase_attempt_cap(checkpoint_project, tmp_path):
    executor = Executor(("04", "004", "0004"))
    result = run(checkpoint_project, tmp_path, executor, CheckpointVerifier(),
                 limits={**LIMITS, "max_attempts": 2})
    assert result["status"] == "escalated" and result["reason"] == "M1:stagnation"
    assert len(executor.calls) == result["budget"]["native_calls"] == 2
    assert result["milestones"]["M1"]["plateau"] == 2
    assert (tmp_path / "run/product/score.txt").read_text() == "004"


def test_same_pass_count_with_different_criteria_is_not_retained(checkpoint_project, tmp_path):
    executor = Executor(("swap", 5))
    result = run(checkpoint_project, tmp_path, executor, CheckpointVerifier())
    assert result["status"] == "completed"
    assert [call["score_before"] for call in executor.calls] == ["4", "4"]
    first = result["milestones"]["M1"]["history"][0]
    assert first["passed"] == 4 and first["failing"] == ["test_m1_criterion_1"]
    assert first["retained_equal"] is False and first["checkpoint_updated"] is False
    assert not (tmp_path / "run/episodes/M1/attempt_01/snapshot").exists()


def test_rejected_wall_fix_keeps_wall_scope_and_reports_lost_speed(project, tmp_path):
    (project.parent / "SPEC.md").write_text(
        "## M1 — Foundation\n- **AC-1.1** Preserve the initial state.\n\n"
        "## M3 — Drones\n- **AC-3.10** Preserve seven-tile speed.\n"
        "- **AC-3.17** Never occupy a wall.\n")
    (project.parent / "seed/score.txt").write_text("best")
    raw = json.loads(project.read_text())
    raw["agent"] = {"work_items": [
        {"id": "wall", "title": "Wall walkability", "milestone": "M3", "criteria": ["AC-3.17"],
         "instructions": ["Correct wall crossings without losing movement distance."]},
        {"id": "speed", "title": "Speed", "milestone": "M3", "criteria": ["AC-3.10"],
         "instructions": ["Correct speed."]},
    ]}
    project.write_text(json.dumps(raw))

    def movement_verifier(cfg, workspace, scope, out):
        value = (workspace / "score.txt").read_text()
        rows = [
            {"id": "AC-1.1", "milestone": "M1", "pass": True, "message": ""},
            {"id": "AC-3.10", "milestone": "M3", "pass": value != "wall-rollback",
             "message": "wall rollback lost speed: 5.48 tiles; expected 7 ± 0.3"},
            {"id": "AC-3.17", "milestone": "M3", "pass": value != "best",
             "message": "hunter occupied wall at tile 13,6"},
        ]
        rows = [row for row in rows if scope is None or row["milestone"] in scope]
        return {"results": rows, "summary": {"passed": sum(row["pass"] for row in rows), "total": len(rows)}}

    executor = Executor(("wall-rollback", "fixed"))
    result = run(project, tmp_path, executor, movement_verifier)
    assert result["status"] == "completed"
    assert [call["score_before"] for call in executor.calls] == ["best", "best"]
    assert "Last rejected candidate" not in executor.calls[0]["prompt"]
    prompt = executor.calls[1]["prompt"]
    assert "Bounded work item: wall" in prompt and "Bounded work item: speed" not in prompt
    assert "hunter occupied wall at tile 13,6" in prompt
    assert "Last rejected candidate (historical evidence, not the current workspace)" in prompt
    assert "workspace was restored to the checkpoint" in prompt
    assert "wall rollback lost speed: 5.48 tiles" in prompt
    assert "criteria lost versus checkpoint: AC-3.10" in prompt
    assert "gained in rejected candidate only: AC-3.17" in prompt
    first = result["milestones"]["M3"]["history"][0]
    assert first["passed"] == 2 and not first["checkpoint_updated"] and not first["retained_equal"]
    evidence = first["rejected_candidate"]
    assert evidence["lost_ids"] == ["AC-3.10"] and evidence["gained_ids"] == ["AC-3.17"]
    assert evidence["candidate_sha"] == first["candidate_sha"]
    assert evidence["checkpoint_sha"] == engine.tree_hash(tmp_path / "run/episodes/M3/start")
    assert evidence["evidence_path"] == "episodes/M3/attempt_01/verify.json"
    source = json.loads((tmp_path / "run" / evidence["evidence_path"]).read_text())
    assert evidence["evidence_sha"] == first["evidence_sha"] == engine.digest(source)
    assert len(evidence["prompt_feedback"]) <= 2000
    assert result["budget"]["native_calls"] == 2


def test_rejected_feedback_survives_resume_without_changing_checkpoint(checkpoint_project, tmp_path):
    def interrupted(name, data):
        if name == "attempt_verified":
            raise KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        run(checkpoint_project, tmp_path, Executor(("swap",)), CheckpointVerifier(), observer=interrupted)
    executor = Executor((5,))
    result = run(checkpoint_project, tmp_path, executor, CheckpointVerifier())
    assert result["status"] == "completed" and executor.calls[0]["score_before"] == "4"
    assert "first criterion regressed" in executor.calls[0]["prompt"]
    assert "Last rejected candidate" in executor.calls[0]["prompt"]
    assert result["budget"]["native_calls"] == 2


def test_rejected_feedback_is_not_revived_after_a_new_checkpoint(checkpoint_project, tmp_path):
    executor = Executor(("swap", "04", 5))
    result = run(checkpoint_project, tmp_path, executor, CheckpointVerifier())
    assert result["status"] == "completed"
    assert "Last rejected candidate" in executor.calls[1]["prompt"]
    assert "Last rejected candidate" not in executor.calls[2]["prompt"]
    assert executor.calls[2]["score_before"] == "04"
    history = result["milestones"]["M1"]["history"]
    assert history[1]["retained_equal"] and "rejected_candidate" not in history[1]


def test_unchanged_files_do_not_create_equal_verdict_checkpoints(checkpoint_project, tmp_path):
    executor = Executor((4, 4, 4))
    result = run(checkpoint_project, tmp_path, executor, CheckpointVerifier())
    step = result["milestones"]["M1"]
    assert result["status"] == "escalated" and step["plateau"] == 3
    assert all(not row["retained_equal"] and not row["checkpoint_updated"] for row in step["history"])
    assert Path(step["best_snapshot"]).name == "start"


def test_failed_executor_equal_verdict_is_rolled_back(checkpoint_project, tmp_path):
    class Failed(Executor):
        def run(self, *args, **kwargs):
            return {**super().run(*args, **kwargs), "ok": False, "stop": "tool_contract_failure"}

    executor = Failed(("04",))
    result = run(checkpoint_project, tmp_path, executor, CheckpointVerifier())
    assert result["reason"] == "M1:executor_failed:tool_contract_failure"
    step = result["milestones"]["M1"]
    assert step["history"][0]["retained_equal"] is False
    assert Path(step["best_snapshot"]).name == "start"
    assert (tmp_path / "run/workspace/score.txt").read_text() == "4"
    assert (tmp_path / "run/product/score.txt").read_text() == "4"
    assert len(executor.calls) == 1


def test_unverified_edit_never_replaces_durable_checkpoint(checkpoint_project, tmp_path):
    original = CheckpointVerifier()

    def broken(cfg, workspace, scope, out):
        if out.parent.name == "attempt_01":
            raise verify.VerifierError("independent verifier failed")
        return original(cfg, workspace, scope, out)

    executor = Executor(("04",))
    result = run(checkpoint_project, tmp_path, executor, broken)
    assert result["status"] == "verification_failed"
    step = result["milestones"]["M1"]
    assert Path(step["best_snapshot"]).name == "start"
    assert step["best_workspace_sha"] == engine.tree_hash(Path(step["best_snapshot"]))
    assert not step["history"]
    assert not (tmp_path / "run/episodes/M1/attempt_01/snapshot").exists()
    assert not (tmp_path / "run/product").exists()


def test_equal_verdict_checkpoint_survives_resume_without_replaying_edit(checkpoint_project, tmp_path):
    def interrupted(name, data):
        if name == "attempt_verified":
            raise KeyboardInterrupt()

    first = Executor(("04",))
    with pytest.raises(KeyboardInterrupt):
        run(checkpoint_project, tmp_path, first, CheckpointVerifier(), observer=interrupted)
    second = Executor((5,))
    result = run(checkpoint_project, tmp_path, second, CheckpointVerifier())
    assert result["status"] == "completed"
    assert len(first.calls) == len(second.calls) == 1
    assert second.calls[0]["score_before"] == "04"
    assert "Remaining failure after candidate '04'" in second.calls[0]["prompt"]
    assert result["budget"]["role_calls"] == result["budget"]["native_calls"] == 2


def test_native_uncertainty_stops_and_blocks_resume(project, tmp_path):
    class Uncertain(Executor):
        def run(self, *args, **kwargs):
            self.calls.append(args)
            raise LocalError("Timeout is not cancellation", 502)

    executor, verifier = Uncertain(), Verifier()
    result = run(project, tmp_path, executor, verifier)
    assert result["status"] == "uncertain"
    assert result["budget"]["pending"]["uncertain"] is True
    count = len(verifier.calls)
    result = run(project, tmp_path, executor, verifier)
    assert result["status"] == "uncertain"
    assert len(executor.calls) == 1
    assert len(verifier.calls) == count


def test_malformed_usage_keeps_reservation(project, tmp_path):
    class BadUsage(Executor):
        def run(self, *args, **kwargs):
            return make_result(usage={"input_tokens": True, "output_tokens": 0, "native_calls": 0})

    result = run(project, tmp_path, BadUsage())
    assert result["status"] == "uncertain"
    assert result["budget"]["pending"] is not None


def test_failed_executor_cannot_accept_partial_edits(project, tmp_path):
    class Failed(Executor):
        def run(self, *args, **kwargs):
            result = super().run(*args, **kwargs)
            return {**result, "ok": False, "stop": "tool_contract_failure"}

    executor = Failed((2,))
    result = run(project, tmp_path, executor)
    assert result["status"] == "escalated"
    assert len(executor.calls) == 1
    assert (tmp_path / "run" / "workspace" / "score.txt").read_text() == "0"


def test_role_budget_blocks_second_milestone_and_persists(project, tmp_path):
    executor = Executor((1, 2))
    limits = {**LIMITS, "max_native_calls": 1}
    result = run(project, tmp_path, executor, limits=limits)
    assert result["status"] == "budget_exhausted"
    assert result["budget"]["native_calls"] == 1
    result = run(project, tmp_path, executor, limits=limits)
    assert result["status"] == "budget_exhausted"
    assert len(executor.calls) == 1


def test_all_memory_roles_are_budgeted_including_final(project, tmp_path, monkeypatch):
    enable_memory(project)
    milestones = []

    def learn(cfg, directory, milestone, attempts, current_store, executor_call):
        milestones.append((milestone["id"], current_store))
        for role in ("dream", "check"):
            executor_call(role, "{}", directory / "workspace", directory / "memory" / f"{milestone['id']}-{role}")
        store = directory / "memory" / milestone["id"]
        store.mkdir()
        (store / "lessons.md").write_text("Use the spec.")
        return {"status": "accepted", "candidate_store": str(store), "store_identifier": store.name}

    class RoleExecutor(Executor):
        def run(self, role, prompt, workspace, out, timeout_s=None):
            if role in ("dream", "check"):
                return make_result(summary="{}")
            return super().run(role, prompt, workspace, out, timeout_s)

    mock_memory(monkeypatch, learn)
    result = run(project, tmp_path, RoleExecutor())
    assert result["status"] == "completed"
    assert result["budget"]["native_calls"] == 6
    assert result["budget"]["role_calls"] == 6
    assert [m[0] for m in milestones] == ["M1", "M2"]
    assert milestones[0][1] is None
    assert milestones[1][1] == tmp_path / "run" / "memory" / "M1"


def test_invalid_learning_never_promotes_and_is_bounded(project, tmp_path, monkeypatch):
    enable_memory(project)
    calls = []

    def learn(cfg, directory, milestone, attempts, current_store, executor_call, *, previous_rejection=None):
        calls.append((milestone["id"], previous_rejection))
        return {"status": "rejected", "reason": "invalid checker JSON", "candidate_store": None}

    mock_memory(monkeypatch, learn)
    executor = Executor()
    result = run(project, tmp_path, executor)
    assert result["status"] == "learning_failed"
    assert result["milestones"]["M1"]["status"] == "accepted"
    assert result["memory"]["store"] is None
    assert [item[0] for item in calls] == ["M1", "M1"]
    assert calls[0][1] is None
    assert calls[1][1] == result["memory"]["log"][0]
    assert calls[1][1]["reason"] == "invalid checker JSON"
    assert len(executor.calls) == 1
    run(project, tmp_path, executor)
    assert len(calls) == 2


def test_spec_tampering_stops_before_verification(project, tmp_path):
    class Tampering(Executor):
        def run(self, role, prompt, workspace, out, timeout_s=None):
            (workspace / "SPEC.md").write_text("modified")
            return make_result()

    verifier = Verifier()
    result = run(project, tmp_path, Tampering(), verifier)
    assert result["status"] == "blocked"
    assert len(verifier.calls) == 2  # baseline and episode initial; no post-tamper verifier


def test_resume_settled_attempt_verifies_without_replay(project, tmp_path, monkeypatch):
    original = Verifier()

    def interrupted(cfg, workspace, scope, out):
        if out.parent.name == "attempt_01" and out.parent.parent.name == "M1":
            raise KeyboardInterrupt()
        return original(cfg, workspace, scope, out)

    first = Executor((1,))
    with pytest.raises(KeyboardInterrupt):
        run(project, tmp_path, first, interrupted)
    second = Executor((2,))
    result = run(project, tmp_path, second)
    assert result["status"] == "completed"
    assert len(first.calls) == len(second.calls) == 1
    assert "M2" in second.calls[0]["prompt"]
    assert result["budget"]["native_calls"] == 2


def test_elapsed_time_and_counters_survive_reinitialization(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr("llmstack.three_loop.ledger.time.time", lambda: clock[0])
    ledger = Ledger(tmp_path / "ledger.json", {**LIMITS, "max_run_seconds": 10})
    reservation = ledger.begin("build", tmp_path / "attempt")
    ledger.finish(reservation, make_result())
    clock[0] += 11
    resumed = Ledger(tmp_path / "ledger.json", {**LIMITS, "max_run_seconds": 10})
    assert resumed.state["native_calls"] == 1
    with pytest.raises(LocalError, match="duration budget"):
        resumed.begin("build", tmp_path / "attempt2")


def test_native_budget_rejection_keeps_prior_turn_usage(project, tmp_path):
    class Exhausted(Executor):
        def run(self, *args, **kwargs):
            self.calls.append(args)
            return make_result(ok=False, stop="budget_exhausted",
                               usage={"input_tokens": 400, "output_tokens": 20, "native_calls": 3})

    executor = Exhausted()
    result = run(project, tmp_path, executor)
    assert result["status"] == "budget_exhausted"
    assert result["budget"]["native_calls"] == 3
    assert result["budget"]["input_tokens"] == 400
    assert result["budget"]["pending"] is None
    assert len(executor.calls) == 1


def test_actual_usage_overrun_is_accounted_before_stop(project, tmp_path):
    result = run(project, tmp_path, limits={**LIMITS, "max_total_tokens": 11})
    assert result["status"] == "budget_exhausted"
    assert result["budget"]["input_tokens"] + result["budget"]["output_tokens"] == 12
    assert result["budget"]["pending"] is None


def test_unknown_executor_exception_is_uncertain_not_retryable(project, tmp_path):
    class Crashed(Executor):
        def run(self, *args, **kwargs):
            raise RuntimeError("process interaction failed")

    result = run(project, tmp_path, Crashed())
    assert result["status"] == "uncertain"
    assert result["budget"]["pending"]["uncertain"] is True


def test_wordfreq_real_verifier_discovers_fifteen_failing_seed_tests(tmp_path):
    """Real pinned verifier, no model invocation: validates the baseline oracle."""
    project = Path(__file__).resolve().parents[2] / "examples/three-loop/wordfreq/threeloop.json"

    class NoInference:
        def run(self, *args, **kwargs):
            raise LocalError("Fixture stops before inference", 400)

    result = run_project(project, tmp_path / "run", NoInference(), limits=LIMITS)
    assert result["status"] == "blocked"
    baseline = json.loads((tmp_path / "run" / "baseline_verify.json").read_text())
    assert baseline["summary"]["total"] == 15
    assert baseline["summary"]["passed"] == 0
    assert baseline["summary"]["unmapped"] == 0
    assert {k: v["total"] for k, v in baseline["summary"]["by_milestone"].items()} == {"M1": 5, "M2": 4, "M3": 6}


def test_real_memory_module_integrates_all_roles(project, tmp_path):
    enable_memory(project)

    class LocalRoles(Executor):
        def run(self, role, prompt, workspace, out, timeout_s=None):
            if role == "dream":
                return make_result(summary=json.dumps({"files": [{"path": "lessons.md", "content":
                    "Read the specification before editing the implementation."}]}))
            if role == "check":
                return make_result(summary='{"contradictions": []}')
            return super().run(role, prompt, workspace, out, timeout_s)

    result = run(project, tmp_path, LocalRoles())
    assert result["status"] == "completed"
    assert result["budget"]["native_calls"] == 6
    assert len(result["memory"]["log"]) == 2
    for item in result["memory"]["log"]:
        assert item["status"] == "accepted"
        audit = json.loads(Path(item["audit_path"]).read_text())
        assert audit["full_spec_checked"] is True
    assert Path(result["memory"]["store"]).parent == tmp_path / "run" / "memory"


@pytest.mark.parametrize("lost_id", ["AC-1.10", "AC-6.1", "AC-6.2"])
def test_higher_total_cannot_replace_any_previously_passing_check(project, tmp_path, lost_id):
    """The M6 clock regression must lose even when it fixes three other checks."""
    (project.parent / "SPEC.md").write_text(
        "## M1 — Foundation\n- **AC-1.10** The clock stays at 60 ticks/s.\n\n"
        "## M6 — UI\n- **AC-6.1** READY is visible.\n"
        "- **AC-6.2** Input works.\n- **AC-6.4** Audio works.\n"
        "- **AC-6.17** Rendering works.\n")
    (project.parent / "seed/score.txt").write_text("seed")
    initial_passes = {"AC-1.10", "AC-6.1"}
    all_ids = [("AC-1.10", "M1"), ("AC-6.1", "M6"), ("AC-6.2", "M6"),
               ("AC-6.4", "M6"), ("AC-6.17", "M6")]
    passing = {
        "seed": initial_passes,
        "regressed": {identifier for identifier, _ in all_ids} - {lost_id},
        "partial": initial_passes | {"AC-6.2"},
        "done": {identifier for identifier, _ in all_ids},
    }

    def verifier(cfg, workspace, scope, out):
        value = (workspace / "score.txt").read_text()
        rows = [{"id": identifier, "milestone": milestone,
                 "pass": identifier in passing[value], "cls": "ui",
                 "message": "observed 575 ticks/s" if identifier == "AC-1.10" else "not working"}
                for identifier, milestone in all_ids if scope is None or milestone in scope]
        return {"results": rows, "summary": {
            "passed": sum(row["pass"] for row in rows), "total": len(rows)}}

    acquired_pass = lost_id == "AC-6.2"
    executor = Executor(("partial", "regressed", "done") if acquired_pass else
                        ("regressed", "partial", "done"))
    result = run(project, tmp_path, executor, verifier)
    assert result["status"] == "completed"
    expected_starts = ["seed", "partial", "partial"] if acquired_pass else ["seed", "seed", "partial"]
    assert [call["score_before"] for call in executor.calls] == expected_starts
    history = result["milestones"]["M6"]["history"]
    rejected, partial = (history[1], history[0]) if acquired_pass else (history[0], history[1])
    assert rejected["passed"] == 4  # Higher total, but a seed pass or newly acquired pass was lost.
    assert rejected["improved"] is False and rejected["checkpoint_updated"] is False
    assert rejected["regressions"] == [lost_id]
    assert rejected["rejected_candidate"]["lost_ids"] == [lost_id]
    bad_attempt = "attempt_02" if acquired_pass else "attempt_01"
    assert not (tmp_path / "run/episodes/M6" / bad_attempt / "snapshot").exists()
    assert partial["checkpoint_updated"] and partial["passed"] == 3
    assert history[2]["checkpoint_updated"] and history[2]["passed"] == 5
    assert result["final_verification"]["summary"] == {"passed": 5, "total": 5}
