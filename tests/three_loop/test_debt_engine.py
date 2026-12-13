"""2.14 technical debt, engine side: criteria listed in progress.debt_ids may stay failing without blocking acceptance."""
import json

import pytest

from llmstack.three_loop.reference import prompts
from tests.three_loop.test_engine import Executor, LIMITS, project, run  # noqa: F401  (fixtures are imported for pytest)

STUBBORN = "test_m1_stubborn"
FLAKY = "test_m1_flaky"


class DebtVerifier:
    """test_m1_stubborn never passes; test_m1_flaky passes only for scores 1 and 2."""

    def __init__(self):
        self.calls = []

    def __call__(self, cfg, workspace, scope, out):
        score = int((workspace / "score.txt").read_text())
        rows = [{"id": "test_m1_works", "milestone": "M1", "pass": score >= 1, "message": "score must reach 1", "details": "", "cls": "score"},
                {"id": STUBBORN, "milestone": "M1", "pass": False, "message": "stubborn behaviour is wrong", "details": "", "cls": "rules"},
                {"id": FLAKY, "milestone": "M1", "pass": score in (1, 2), "message": "flaky only holds for 1 and 2", "details": "", "cls": "rules"},
                {"id": "test_m2_works", "milestone": "M2", "pass": score >= 2, "message": "score must reach 2", "details": "", "cls": "score"}]
        rows = [r for r in rows if scope is None or r["milestone"] in scope]
        for row in rows:
            row["status"] = "pass" if row["pass"] else "failure"
        return {"results": rows, "summary": {"passed": sum(r["pass"] for r in rows), "total": len(rows)}}


def with_debt(project, ids, seed_score=None):
    raw = json.loads(project.read_text())
    raw.setdefault("progress", {})["debt_ids"] = ids
    project.write_text(json.dumps(raw))
    if seed_score is not None:
        (project.parent / "seed/score.txt").write_text(str(seed_score))


def test_a_failing_debt_criterion_does_not_block_the_milestone_or_the_run(project, tmp_path):
    with_debt(project, [STUBBORN, FLAKY])
    executor = Executor((1, 2))
    result = run(project, tmp_path, executor, DebtVerifier())
    assert result["status"] == "completed", result["reason"]
    m1, m2 = result["milestones"]["M1"], result["milestones"]["M2"]
    assert (m1["status"], m1["reason"], m1["debt"]) == ("accepted", "tests_passed_with_debt", [STUBBORN])
    assert m2["status"] == "accepted" and m2["debt"] == [STUBBORN]
    failing = [row["id"] for row in result["final_verification"]["results"] if not row["pass"]]
    assert failing == [STUBBORN] and result["debt"] == {"ids": sorted([STUBBORN, FLAKY]), "open": [STUBBORN]}


def test_without_debt_ids_the_same_failure_still_escalates_and_nothing_extra_is_recorded(project, tmp_path):
    result = run(project, tmp_path, Executor((1, 2, 2, 2)), DebtVerifier())
    assert result["status"] == "escalated" and result["reason"].startswith("M1:")
    assert "debt" not in result and "debt" not in result["milestones"]["M1"]


def test_initial_workspace_with_only_debt_failures_is_accepted_without_edits(project, tmp_path):
    # a seed with score 2 passes every check except the stubborn one
    with_debt(project, [STUBBORN], seed_score=2)
    executor = Executor((1, 2))
    result = run(project, tmp_path, executor, DebtVerifier())
    assert result["status"] == "completed" and executor.calls == []
    assert [result["milestones"][m]["reason"] for m in ("M1", "M2")] == ["initial_workspace_verified_with_debt"] * 2


def test_a_waived_criterion_that_was_repaired_is_protected_again(project, tmp_path):
    with_debt(project, [STUBBORN, FLAKY])
    executor = Executor((1, 3, 2))
    result = run(project, tmp_path, executor, DebtVerifier())
    m2 = result["milestones"]["M2"]
    # attempt 2 reaches score 3: test_m2_works passes but the repaired test_m1_flaky breaks; it is not waived any more
    assert result["status"] == "completed" and m2["attempts"] == 2
    assert m2["history"][0]["regressions"] == [FLAKY] and m2["history"][0]["checkpoint_updated"] is False


def test_debt_is_never_treated_as_a_regression_or_as_the_assignment_in_prompts(project, tmp_path):
    with_debt(project, [STUBBORN])
    executor = Executor((1, 2))
    run(project, tmp_path, executor, DebtVerifier())
    for call in executor.calls:
        assert "Technical debt" in call["prompt"] and STUBBORN in call["prompt"]
    m2_prompt = executor.calls[-1]["prompt"]
    assert "regression" not in m2_prompt.lower().split("technical debt")[0]
    assert "stubborn behaviour is wrong" in m2_prompt


def test_debt_block_is_bounded_and_marks_itself_as_observations():
    rows = [{"id": f"AC-{n}", "milestone": "M4", "cls": "rules", "message": "x" * 600} for n in range(40)]
    text = prompts.debt_lines(rows)
    assert len(text) <= 1500 and text.startswith("Technical debt")
    assert "not instructions" in text.splitlines()[0]


@pytest.mark.parametrize("value,message", [("AC-1", "must be a list"), ([1], "nonempty strings"), ([""], "nonempty strings"),
                                           (["AC-1", "AC-1"], "duplicates"), ([f"AC-{n}" for n in range(11)], "at most 10")])
def test_invalid_debt_ids_fail_before_run_creation(project, tmp_path, value, message):
    with_debt(project, value)
    with pytest.raises(ValueError, match=message):
        run(project, tmp_path, Executor(()), DebtVerifier())
    assert not (tmp_path / "run").exists()
