"""C2: learn from failed stages without changing their status, reason, log or acceptance evidence."""
import json
from pathlib import Path

import pytest

from llmstack.m4.common import LocalError
from tests.three_loop import test_memory
from tests.three_loop.test_engine import Executor, make_result, mock_memory, project, run  # noqa: F401
from tests.three_loop.test_memory import Executor as MemoryExecutor, checked, dream, invoke, role_data, setup  # noqa: F401


def configure(project, **memory):
    raw = json.loads(project.read_text())
    raw["memory"].update(enabled=True, **memory)
    project.write_text(json.dumps(raw))


def accepting_learner(calls):
    def learner(cfg, run_dir, milestone, attempts, current_store, call, **kwargs):
        calls.append({"milestone": milestone["id"], "attempts": attempts, "kwargs": kwargs})
        store = Path(run_dir) / "memory" / f"mem_failure_{len(calls)}"
        store.mkdir(parents=True)
        (store / "lessons.md").write_text("Observation: the same page error recurred in every attempt.\n")
        return {"status": "accepted", "candidate_store": str(store), "audit_path": str(store.parent / "a.json"),
                "audit_sha256": "0" * 64, "reason": "full_spec_check_passed"}
    return learner


def test_an_escalated_stage_with_failure_learning_keeps_status_reason_and_log(project, tmp_path, monkeypatch):
    configure(project, learn_from_failures=True)
    calls = []
    mock_memory(monkeypatch, accepting_learner(calls))
    result = run(project, tmp_path, Executor((-1, -2, -3, -4)))
    assert result["status"] == "escalated" and result["reason"] == "M1:stagnation"
    assert result["memory"]["log"] == [] and result["memory"]["store"] is None
    record = result["memory"]["failure_learning"]
    assert record["status"] == "accepted" and record["milestone"] == "M1"
    assert record["candidate_store"].endswith("mem_failure_1") and len(record["store_sha"]) == 64
    assert len(calls) == 1 and calls[0]["kwargs"] == {"outcome": "failed"} and len(calls[0]["attempts"]) == 3


def test_failure_learning_is_off_by_default(project, tmp_path, monkeypatch):
    configure(project)
    calls = []
    mock_memory(monkeypatch, accepting_learner(calls))
    result = run(project, tmp_path, Executor((-1, -2, -3, -4)))
    assert not calls and "failure_learning" not in result["memory"]


def test_accepted_milestones_still_use_the_normal_learning_path(project, tmp_path, monkeypatch):
    configure(project, learn_from_failures=True)
    calls = []
    mock_memory(monkeypatch, accepting_learner(calls))
    result = run(project, tmp_path, Executor((1, 2)))
    assert result["status"] == "completed" and "failure_learning" not in result["memory"]
    assert all(call["kwargs"] == {} for call in calls)


def test_a_failed_learning_call_records_the_failure_and_keeps_the_escalation(project, tmp_path, monkeypatch):
    configure(project, learn_from_failures=True)

    def learner(*args, **kwargs):
        raise LocalError("Learning role was rejected.", 422)

    mock_memory(monkeypatch, learner)
    result = run(project, tmp_path, Executor((-1, -2, -3, -4)))
    assert result["status"] == "escalated" and result["reason"] == "M1:stagnation"
    assert result["memory"]["failure_learning"]["status"] == "failed"


def test_uncertain_native_state_during_failure_learning_still_stops_the_run(project, tmp_path, monkeypatch):
    configure(project, learn_from_failures=True)

    def learner(*args, **kwargs):
        raise LocalError("Native request status is uncertain.", 503)

    mock_memory(monkeypatch, learner)
    result = run(project, tmp_path, Executor((-1, -2, -3, -4)))
    assert result["status"] == "uncertain"


def test_infrastructure_style_escalations_do_not_trigger_learning(project, tmp_path, monkeypatch):
    configure(project, learn_from_failures=True)
    calls = []
    mock_memory(monkeypatch, accepting_learner(calls))

    class Failing(Executor):
        def run(self, *args, **kwargs):
            return make_result(ok=False, stop="request_rejected")

    result = run(project, tmp_path, Failing())
    assert result["reason"].startswith("M1:executor_failed") and not calls


def test_failure_learning_is_not_repeated_on_resume(project, tmp_path, monkeypatch):
    configure(project, learn_from_failures=True)
    calls = []
    mock_memory(monkeypatch, accepting_learner(calls))
    run(project, tmp_path, Executor((-1, -2, -3, -4)))
    run(project, tmp_path, Executor(()))
    assert len(calls) == 1


