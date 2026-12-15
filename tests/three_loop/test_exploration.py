"""2.19: a stalled milestone may move its checkpoint to a candidate that trades vacuous passes for real progress."""
import json

import pytest

from llmstack.three_loop.reference import config as project_config
from tests.three_loop.test_engine import LIMITS, make_result, run  # noqa: F401

ONE = ("## M1 — Everything\n" + "".join(f"- **AC-1.{n}** Thing {n}.\n" for n in range(1, 7)))
TWO = ("## M1 — Base\n- **AC-1.1** Base thing.\n\n## M2 — More\n" + "".join(f"- **AC-2.{n}** Thing {n}.\n" for n in range(1, 5)))


def make_project(tmp_path, spec, seed_text, **progress):
    base = tmp_path / "project"
    base.mkdir(exist_ok=True)
    (base / "seed").mkdir(exist_ok=True)
    (base / "seed/state.txt").write_text(seed_text)
    (base / "tests").mkdir(exist_ok=True)
    (base / "tests/frozen.txt").write_text("trusted")
    (base / "SPEC.md").write_text(spec)
    config = base / "threeloop.json"
    config.write_text(json.dumps({"project": "explore", "spec": "SPEC.md", "seed": "seed", "verify": {"tests": "tests"},
                                  "memory": {"enabled": False},
                                  "progress": {"plateau_limit": 20, "repeat_limit": 20, "noop_limit": 20, **progress},
                                  "budget": {"total_usd": 5.0, "max_attempts_per_milestone": 8}}))
    return config


class Table:
    """The verdicts are a lookup on the content of state.txt: {content: ids that pass}."""

    def __init__(self, table, ids):
        self.table, self.ids = table, ids

    def __call__(self, cfg, workspace, scope, out):
        passing = self.table.get((workspace / "state.txt").read_text(), set())
        rows = [{"id": i, "milestone": "M" + i[3], "pass": i in passing, "status": "pass" if i in passing else "failure",
                 "message": f"{i} is wrong", "details": "", "cls": "rules"}
                for i in self.ids if scope is None or "M" + i[3] in scope]
        return {"results": rows, "summary": {"passed": sum(r["pass"] for r in rows), "total": len(rows)}}


class Script:
    """Writes the next content for the current workspace; `plan` maps the content found to the content to write."""

    def __init__(self, plan, default="b", ok=True):
        self.plan, self.default, self.ok, self.seen = plan, default, ok, []

    def run(self, role, prompt, workspace, out, timeout_s=None):
        path = workspace / "state.txt"
        before = path.read_text()
        self.seen.append(before)
        content = self.plan.get(before, self.default)
        if isinstance(content, list):   # a different answer on each visit of the same content; the last one repeats
            content = content.pop(0) if len(content) > 1 else content[0]
        path.write_text(content)
        ok = self.ok.pop(0) if isinstance(self.ok, list) else self.ok
        return make_result(ok=ok, stop="success" if ok else "error_max_turns", turns=10)


def ids(prefix, n):
    return {f"AC-{prefix}.{k}" for k in range(1, n + 1)}


# The vacuous-pass situation of the Qwen3.6 M3 run: at the start AC-1.5 and AC-1.6 pass only because nothing is wired.
SIX = [f"AC-1.{n}" for n in range(1, 7)]
ALL = set(SIX)
VACUOUS = {"": {"AC-1.5", "AC-1.6"},
           "a": {"AC-1.1"},                              # gains 1, loses 2: a bad trade
           "b": {"AC-1.1", "AC-1.2", "AC-1.3"},          # gains 3, loses 2: a good trade (3 > 2)
           "bc": ALL,                                    # the real fix on top of b
           "d": {"AC-1.1", "AC-1.2"}}                    # gains 2, loses 2: an equal trade


def go(tmp_path, table, plan, *, explore_after=None, spec=ONE, seed="", every=SIX, default="b", ok=True, limits=None):
    extra = {} if explore_after is None else {"explore_after": explore_after}
    config = make_project(tmp_path, spec, seed, **extra)
    executor = Script(plan, default, ok)
    result = run(config, tmp_path, executor, Table(table, every), limits={**LIMITS, "max_attempts": 8, **(limits or {})})
    return result, executor


def test_without_the_option_a_trade_is_rejected_every_time_exactly_as_before(tmp_path):
    result, executor = go(tmp_path, VACUOUS, {"b": "bc"})
    step = result["milestones"]["M1"]
    assert result["status"] == "escalated" and step["best_passed"] == 2 and executor.seen == [""] * 8
    assert "explorations" not in step and not any("explored" in h for h in step["history"])


