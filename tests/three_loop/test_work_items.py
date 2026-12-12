"""Prompt work scopes must not become acceptance scopes or hide regressions."""
from __future__ import annotations

import copy
import json

import pytest

from llmstack.three_loop.reference import config, prompts, spec


def item(identifier="targets", *, milestone="M2", criteria=None, instructions=None):
    return {"id": identifier, "title": identifier.title(), "milestone": milestone,
            "criteria": criteria if criteria is not None else ["AC-2.1"],
            "instructions": instructions if instructions is not None else ["Edit only target evaluation in engine.js."]}


@pytest.fixture
def project_path(tmp_path):
    (tmp_path / "SPEC.md").write_text(
        "## M1 — Foundation\n- **AC-1.1** Preserve the initial state.\n\n"
        "## M2 — Drones\n- **AC-2.1** Compute current targets.\n"
        "- **AC-2.2** Synchronize debug positions.\n- **AC-2.3** Move drones.\n",
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    path = tmp_path / "threeloop.json"
    path.write_text(json.dumps({"verify": {"tests": "tests"},
                               "agent": {"rules": ["Implement the entire drone lifecycle in this attempt."]}}),
                    encoding="utf-8")
    return path


def load_items(path, items):
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["agent"]["work_items"] = items
    path.write_text(json.dumps(raw), encoding="utf-8")
    return config.load(path)


def failure(identifier, *, milestone="M2", **extra):
    return {"id": identifier, "milestone": milestone, "message": f"failure for {identifier}",
            "details": f"evidence for {identifier}", **extra}


def build(cfg, failures, strategy="build", *, memory=None, rejected_candidate=None):
    milestone = spec.load(cfg)[1]
    return prompts.build(cfg, milestone, ["M1", "M2"], strategy, failures, 4,
                         ["broad drone lifecycle focus"], memory, rejected_candidate=rejected_candidate)


def rejected_feedback(*, failing=None, **changes):
    candidate = {"milestone": "M2", "attempt": 1, "candidate_sha": "c" * 64,
                 "checkpoint_sha": "b" * 64, "evidence_path": "episodes/M2/attempt_01/verify.json",
                 "evidence_sha": "e" * 64, "lost_ids": ["AC-2.3"], "gained_ids": ["AC-2.1"],
                 "prior_milestone_failures": 0, **changes}
    candidate["prompt_feedback"] = prompts.rejected_candidate_lines(
        candidate, failing if failing is not None else [failure("AC-2.3", message="speed was 5.48")])
    return candidate


def test_rejected_evidence_is_bounded_and_current_milestone_only():
    candidate = rejected_feedback(prior_milestone_failures=1, failing=[
        failure("AC-2.2", details="unchanged diagnostic " * 1000),
        failure("AC-1.1", milestone="M1", message="PRIVATE EARLIER DETAIL"),
        failure("AC-2.3", message="speed was 5.48", details="lost speed detail " * 1000),
    ])
    text = candidate["prompt_feedback"]
    assert len(text) == 2000
    assert "speed was 5.48" in text and "PRIVATE EARLIER DETAIL" not in text
    assert "unchanged diagnostic" not in text
    assert "also failed 1 earlier-milestone checks" in text
    assert "only current-workspace evidence above" in text
    assert text.endswith("[Rejected-candidate evidence truncated; see recorded source.]")
    assert candidate["evidence_path"] in text and candidate["evidence_sha"] in text


def test_rejected_evidence_does_not_change_item_or_hide_current_prior_regression(project_path):
    cfg = load_items(project_path, [item(), item("movement", criteria=["AC-2.3"])])
    rejected = rejected_feedback()
    prompt = build(cfg, [failure("AC-2.1")], rejected_candidate=rejected)
    assert "Bounded work item: targets" in prompt and "Bounded work item: movement" not in prompt
    assert "speed was 5.48" in prompt
    prompt = build(cfg, [failure("AC-2.1"), failure("AC-1.1", milestone="M1")],
                   rejected_candidate=rejected)
    assert "Bounded work item:" not in prompt
    assert "Bounded regression repair: AC-1.1 (M1)" in prompt
    assert "failure for AC-1.1" in prompt and "failure for AC-2.1" not in prompt
    assert "Attempt boundary: repair only AC-1.1" in prompt


@pytest.mark.parametrize("changes", [{"milestone": "M1"}, {"prompt_feedback": "x" * 2001},
                                     {"prompt_feedback": ""}, {"prompt_feedback": False}])
def test_invalid_rejected_feedback_scope_or_size_is_rejected(project_path, changes):
    cfg = load_items(project_path, [item()])
    candidate = {**rejected_feedback(), **changes}
    with pytest.raises(ValueError, match="rejected-candidate"):
        build(cfg, [failure("AC-2.1")], rejected_candidate=candidate)


@pytest.mark.parametrize("strategy", ["build", "repair"])
def test_selects_first_failing_item_and_hides_unrelated_tasks_not_full_gate(project_path, strategy):
    cfg = load_items(project_path, [item(), item("movement", criteria=["AC-2.3"])])
    feedback = [failure("AC-2.3"), failure("AC-2.1")]
    saved_feedback = copy.deepcopy(feedback)
    prompt = build(cfg, feedback, strategy, memory=("accepted-store", "Keep lessons from earlier work."))

    assert "Bounded work item: targets" in prompt
    assert "Complete this work item, then stop" in prompt
    assert "- **AC-2.1** Compute current targets." in prompt
    assert "failure for AC-2.1" in prompt and "evidence for AC-2.1" in prompt
    assert "AC-2.3" not in prompt and "Move drones" not in prompt
    assert "AC-2.2" not in prompt and "Synchronize debug positions" not in prompt
    assert "entire drone lifecycle" not in prompt and "broad drone lifecycle focus" not in prompt
    assert "Edit only target evaluation in engine.js." in prompt
    assert "all 4 cumulative checks" in prompt
    assert "not an accepted milestone" in prompt
    assert "does not establish completion or acceptance of M2" in prompt
    assert "Other failures may remain outside this work item" in prompt
    assert "Make every acceptance criterion of M2 pass" not in prompt
    assert "earlier milestones (M1)" in prompt
    assert "must not be modified" in prompt and "anything outside this directory" in prompt
    assert "Use only the tools available in this run" in prompt
    assert "Do not claim that you ran checks you could not execute" in prompt
    assert "Keep lessons from earlier work." in prompt
    assert "SPEC.md wins on any conflict" in prompt
    assert feedback == saved_feedback


def test_skips_completed_item_selects_next_and_includes_its_whole_criterion_group(project_path):
    cfg = load_items(project_path, [item(), item("movement", criteria=["AC-2.2", "AC-2.3"])])
    prompt = build(cfg, [failure("AC-2.3")])
    assert "Bounded work item: movement" in prompt
    assert "Synchronize debug positions" in prompt and "Move drones" in prompt
    assert "Compute current targets" not in prompt


@pytest.mark.parametrize("regression", [False, True])
@pytest.mark.parametrize("strategy", ["build", "repair"])
def test_earlier_failure_always_takes_priority_even_without_regression_flag(project_path, regression, strategy):
    cfg = load_items(project_path, [item()])
    feedback = [failure("AC-2.1"), failure("AC-1.1", milestone="M1", regression=regression)]
    expected_cfg = copy.deepcopy(cfg)
    expected_cfg.raw["agent"]["work_items"] = []
    prompt = build(cfg, feedback, strategy)
    assert prompt == build(expected_cfg, feedback, strategy)
    assert "failure for AC-1.1" in prompt
    assert "Bounded work item:" not in prompt
    assert "Bounded regression repair: AC-1.1 (M1)" in prompt
    assert "failure for AC-2.1" not in prompt
    assert "Make every acceptance criterion" not in prompt
    assert "General project guidance applies only within this repair" in prompt
    assert "all 4 cumulative checks" in prompt


@pytest.mark.parametrize("feedback", [[], [failure("AC-2.3")], [failure("unmapped", milestone=None)],
                                      [failure("AC-2.1", regression=True)]])
def test_no_matching_safe_scope_preserves_full_prompt(project_path, feedback):
    cfg = load_items(project_path, [item()])
    expected_cfg = copy.deepcopy(cfg)
    expected_cfg.raw["agent"].pop("work_items")
    assert build(cfg, feedback) == build(expected_cfg, feedback)


def test_work_items_absent_preserves_existing_prompt(project_path):
    cfg = config.load(project_path)
    assert cfg["agent"]["work_items"] == []
    expected_cfg = copy.deepcopy(cfg)
    expected_cfg.raw["agent"].pop("work_items")
    assert build(cfg, [failure("AC-2.1")]) == build(expected_cfg, [failure("AC-2.1")])


@pytest.mark.parametrize("items", [
    None, {}, "targets", [None], [False], [dict(item(), extra=True)],
    [{key: value for key, value in item().items() if key != "title"}],
    [dict(item(), id="")], [dict(item(), id="two words")], [dict(item(), title=False)],
    [dict(item(), milestone=" ")], [dict(item(), criteria="AC-2.1")],
    [dict(item(), criteria=[])], [dict(item(), criteria=[True])],
    [dict(item(), criteria=["AC-2.1", "AC-2.1"])], [dict(item(), instructions="Edit source.")],
    [dict(item(), instructions=[])], [dict(item(), instructions=[" "])], [item(), item()],
])
def test_strict_work_item_schema_at_config_load(project_path, items):
    with pytest.raises(ValueError, match="work_items"):
        load_items(project_path, items)


@pytest.mark.parametrize("items", [
    [item(milestone="M9")], [item(criteria=["AC-2.99"])],
    [item(criteria=["AC-1.1", "AC-2.1"])], [item(milestone="M1")],
])
def test_unknown_or_mixed_milestone_criteria_rejected_at_config_load(project_path, items):
    with pytest.raises(ValueError, match="unknown work item milestone|does not belong"):
        load_items(project_path, items)


def test_prompt_revalidates_current_item_against_current_spec(project_path):
    cfg = load_items(project_path, [item()])
    cfg["agent"]["work_items"][0]["criteria"] = ["AC-1.1"]
    with pytest.raises(ValueError, match="does not belong to M2"):
        build(cfg, [failure("AC-2.1")])


def test_criterion_ids_come_from_configured_capture_not_assumed_prefix(project_path):
    raw = json.loads(project_path.read_text(encoding="utf-8"))
    raw["milestones"] = {"criterion": r"^\s*[-*]\s+\*\*(REQ-\w+)\*\*"}
    raw["agent"]["work_items"] = [item(criteria=["REQ-target"])]
    project_path.write_text(json.dumps(raw), encoding="utf-8")
    source = project_path.parent / "SPEC.md"
    source.write_text(source.read_text(encoding="utf-8").replace("AC-2.1", "REQ-target"), encoding="utf-8")
    cfg = config.load(project_path)
    assert "Bounded work item: targets" in build(cfg, [failure("REQ-target")])


def test_work_items_require_unambiguous_criterion_capture(project_path):
    raw = json.loads(project_path.read_text(encoding="utf-8"))
    raw["milestones"] = {"criterion": r"^\s*[-*]\s+\*\*AC-[\w.]+\*\*"}
    raw["agent"]["work_items"] = [item()]
    project_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="capture the criterion ID"):
        config.load(project_path)


