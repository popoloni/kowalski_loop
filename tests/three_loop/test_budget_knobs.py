"""C6: max_turns 12..60 and read_lines as frozen, visible plan knobs."""
import copy
import json

import pytest

from llmstack.m4.common import LocalError
from llmstack.managed_config import default_config, normalize
from llmstack.tools import run_three_loop_validation as runner
from tests.three_loop.test_validation_runner import make_prepared, offline  # noqa: F401  (autouse fixture)


def with_turns(plan_models, turns):
    for model in plan_models:
        model["config"]["claude"]["max_turns"] = turns


@pytest.mark.parametrize("turns", [12, 20, 21, 48, 60])
def test_plan_accepts_any_shared_turn_limit_from_12_to_60(tmp_path, monkeypatch, turns):
    worker, plan, _ = make_prepared(tmp_path / "base", monkeypatch)
    plan = copy.deepcopy(plan)
    with_turns(plan["models"], turns)
    runner.validate_plan({**plan, "root": plan["root"]})


@pytest.mark.parametrize("turns", [11, 61, 100, True, 20.0])
def test_plan_rejects_turn_limits_outside_the_range(tmp_path, monkeypatch, turns):
    worker, plan, _ = make_prepared(tmp_path / "base", monkeypatch)
    plan = copy.deepcopy(plan)
    with_turns(plan["models"], turns)
    with pytest.raises(LocalError, match="turn limit"):
        runner.validate_plan(plan)


def test_the_turn_limit_must_still_be_one_value_shared_by_all_models(tmp_path, monkeypatch):
    worker, plan, _ = make_prepared(tmp_path / "base", monkeypatch)
    plan = copy.deepcopy(plan)
    plan["models"][0]["config"]["claude"]["max_turns"] = 30
    plan["models"][1]["config"]["claude"]["max_turns"] = 40
    with pytest.raises(LocalError, match="turn limit"):
        runner.validate_plan(plan)


def test_the_common_configuration_accepts_up_to_60_turns_and_no_more(tmp_path):
    cfg = default_config()
    cfg["claude"]["max_turns"] = 60
    normalize(cfg, tmp_path / "llmstack_config.json")
    cfg = default_config()
    cfg["claude"]["max_turns"] = 61
    with pytest.raises(Exception, match="max_turns"):
        normalize(cfg, tmp_path / "llmstack_config.json")


def test_read_lines_defaults_to_40_in_the_appended_rule(tmp_path, monkeypatch):
    worker, _, _ = make_prepared(tmp_path, monkeypatch)
    model = next(m for m in worker.plan["models"] if m["label"] == "qwen4")
    rules = runner.load(worker.setup(model, "M1")[3] / "threeloop.json")["agent"]["rules"]
    assert any("Read ranges of at most 40 lines" in rule for rule in rules)


def test_read_lines_replaces_every_40_line_rule_and_is_frozen_with_the_fixture(tmp_path, monkeypatch):
    worker, _, _ = make_prepared(tmp_path, monkeypatch, read_lines=120)
    model = next(m for m in worker.plan["models"] if m["label"] == "qwen4")
    name, work, controller, fixture, host, frozen = worker.setup(model, "M1")
    rules = runner.load(fixture / "threeloop.json")["agent"]["rules"]
    text = "\n".join(rules)
    assert "at most 120 lines" in text and "at most 40 lines" not in text
    assert "threeloop.json" in frozen["fixture"] and frozen["fixture"]["threeloop.json"] == runner.sha(fixture / "threeloop.json")


@pytest.mark.parametrize("value", [0, 9, 401, "40", True, 40.5])
def test_read_lines_must_be_an_integer_in_range(tmp_path, monkeypatch, value):
    with pytest.raises(LocalError, match="read_lines"):
        make_prepared(tmp_path, monkeypatch, read_lines=value)


def test_result_json_records_both_budget_knobs(tmp_path, monkeypatch):
    worker, _, _ = make_prepared(tmp_path, monkeypatch, read_lines=80)
    monkeypatch.setattr(worker, "run_job", lambda *a, **k: {"status": "failed", "stage": "Wordfreq", "work": "/x"})
    worker.run()
    saved = json.loads((worker.batch / "result.json").read_text())
    assert saved["settings"] == {"max_turns": 12, "read_lines": 80, "context_tokens": 49152}
    assert saved["controller_revision"] == "2.19-exploration"


# ---- engine options carried by the plan -------------------------------------------------------------------------

def test_engine_options_are_written_into_the_frozen_project_config(tmp_path, monkeypatch):
    options = {"attempt_digest": True, "symbol_index": True, "learn_from_failures": True, "noop_limit": 3, "recheck_seed": False,
               "rotate_work_items": True, "tool_aware_lessons": True, "embed_workspace": True, "embed_workspace_max_chars": 60000,
               "explore_after": 2}
    worker, _, _ = make_prepared(tmp_path, monkeypatch, engine_options=options)
    model = next(m for m in worker.plan["models"] if m["label"] == "qwen4")
    project = runner.load(worker.setup(model, "M1")[3] / "threeloop.json")
    assert project["agent"]["attempt_digest"] is True and project["agent"]["symbol_index"] is True
    assert project["memory"]["learn_from_failures"] is True and project["memory"]["recheck_seed"] is False
    assert project["progress"]["noop_limit"] == 3
    assert project["agent"]["rotate_work_items"] is True and project["memory"]["tool_aware_lessons"] is True
    assert project["agent"]["embed_workspace"] is True and project["agent"]["embed_workspace_max_chars"] == 60000
    assert project["progress"]["explore_after"] == 2


def test_without_engine_options_the_project_config_has_no_new_keys(tmp_path, monkeypatch):
    worker, _, _ = make_prepared(tmp_path, monkeypatch)
    model = next(m for m in worker.plan["models"] if m["label"] == "qwen4")
    project = runner.load(worker.setup(model, "M1")[3] / "threeloop.json")
    for key in ("attempt_digest", "symbol_index", "rotate_work_items", "embed_workspace", "embed_workspace_max_chars"):
        assert key not in project["agent"]
    assert not {"learn_from_failures", "recheck_seed", "seed_store", "tool_aware_lessons"} & set(project["memory"])
    assert "noop_limit" not in project["progress"] and "explore_after" not in project["progress"]


@pytest.mark.parametrize("options", [{"unknown": True}, {"noop_limit": 0}, {"attempt_digest": "yes"}, ["attempt_digest"],
                                     {"rotate_work_items": 1}, {"tool_aware_lessons": "on"}, {"explore_after": 1}, {"explore_after": 0}])
def test_invalid_engine_options_are_refused(tmp_path, monkeypatch, options):
    with pytest.raises(LocalError, match="engine_options"):
        make_prepared(tmp_path, monkeypatch, engine_options=options)
