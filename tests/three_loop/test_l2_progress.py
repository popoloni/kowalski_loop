"""C5: L2 honours progress.repeat_limit / strategy_switches and tells no-op truncated attempts from failed edits."""
import json

import pytest

from tests.three_loop.test_engine import (  # noqa: F401  (fixtures are imported for pytest)
    LIMITS, Executor, FiveCriterionVerifier, checkpoint_project, make_result, project, run)


def set_progress(project, **values):
    raw = json.loads(project.read_text())
    raw["progress"] = values
    project.write_text(json.dumps(raw))


class HandoffExecutor:
    """Each scripted step is 'noop' (a turn-capped attempt that saved nothing) or a new score.txt content."""

    def __init__(self, steps, tool_uses=()):
        self.steps, self.calls, self.tool_uses = list(steps), [], tool_uses

    def run(self, role, prompt, workspace, out, timeout_s=None):
        step = self.steps.pop(0)
        self.calls.append({"role": role, "prompt": prompt})
        if self.tool_uses:
            lines = [json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "ASSISTANT SECRET TEXT"}] + [
                {"type": "tool_use", "name": name, "input": {"file_path": f"/w/{name}.js"}} for name in self.tool_uses]}})]
            (out / "transcript.jsonl").write_text("\n".join(lines))
        if step == "noop":
            return make_result(ok=True, stop="bounded_handoff", summary="L1 reached its turn cap", turns=21,
                               client_stop="error_max_turns", client_terminal_reason="max_turns")
        (workspace / "score.txt").write_text(str(step))
        return make_result(ok=True, stop="success", turns=7)


def test_repeat_limit_from_config_is_honoured(checkpoint_project, tmp_path):
    set_progress(checkpoint_project, plateau_limit=6, repeat_limit=3)
    executor = Executor(("04", "004", "0004", 5))
    result = run(checkpoint_project, tmp_path, executor, FiveCriterionVerifier())
    assert result["status"] == "completed"
    assert [call["role"] for call in executor.calls] == ["build", "build", "build", "repair"]
    assert result["milestones"]["M1"]["switches"] == 1


def test_strategy_switches_zero_disables_the_switch(checkpoint_project, tmp_path):
    set_progress(checkpoint_project, plateau_limit=6, repeat_limit=2, strategy_switches=0)
    executor = Executor(("04", "004", "0004", 5))
    result = run(checkpoint_project, tmp_path, executor, FiveCriterionVerifier())
    step = result["milestones"]["M1"]
    assert result["status"] == "escalated" and result["reason"] == "M1:stagnation"
    assert step["switches"] == 0 and step["attempts"] == 2
    assert [call["role"] for call in executor.calls] == ["build", "build"]


def test_default_progress_policy_keeps_the_2_12_behaviour(checkpoint_project, tmp_path):
    executor = Executor(("04", "004", "0004", 5))
    result = run(checkpoint_project, tmp_path, executor, FiveCriterionVerifier())
    assert [call["role"] for call in executor.calls] == ["build", "build", "repair"]
    assert result["reason"] == "M1:stagnation"


def test_noop_truncated_attempts_escalate_with_their_own_reason_and_never_switch(checkpoint_project, tmp_path):
    executor = HandoffExecutor(["noop", "noop", "noop"])
    result = run(checkpoint_project, tmp_path, executor, FiveCriterionVerifier())
    step = result["milestones"]["M1"]
    assert result["status"] == "escalated" and result["reason"] == "M1:turn_budget_no_edits"
    assert step["switches"] == 0 and step["noop_count"] == 2
    assert [call["role"] for call in executor.calls] == ["build", "build"]
    assert step["repeat_count"] == 0 and step["plateau"] == 0
    assert [row["workspace_changed"] for row in step["history"]] == [False, False]
    assert [row["stop"] for row in step["history"]] == ["bounded_handoff"] * 2


def test_noop_limit_is_configurable(checkpoint_project, tmp_path):
    set_progress(checkpoint_project, plateau_limit=6, noop_limit=3)
    executor = HandoffExecutor(["noop", "noop", "noop", "noop"])
    result = run(checkpoint_project, tmp_path, executor, FiveCriterionVerifier())
    assert result["reason"] == "M1:turn_budget_no_edits" and result["milestones"]["M1"]["attempts"] == 3


def test_a_real_edit_resets_the_consecutive_noop_count(checkpoint_project, tmp_path):
    set_progress(checkpoint_project, plateau_limit=6, repeat_limit=6)
    executor = HandoffExecutor(["noop", "04", "noop", 5])
    result = run(checkpoint_project, tmp_path, executor, FiveCriterionVerifier())
    step = result["milestones"]["M1"]
    assert result["status"] == "completed", result["reason"]
    assert [row["workspace_changed"] for row in step["history"]] == [False, True, False, True]
    assert step["noop_count"] == 0


def test_history_records_stop_turns_workspace_change_and_write_counts(checkpoint_project, tmp_path):
    executor = HandoffExecutor(["noop", 5], tool_uses=("Read", "Write", "Edit", "Write", "Grep"))
    result = run(checkpoint_project, tmp_path, executor, FiveCriterionVerifier())
    first, second = result["milestones"]["M1"]["history"]
    assert (first["stop"], first["turns"], first["workspace_changed"], first["writes"]) == ("bounded_handoff", 21, False, 3)
    assert (second["stop"], second["turns"], second["workspace_changed"], second["writes"]) == ("success", 7, True, 3)


def test_attempts_without_a_transcript_record_zero_writes(checkpoint_project, tmp_path):
    result = run(checkpoint_project, tmp_path, Executor(("04", 5)), FiveCriterionVerifier())
    assert [row["writes"] for row in result["milestones"]["M1"]["history"]] == [0, 0]


@pytest.mark.parametrize("progress,message", [
    ({"repeat_limit": 0}, "repeat_limit must be a positive integer"),
    ({"repeat_limit": True}, "repeat_limit must be a positive integer"),
    ({"strategy_switches": -1}, "strategy_switches must be a nonnegative integer"),
    ({"strategy_switches": 1.5}, "strategy_switches must be a nonnegative integer"),
    ({"noop_limit": 0}, "noop_limit must be a positive integer"),
    ({"noop_limit": "2"}, "noop_limit must be a positive integer")])
def test_invalid_progress_limits_fail_before_run_creation(checkpoint_project, tmp_path, progress, message):
    set_progress(checkpoint_project, plateau_limit=2, **progress)
    with pytest.raises(ValueError, match=message):
        run(checkpoint_project, tmp_path, Executor(()), FiveCriterionVerifier())
    assert not (tmp_path / "run").exists()
