"""2.15: when an attempt on one work item gains nothing, the next attempt targets the next failing work item."""
import json
import re

import pytest

from llmstack.three_loop.reference import prompts
from tests.three_loop.test_engine import LIMITS, make_result, run  # noqa: F401

SPEC = ("## M1 — Everything\n- **AC-1.1** First thing.\n- **AC-1.2** Second thing.\n- **AC-1.3** Third thing.\n"
        "- **AC-1.4** Fourth thing.\n")
ITEMS = [{"id": f"item-{n}", "title": f"Item {n}", "milestone": "M1", "criteria": [f"AC-1.{n}"], "instructions": [f"Do thing {n}."]}
         for n in (1, 2, 3, 4)]


@pytest.fixture
def rotating(tmp_path):
    def make(rotate=True, **progress):
        base = tmp_path / "project"
        base.mkdir()
        (base / "seed").mkdir()
        (base / "seed/state.txt").write_text("")
        (base / "tests").mkdir()
        (base / "tests/frozen.txt").write_text("trusted")
        (base / "SPEC.md").write_text(SPEC)
        agent = {"work_items": ITEMS, **({"rotate_work_items": True} if rotate else {})}
        config = base / "threeloop.json"
        config.write_text(json.dumps({"project": "rot", "spec": "SPEC.md", "seed": "seed", "verify": {"tests": "tests"},
                                      "memory": {"enabled": False}, "agent": agent,
                                      "progress": {"plateau_limit": 20, "repeat_limit": 20, "noop_limit": 20, **progress},
                                      "budget": {"total_usd": 5.0, "max_attempts_per_milestone": 8}}))
        return config
    return make


class Verifier:
    """AC-1.n passes once state.txt contains the letter n."""

    def __call__(self, cfg, workspace, scope, out):
        done = (workspace / "state.txt").read_text()
        rows = [{"id": f"AC-1.{n}", "milestone": "M1", "pass": str(n) in done, "status": "pass" if str(n) in done else "failure",
                 "message": f"thing {n} is wrong", "details": "", "cls": "rules"} for n in (1, 2, 3, 4)]
        return {"results": rows, "summary": {"passed": sum(r["pass"] for r in rows), "total": 4}}


class Executor:
    """Targets whatever work item the prompt names; only the items in `fixable` ever change the product."""

    def __init__(self, fixable):
        self.fixable, self.targets = set(fixable), []

    def run(self, role, prompt, workspace, out, timeout_s=None):
        item = re.search(r"Bounded work item: (item-\d)", prompt)
        self.targets.append(item.group(1) if item else None)
        number = item.group(1)[-1] if item else ""
        if number in self.fixable:
            path = workspace / "state.txt"
            path.write_text(path.read_text() + number)
        return make_result(ok=True, stop="bounded_handoff" if number not in self.fixable else "success", turns=21)


def go(config, tmp_path, executor):
    return run(config, tmp_path, executor, Verifier(), limits={**LIMITS, "max_attempts": 8})


def test_without_rotation_every_attempt_targets_the_same_first_failing_item(rotating, tmp_path):
    executor = Executor(fixable={"3"})
    result = go(rotating(rotate=False), tmp_path, executor)
    assert set(executor.targets) == {"item-1"} and result["status"] == "escalated"
    assert "work_item" not in result["milestones"]["M1"]["history"][0] and "item_skips" not in result["milestones"]["M1"]


def test_a_stalled_item_is_set_aside_for_the_next_failing_one(rotating, tmp_path):
    executor = Executor(fixable={"3", "4"})
    result = go(rotating(), tmp_path, executor)
    step = result["milestones"]["M1"]
    # item-1 and item-2 cannot be fixed; item-3 and item-4 get their turn instead of item-1 forever
    assert executor.targets[:4] == ["item-1", "item-2", "item-3", "item-4"]
    assert [h["work_item"] for h in step["history"]][:4] == executor.targets[:4]
    assert [h["passed"] for h in step["history"][:4]] == [0, 0, 1, 2]