def test_with_the_option_a_candidate_that_gains_more_than_it_loses_becomes_the_base_after_two_stalled_attempts(tmp_path):
    result, executor = go(tmp_path, VACUOUS, {"": ["a", "b"], "b": "bc"}, explore_after=2)
    step = result["milestones"]["M1"]
    # attempt 1 writes "a" (gains 1, loses 2: rejected); attempt 2 writes "b" (gains 3, loses 2: explored); attempt 3 builds on it
    assert executor.seen == ["", "", "b"] and result["status"] == "completed"
    assert [h["passed"] for h in step["history"]] == [1, 3, 6]
    assert step["history"][1]["explored"] is True and "explored" not in step["history"][0]
    assert step["explorations"] == [{"attempt": 2, "gained": ["AC-1.1", "AC-1.2", "AC-1.3"], "lost": ["AC-1.5", "AC-1.6"], "passed": 3,
                                     "from_passed": 2}]
    assert step["status"] == "accepted" and step["reason"] == "all_tests_passed"


def test_it_waits_for_the_configured_number_of_stalled_attempts(tmp_path):
    result, executor = go(tmp_path, VACUOUS, {"": "b", "b": "bc"}, explore_after=3)
    step = result["milestones"]["M1"]
    # "b" would qualify by size every time; it is only taken on the third stalled attempt
    assert executor.seen == ["", "", "", "b"] and [h.get("explored", False) for h in step["history"][:4]] == [False, False, True, False]
    assert step["explorations"][0]["attempt"] == 3


def test_an_equal_trade_qualifies(tmp_path):
    result, executor = go(tmp_path, VACUOUS, {"": "d", "d": "bc"}, explore_after=2)
    # "d" gains 2, loses 2 (score unchanged at 2): the first attempt is not stalled enough, the second one repeats it
    step = result["milestones"]["M1"]
    assert step["explorations"][0]["attempt"] == 2 and step["explorations"][0]["passed"] == step["explorations"][0]["from_passed"] == 2


def test_a_trade_that_loses_more_than_it_gains_is_never_taken(tmp_path):
    result, _ = go(tmp_path, VACUOUS, {}, explore_after=2, default="a")
    step = result["milestones"]["M1"]
    assert step["best_passed"] == 2 and "explorations" not in step and result["status"] == "escalated"


def test_a_candidate_that_loses_a_criterion_of_an_earlier_milestone_is_never_taken(tmp_path):
    every = ["AC-1.1", *[f"AC-2.{n}" for n in range(1, 5)]]
    table = {"": {"AC-1.1", "AC-2.4"},
             "b": {"AC-2.1", "AC-2.2"}}                   # gains 2, loses AC-2.4 and the earlier milestone's AC-1.1
    result, _ = go(tmp_path, table, {}, explore_after=2, spec=TWO, seed="", every=every, default="b")
    step = result["milestones"]["M2"]
    assert "explorations" not in step and step["best_passed"] == 2   # M1 + AC-2.4 at the start


def test_only_one_exploration_is_allowed_per_milestone(tmp_path):
    table = {**VACUOUS, "e": {"AC-1.1", "AC-1.2", "AC-1.4", "AC-1.5"}}   # from b: gains 4 and 5, loses 3 (a second trade)
    result, executor = go(tmp_path, table, {"": "b", "b": "e", "e": "e"}, explore_after=2)
    step = result["milestones"]["M1"]
    assert len(step["explorations"]) == 1 and step["explorations"][0]["attempt"] == 2 and step["best_passed"] == 3
    assert [h.get("explored", False) for h in step["history"][:4]] == [False, True, False, False]


def test_an_executor_failure_never_moves_the_base(tmp_path):
    # the second attempt would qualify, but its executor did not finish cleanly
    result, _ = go(tmp_path, VACUOUS, {"": ["a", "b"]}, explore_after=2, ok=[True, False])
    step = result["milestones"]["M1"]
    assert "explorations" not in step and step["best_passed"] == 2 and step["reason"].startswith("executor_failed")
    assert not any("explored" in h for h in step["history"])


def test_exploring_resets_the_stall_counters(tmp_path):
    # attempts: "a" (rejected), "b" (explored: the counter restarts), "b" again (no change). Without the reset the plateau would be 3.
    result, _ = go(tmp_path, VACUOUS, {"": ["a", "b"], "b": "b"}, explore_after=2, limits={"max_attempts": 3})
    step = result["milestones"]["M1"]
    assert step["history"][1]["explored"] is True and step["plateau"] == 1


@pytest.mark.parametrize("value", [0, 1, -3, True, "2", 1.5])
def test_explore_after_must_be_an_integer_of_at_least_two(tmp_path, value):
    config = make_project(tmp_path, ONE, "", explore_after=value)
    with pytest.raises(ValueError, match="explore_after"):
        project_config.load(config)


def test_the_key_is_optional_and_absent_by_default(tmp_path):
    config = project_config.load(make_project(tmp_path, ONE, ""))
    assert "explore_after" not in config["progress"]
