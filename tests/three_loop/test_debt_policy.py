"""2.14 technical debt policy: the pure eligibility rules."""
import pytest

from llmstack.three_loop import debt

STAGES = tuple(f"M{i}" for i in range(1, 7))


def row(identifier, milestone="M4", cls="rules", ok=False):
    return {"id": identifier, "milestone": milestone, "pass": ok, "cls": cls, "message": "m"}


def summary(failing=(row("AC-4.7"),), stage="M4", reason="turn_budget_no_edits", status="escalated"):
    steps = {m: {"status": "accepted"} for m in STAGES[:STAGES.index(stage)]}
    steps[stage] = {"status": "escalated"}
    passing = [row("AC-1.1", "M1", ok=True)]
    return {"status": status, "reason": f"{stage}:{reason}", "milestones": steps,
            "final_verification": {"results": passing + list(failing)}}


PRIOR = [{"failing": ["AC-4.7"]}]


def propose(**kwargs):
    base = {"stage": "M4", "stages": STAGES, "summary": summary(), "carried": [], "prior": PRIOR}
    return debt.propose(**{**base, **kwargs})


def test_the_stubborn_single_criterion_of_run_26_qualifies():
    found, why = propose()
    assert why is None and found == {"ids": ["AC-4.7"], "opened": ["AC-4.7"], "carried": []}


@pytest.mark.parametrize("reason", ["stagnation", "attempt_budget_exhausted", "turn_budget_no_edits"])
def test_every_stalled_escalation_reason_qualifies(reason):
    assert propose(summary=summary(reason=reason))[1] is None


@pytest.mark.parametrize("kwargs,why", [
    ({"summary": summary(reason="executor_failed:request_rejected")}, "ineligible_reason"),
    ({"summary": summary(reason="duration_budget_low")}, "ineligible_reason"),
    ({"summary": summary(status="completed")}, "not_escalated_in_this_stage"),
    ({"summary": summary(stage="M3"), "stage": "M4"}, "not_escalated_in_this_stage"),
    ({"stage": "M2", "summary": summary(stage="M2", failing=(row("AC-2.1", "M2"),)), "prior": [{"failing": ["AC-2.1"]}]}, "stage_too_early"),
    ({"summary": summary(failing=())}, "no_failing_criteria"),
    ({"summary": summary(failing=(row("AC-4.1"), row("AC-4.2"), row("AC-4.3")))}, "too_many_failing_criteria"),
    ({"summary": summary(failing=(row("AC-4.7", cls="visual"),))}, "ineligible_class"),
    ({"summary": summary(failing=(row("AC-4.7", cls="dom"),))}, "ineligible_class"),
    ({"summary": summary(failing=(row("AC-3.2", "M3"),))}, "earlier_milestone_failure"),
    ({"prior": []}, "failing_set_not_constant"),
    ({"prior": [{"failing": ["AC-4.6"]}]}, "failing_set_not_constant"),
    ({"prior": [{"failing": ["AC-4.7", "AC-4.6"]}]}, "failing_set_not_constant"),
])
def test_everything_else_is_refused_with_a_reason(kwargs, why):
    assert propose(**kwargs) == (None, why)


def test_an_earlier_milestone_that_is_not_accepted_refuses_debt():
    bad = summary()
    bad["milestones"]["M2"]["status"] = "escalated"
    assert propose(summary=bad) == (None, "earlier_milestone_not_accepted")


def test_carried_criteria_do_not_count_as_new_but_count_towards_the_total():
    carried = summary(failing=(row("AC-3.4", "M3"), row("AC-4.7")), stage="M4")
    found, why = propose(summary=carried, carried=["AC-3.4"], prior=[{"failing": ["AC-3.4", "AC-4.7"]}])
    assert why is None and found == {"ids": ["AC-3.4", "AC-4.7"], "opened": ["AC-4.7"], "carried": ["AC-3.4"]}
    four = summary(failing=(row("AC-3.4", "M3"), row("AC-3.5", "M3"), row("AC-4.7"), row("AC-4.8")))
    assert propose(summary=four, carried=["AC-3.4", "AC-3.5"], prior=[{"failing": ["AC-3.4", "AC-3.5", "AC-4.7", "AC-4.8"]}]) \
        == (None, "too_many_failing_criteria")


def test_only_carried_failures_is_not_a_new_debt():
    only = summary(failing=(row("AC-3.4", "M3"),))
    assert propose(summary=only, carried=["AC-3.4"], prior=[{"failing": ["AC-3.4"]}]) == (None, "nothing_new_to_carry")


# ---- configurable thresholds ------------------------------------------------------------------------------------------

def test_limits_default_to_two_new_three_total_and_not_before_m3():
    assert debt.limits_from(True, STAGES) == {"max_per_stage": 2, "max_total": 3, "min_stage": "M3", "allow_classes": []}
    assert debt.limits_from({}, STAGES) == debt.limits_from(True, STAGES) == debt.limits_from(None, STAGES)
    assert debt.limits_from({"max_per_stage": 1, "min_stage": "M5"}, STAGES) == {"max_per_stage": 1, "max_total": 3, "min_stage": "M5", "allow_classes": []}


@pytest.mark.parametrize("option,expected", [(True, True), ({}, True), ({"max_total": 4}, True), (False, False), (None, False), ("on", False), (1, False)])
def test_only_true_or_an_object_turns_the_policy_on(option, expected):
    assert debt.enabled(option) is expected