def test_items_that_keep_stalling_come_back_in_order_of_least_stalled(rotating, tmp_path):
    executor = Executor(fixable=set())
    result = go(rotating(), tmp_path, executor)
    assert executor.targets == ["item-1", "item-2", "item-3", "item-4", "item-1", "item-2", "item-3", "item-4"]
    assert result["milestones"]["M1"]["item_skips"] == {f"item-{n}": 2 for n in (1, 2, 3, 4)}


def test_an_item_that_gains_a_criterion_is_not_penalised_and_is_not_selected_again_once_fixed(rotating, tmp_path):
    executor = Executor(fixable={"1", "2", "3", "4"})
    result = go(rotating(), tmp_path, executor)
    assert result["status"] == "completed" and executor.targets == ["item-1", "item-2", "item-3", "item-4"]
    assert all(v == 0 for v in result["milestones"]["M1"]["item_skips"].values())


def test_the_selection_is_a_pure_function_of_the_skip_counts(rotating, tmp_path):
    from llmstack.three_loop.reference import config as project_config
    from llmstack.three_loop.reference import spec
    cfg = project_config.load(rotating())
    ms = spec.load(cfg)[0]
    rows = [{"id": f"AC-1.{n}", "milestone": "M1", "regression": False} for n in (1, 2, 3, 4)]
    pick = lambda skips, feedback=rows: (prompts.select_work_item(cfg, ms, ["M1"], feedback, skips) or {}).get("id")
    assert pick(None) == "item-1" and pick({}) == "item-1" and pick({"item-1": 1}) == "item-2"
    assert pick({"item-1": 2, "item-2": 1, "item-3": 1}) == "item-4"
    assert pick({"item-1": 1, "item-2": 1, "item-3": 1, "item-4": 1}) == "item-1"
    assert pick({"item-1": 5}, rows[:1]) == "item-1"  # the only failing item is always selected
    assert pick(None, []) is None


def test_a_regression_still_overrides_the_work_item_scope(rotating, tmp_path):
    from llmstack.three_loop.reference import config as project_config
    from llmstack.three_loop.reference import spec
    cfg = project_config.load(rotating())
    ms = spec.load(cfg)[0]
    rows = [{"id": "AC-1.2", "milestone": "M1", "regression": True}, {"id": "AC-1.3", "milestone": "M1", "regression": False}]
    assert prompts.select_work_item(cfg, ms, ["M1"], rows, {"item-2": 9}) is None


def test_rotation_option_must_be_boolean(rotating, tmp_path):
    config = rotating(rotate=False)
    raw = json.loads(config.read_text())
    raw["agent"]["rotate_work_items"] = "yes"
    config.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="rotate_work_items must be a Boolean"):
        go(config, tmp_path, Executor(set()))


def test_noop_and_stagnation_limits_grow_to_the_number_of_failing_items_so_each_one_gets_a_try(rotating, tmp_path):
    executor = Executor(fixable=set())
    config = rotating(noop_limit=2, repeat_limit=2, plateau_limit=20)
    result = go(config, tmp_path, executor)
    # four failing items and noop_limit 2: the stage escalates only after all four were attempted
    assert result["reason"] == "M1:turn_budget_no_edits" and executor.targets == ["item-1", "item-2", "item-3", "item-4"]


def test_without_rotation_the_noop_limit_is_unchanged(rotating, tmp_path):
    executor = Executor(fixable=set())
    result = go(rotating(rotate=False, noop_limit=2), tmp_path, executor)
    assert result["reason"] == "M1:turn_budget_no_edits" and len(executor.targets) == 2


def test_repeated_identical_failures_also_wait_for_every_failing_item(rotating, tmp_path):
    class Editing(Executor):
        def run(self, role, prompt, workspace, out, timeout_s=None):
            self.targets.append(re.search(r"Bounded work item: (item-\d)", prompt).group(1))
            (workspace / "noise.txt").write_text("x" * len(self.targets))  # edits, but never a criterion
            return make_result(ok=True, stop="success", turns=7)

    executor = Editing(set())
    result = go(rotating(noop_limit=20, repeat_limit=2, plateau_limit=20, strategy_switches=0), tmp_path, executor)
    assert result["reason"] == "M1:stagnation" and executor.targets == ["item-1", "item-2", "item-3", "item-4"]
