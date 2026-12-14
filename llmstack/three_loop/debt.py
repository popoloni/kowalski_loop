"""Technical debt (2.14): when to let one or two stubborn criteria stay failing and carry them to the next stage.

Pure policy over controller evidence; nothing here reads model text. The runner applies it only when the plan sets
debt: true. A stage that closes this way is "accepted_with_debt", never "accepted". The visual gate, the frozen inputs
and the independent verifier are unchanged, and a run with debt left open is "completed_with_debt", never "completed".
"""
from __future__ import annotations

from .reference.config import DEBT_MAX_IDS

ELIGIBLE_REASONS = ("stagnation", "attempt_budget_exhausted", "turn_budget_no_edits")
# Structural, hook-contract, visual and whole-game quality criteria are never waived.
INELIGIBLE_CLASSES = ("visual", "hook-contract", "dom", "quality", "real-play")
# 2.17: a plan may opt in to waiving these two (debt.allow_classes). The other three stay refused whatever the plan says: without
# the hook contract or the DOM the verifier cannot judge the game at all, and the visual gate is a separate decision.
ALLOWABLE_CLASSES = ("quality", "real-play")
# Default thresholds; the batch plan's `debt` object may override any of LIMIT_KEYS (see limits_from).
MAX_NEW_PER_STAGE = 2   # criteria one stage may newly open as debt
MAX_TOTAL = 3           # criteria open at once, new plus carried
MIN_STAGE = "M3"        # never before this stage
CONSTANT_ROUNDS = 2     # the same failing set at the end of this many consecutive rounds of the stage
LIMIT_KEYS = ("max_per_stage", "max_total", "min_stage", "allow_classes")


def defaults() -> dict:
    return {"max_per_stage": MAX_NEW_PER_STAGE, "max_total": MAX_TOTAL, "min_stage": MIN_STAGE, "allow_classes": []}


def enabled(option) -> bool:
    """The plan's `debt` value: true or an object turns the policy on; false or absent keeps the pre-2.14 behaviour."""
    return option is True or isinstance(option, dict)


def limits_from(option, stages=()) -> dict:
    """Thresholds for a plan's `debt` value (true = defaults, an object overrides any of LIMIT_KEYS). Raises ValueError."""
    limits = defaults()
    if isinstance(option, dict):
        unknown = set(option) - set(LIMIT_KEYS)
        if unknown:
            raise ValueError("debt may only set " + ", ".join(LIMIT_KEYS))
        limits.update(option)
    for key in ("max_per_stage", "max_total"):
        if type(limits[key]) is not int or limits[key] < 1:
            raise ValueError(f"debt.{key} must be a positive integer")
    if limits["max_total"] > DEBT_MAX_IDS or limits["max_per_stage"] > limits["max_total"]:
        raise ValueError(f"debt.max_per_stage must not exceed debt.max_total, which is at most {DEBT_MAX_IDS}")
    if not isinstance(limits["min_stage"], str) or (stages and limits["min_stage"] not in stages):
        raise ValueError("debt.min_stage must be one of " + ", ".join(stages))
    classes = limits["allow_classes"]
    if not isinstance(classes, (list, tuple)) or any(not isinstance(name, str) for name in classes) or len(set(classes)) != len(classes):
        raise ValueError("debt.allow_classes must be a list of distinct class names")
    never = [name for name in classes if name in INELIGIBLE_CLASSES and name not in ALLOWABLE_CLASSES]
    if never:
        raise ValueError(f"debt.allow_classes: {', '.join(never)} can never be waived (only {', '.join(ALLOWABLE_CLASSES)} may be allowed)")
    if any(name not in ALLOWABLE_CLASSES for name in classes):
        raise ValueError("debt.allow_classes may only name " + ", ".join(ALLOWABLE_CLASSES))
    limits["allow_classes"] = sorted(classes)
    return limits


def failing_rows(report) -> list[dict]:
    return [row for row in (report or {}).get("results", []) if row.get("pass") is not True]


def failing_ids(report) -> list[str]:
    return sorted(row["id"] for row in failing_rows(report))


def propose(stage, stages, summary, carried, prior, limits=None):
    """(descriptor, None) when this escalated stage job may close with debt, else (None, why).

    summary: the job's summary.json; carried: ids the previous stage left open; prior: earlier rounds of this stage as
    [{"failing": [ids]}, ...] in order. The descriptor lists every id still failing, the newly opened ones, and the ones
    carried over. limits: see limits_from (default thresholds when omitted)."""
    limits = limits or defaults()
    if stage not in stages or stages.index(stage) < stages.index(limits["min_stage"]):
        return None, "stage_too_early"
    steps = summary.get("milestones") or {}
    if summary.get("status") != "escalated" or str(summary.get("reason") or "").split(":")[0] != stage:
        return None, "not_escalated_in_this_stage"
    if str(summary["reason"]).split(":", 1)[1] not in ELIGIBLE_REASONS:
        return None, "ineligible_reason"
    earlier = stages[:stages.index(stage)]
    if any((steps.get(m) or {}).get("status") != "accepted" for m in earlier) or (steps.get(stage) or {}).get("status") != "escalated":
        return None, "earlier_milestone_not_accepted"
    rows = failing_rows(summary.get("final_verification"))
    ids = sorted(row["id"] for row in rows)
    carried = sorted(set(carried))
    if not ids or len(ids) != len(set(ids)):
        return None, "no_failing_criteria"
    new = [row for row in rows if row["id"] not in carried]
    if not new:
        return None, "nothing_new_to_carry"
    if any(row.get("milestone") != stage for row in new):
        return None, "earlier_milestone_failure"
    if len(new) > limits["max_per_stage"] or len(ids) > limits["max_total"]:
        return None, "too_many_failing_criteria"
    refused = [name for name in INELIGIBLE_CLASSES if name not in limits.get("allow_classes", ())]
    if any(str(row.get("cls", "")) in refused for row in new):
        return None, "ineligible_class"
    needed = CONSTANT_ROUNDS - 1
    if len(prior) < needed or any(entry.get("failing") != ids for entry in prior[-needed:]):
        return None, "failing_set_not_constant"
    return {"ids": ids, "opened": sorted(row["id"] for row in new), "carried": [i for i in carried if i in ids]}, None