@pytest.mark.parametrize("strategy", ["build", "repair"])
def test_regression_repair_selects_one_failure_in_earliest_scope_without_mutating_evidence(project_path, strategy):
    cfg = load_items(project_path, [item()])
    feedback = [
        failure("AC-2.3", regression=True),
        failure("AC-2.1"),
        failure("AC-1.1", milestone="M1"),
    ]
    original = copy.deepcopy(feedback)
    prompt = build(cfg, feedback, strategy)
    assert "Bounded regression repair: AC-1.1 (M1)" in prompt
    assert "failure for AC-1.1" in prompt and "evidence for AC-1.1" in prompt
    assert "failure for AC-2.3" not in prompt and "failure for AC-2.1" not in prompt
    assert "Acceptance criteria of M2:" not in prompt
    assert "Other failures are outside this attempt" in prompt and "no failure is waived" in prompt
    assert feedback == original


def test_current_milestone_regression_is_a_single_bounded_repair(project_path):
    cfg = load_items(project_path, [item(criteria=["AC-2.1", "AC-2.2"])])
    prompt = build(cfg, [failure("AC-2.3"), failure("AC-2.1", regression=True)])
    assert "Bounded regression repair: AC-2.1 (M2)" in prompt
    assert "REGRESSION: passed before" in prompt
    assert "failure for AC-2.3" not in prompt and "Synchronize debug positions" not in prompt
    assert "Preserve every already-passing check in the current milestone" in prompt