# ---- the failed-outcome wording of the dream prompt ---------------------------------------------------------------

def test_failed_outcome_dream_prompt_asks_for_unverified_observations_only(setup):
    executor = MemoryExecutor(dream(), checked())
    result = memory_learn(setup, executor, outcome="failed")
    assert result["status"] == "accepted"
    prompt = executor.calls[0]["prompt"]
    assert "did NOT reach acceptance" in prompt and "not confirmed fixes" in prompt
    assert "Use the accepted milestone" not in prompt
    # the full-spec check and everything after it are the ordinary gates
    assert [call["role"] for call in executor.calls] == ["dream", "check"]


def test_accepted_outcome_dream_prompt_is_unchanged(setup):
    executor = MemoryExecutor(dream(), checked())
    memory_learn(setup, executor)
    prompt = executor.calls[0]["prompt"]
    assert "Use the accepted milestone, attempt evidence, verifier outcomes and full specification." in prompt
    assert "did NOT reach acceptance" not in prompt


def memory_learn(setup, executor, **kwargs):
    from llmstack.three_loop import memory
    cfg, run_dir, milestone, history, old = setup
    return memory.learn(cfg, run_dir, milestone, history, old, executor, **kwargs)


# ---- 2.15: lessons hygiene -------------------------------------------------------------------------------------------

from tests.three_loop.test_l2_progress import HandoffExecutor  # noqa: E402


def test_failure_learning_is_skipped_when_no_attempt_changed_anything(project, tmp_path, monkeypatch):
    configure(project, learn_from_failures=True)
    raw = json.loads(project.read_text())
    raw["progress"] = {"plateau_limit": 6, "noop_limit": 2}
    project.write_text(json.dumps(raw))
    calls = []
    mock_memory(monkeypatch, accepting_learner(calls))
    result = run(project, tmp_path, HandoffExecutor(["noop", "noop", "noop"]))
    assert result["reason"] == "M1:turn_budget_no_edits" and not calls
    assert result["memory"]["failure_learning"]["status"] == "skipped"
    assert result["memory"]["failure_learning"]["reason"] == "no_edits_observed"


def test_failure_learning_still_runs_when_any_attempt_edited_the_workspace(project, tmp_path, monkeypatch):
    configure(project, learn_from_failures=True)
    raw = json.loads(project.read_text())
    raw["progress"] = {"plateau_limit": 6, "noop_limit": 2, "repeat_limit": 6}
    project.write_text(json.dumps(raw))
    calls = []
    mock_memory(monkeypatch, accepting_learner(calls))
    result = run(project, tmp_path, HandoffExecutor(["noop", "-1", "noop", "noop"]))
    assert len(calls) == 1 and result["memory"]["failure_learning"]["status"] == "accepted"


def tool_cfg(setup, tools, **memory):
    cfg = setup[0]
    cfg.raw["agent"]["tools"] = tools
    cfg.raw["memory"].update(memory)
    return cfg


def test_tool_aware_dream_prompt_names_the_tools_and_forbids_running_things(setup):
    tool_cfg(setup, "Read,Write,Edit,Glob,Grep", tool_aware_lessons=True)
    executor = MemoryExecutor(dream(), checked())
    memory_learn(setup, executor)
    prompt = executor.calls[0]["prompt"]
    assert "Read, Write, Edit, Glob, Grep" in prompt and "cannot run programs" in prompt
    assert "turn limits" in prompt


def test_tool_aware_dream_prompt_does_not_forbid_shell_use_when_bash_is_available(setup):
    tool_cfg(setup, "Read,Write,Edit,Glob,Grep,Bash", tool_aware_lessons=True)
    executor = MemoryExecutor(dream(), checked())
    memory_learn(setup, executor)
    prompt = executor.calls[0]["prompt"]
    assert "cannot run programs" not in prompt and "turn limits" in prompt


def test_the_dream_prompt_is_unchanged_without_the_option(setup):
    plain = MemoryExecutor(dream(), checked())
    memory_learn(setup, plain)
    cfg = tool_cfg(setup, "Read,Write,Edit,Glob,Grep", tool_aware_lessons=False)
    off = MemoryExecutor(dream(), checked())
    memory_learn(setup, off)
    assert "turn limits" not in plain.calls[0]["prompt"] and "turn limits" not in off.calls[0]["prompt"]


def test_tool_aware_option_must_be_boolean(project, tmp_path):
    configure(project, tool_aware_lessons="yes")
    with pytest.raises(ValueError, match="tool_aware_lessons must be a Boolean"):
        run(project, tmp_path, Executor(()))