@pytest.mark.parametrize("option,message", [({"max_per_stage": 0}, "positive integer"), ({"max_total": -1}, "positive integer"),
                                            ({"max_per_stage": True}, "positive integer"), ({"max_per_stage": 4}, "must not exceed"),
                                            ({"max_total": 11}, "at most 10"), ({"min_stage": "M0"}, "min_stage"), ({"nope": 1}, "may only set"),
                                            ({"allow_classes": "quality"}, "allow_classes"), ({"allow_classes": [1]}, "allow_classes"),
                                            ({"allow_classes": ["quality", "quality"]}, "allow_classes"), ({"allow_classes": ["rules"]}, "allow_classes"),
                                            ({"allow_classes": ["visual"]}, "never be waived"), ({"allow_classes": ["dom"]}, "never be waived"),
                                            ({"allow_classes": ["hook-contract"]}, "never be waived")])
def test_invalid_limits_raise(option, message):
    with pytest.raises(ValueError, match=message):
        debt.limits_from(option, STAGES)


def three_new():
    return summary(failing=(row("AC-4.1"), row("AC-4.2"), row("AC-4.3")))


def test_a_larger_per_stage_limit_admits_what_the_default_refuses():
    both = {"failing": ["AC-4.1", "AC-4.2", "AC-4.3"]}
    assert propose(summary=three_new(), prior=[both]) == (None, "too_many_failing_criteria")
    found, why = propose(summary=three_new(), prior=[both], limits={"max_per_stage": 3, "max_total": 3, "min_stage": "M3"})
    assert why is None and found["opened"] == ["AC-4.1", "AC-4.2", "AC-4.3"]


def test_a_smaller_per_stage_limit_refuses_what_the_default_admits():
    two = summary(failing=(row("AC-4.1"), row("AC-4.2")))
    prior = [{"failing": ["AC-4.1", "AC-4.2"]}]
    assert propose(summary=two, prior=prior)[1] is None
    assert propose(summary=two, prior=prior, limits={"max_per_stage": 1, "max_total": 3, "min_stage": "M3"}) == (None, "too_many_failing_criteria")


def test_the_total_limit_counts_carried_criteria_and_can_be_raised():
    four = summary(failing=(row("AC-3.4", "M3"), row("AC-3.5", "M3"), row("AC-4.7"), row("AC-4.8")))
    prior = [{"failing": ["AC-3.4", "AC-3.5", "AC-4.7", "AC-4.8"]}]
    kwargs = {"summary": four, "carried": ["AC-3.4", "AC-3.5"], "prior": prior}
    assert propose(**kwargs) == (None, "too_many_failing_criteria")
    found, why = propose(**kwargs, limits={"max_per_stage": 2, "max_total": 4, "min_stage": "M3"})
    assert why is None and found["carried"] == ["AC-3.4", "AC-3.5"] and found["opened"] == ["AC-4.7", "AC-4.8"]


@pytest.mark.parametrize("min_stage,stage,ok", [("M5", "M4", False), ("M5", "M5", True), ("M1", "M2", True), ("M4", "M3", False)])
def test_min_stage_moves_the_earliest_stage_that_may_carry_debt(min_stage, stage, ok):
    failing = (row("AC-1.1", stage),)
    kwargs = {"stage": stage, "summary": summary(failing=failing, stage=stage), "prior": [{"failing": ["AC-1.1"]}],
              "limits": {"max_per_stage": 2, "max_total": 3, "min_stage": min_stage}}
    assert (propose(**kwargs)[1] is None) is ok


# ---- 2.17 opt-in classes -----------------------------------------------------------------------------------------------

def quality_only():
    return summary(failing=(row("AC-4.7", cls="quality"),))


def test_quality_and_real_play_are_refused_by_default_and_allowed_only_when_the_plan_names_them():
    assert propose(summary=quality_only()) == (None, "ineligible_class")
    allowed = debt.limits_from({"allow_classes": ["quality"]}, STAGES)
    found, why = propose(summary=quality_only(), limits=allowed)
    assert why is None and found["opened"] == ["AC-4.7"]
    assert propose(summary=summary(failing=(row("AC-4.7", cls="real-play"),)), limits=allowed) == (None, "ineligible_class")
    both = debt.limits_from({"allow_classes": ["real-play", "quality"]}, STAGES)
    assert propose(summary=summary(failing=(row("AC-4.7", cls="real-play"),)), limits=both)[1] is None


def test_an_allowed_class_leaves_every_other_rule_in_force():
    allowed = debt.limits_from({"allow_classes": ["quality"]}, STAGES)
    assert propose(summary=quality_only(), prior=[], limits=allowed) == (None, "failing_set_not_constant")
    assert propose(summary=summary(failing=(row("AC-4.7", cls="quality"), row("AC-4.8", cls="visual"))),
                   prior=[{"failing": ["AC-4.7", "AC-4.8"]}], limits=allowed) == (None, "ineligible_class")
    three = summary(failing=tuple(row(f"AC-4.{n}", cls="quality") for n in (1, 2, 3)))
    assert propose(summary=three, limits=allowed) == (None, "too_many_failing_criteria")


def test_a_carried_quality_criterion_is_never_judged_again_by_class():
    # Inherited debt is not new: only the criteria this stage opens are checked against the classes.
    found, why = propose(summary=summary(failing=(row("AC-3.9", "M3", cls="quality"), row("AC-4.7"))), carried=["AC-3.9"],
                         prior=[{"failing": ["AC-3.9", "AC-4.7"]}])
    assert why is None and found["opened"] == ["AC-4.7"] and found["carried"] == ["AC-3.9"]
