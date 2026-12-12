"""Task changes survive WIP; only owned progress can use already_done."""
import json
from pathlib import Path
import shlex
import subprocess
import sys
from types import SimpleNamespace

import pytest

from llmstack.core.git_ckpt import GitManager
from llmstack.core.supervisor import Supervisor


class LocalGit(GitManager):
    def git(self, *args):
        return subprocess.run(
            ["git", "-c", "user.name=Task Baseline Test",
             "-c", "user.email=baseline@localhost", *args],
            cwd=self.dev_root, capture_output=True, text=True,
        )


class Services:
    active_model_name = "fixture"

    def __init__(self):
        self.backend = SimpleNamespace(health_url=lambda: "http://127.0.0.1:1/health",
                                       model_target=lambda: "fixture")

    def warm_up_cache(self):
        pass

    def is_healthy(self):
        return True

    def should_stop(self):
        return False

    def restart(self):
        pass

    def stop(self):
        pass


def setup_task(tmp_path, *, policy=None, verifier=True):
    workspace = tmp_path / "game"
    workspace.mkdir()
    (workspace / "game.txt").write_text("broken\n")
    (workspace / "README.md").write_text("original\n")
    verification_log = tmp_path / "verification.log"
    script = tmp_path / "verify_candidate.py"
    script.write_text(
        "from pathlib import Path\n"
        f"with Path({str(verification_log)!r}).open('a') as log: log.write('checked\\n')\n"
        "assert Path('game.txt').read_text() == 'fixed\\n'\n"
    )
    task = {"id": "repair", "status": "pending", "file": "game.txt",
            "prompt": "Repair the fixture without changing documentation.",
            "require_change": True,
            "loop_strategy": {"risk_policy": policy or {"max_changed_files": 1},
                              "budget": {"max_attempts": 2}}}
    if verifier:
        task["verify"] = shlex.quote(sys.executable) + " " + shlex.quote(str(script))
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"tasks": [task]}))
    config = {"plan_file": str(plan), "loop_mode": "plan", "max_retries": 2,
              "max_resumes": 1, "allow_already_done_if_verified": False,
              "require_change": True, "wiring_check": False, "review_enabled": False,
              "runlog_file": str(tmp_path / "runlog.jsonl")}
    return workspace, plan, config, verification_log


def run_with_agent(workspace, config, actions, monkeypatch):
    calls = []

    class Agent:
        direct_url = "http://127.0.0.1:1/v1/chat/completions"
        model_target = "fixture"

        def __init__(self, config, dev_root, **kwargs):
            self.root = Path(dev_root)

        def choose_executor(self, task):
            return "agent"

        def syntax_ok(self, task):
            return True

        def execute_task(self, task, attempt=1, resuming=False):
            index = len(calls)
            calls.append({"attempt": attempt, "resuming": resuming})
            changes, outcome = actions[min(index, len(actions)-1)]
            for path, content in changes.items():
                (self.root / path).write_text(content)
            return outcome

    monkeypatch.setattr("llmstack.modes.plan_mode.time.sleep", lambda _: None)
    supervisor = Supervisor(config, str(workspace), Services(),
                            executor_factory=Agent, git_factory=LocalGit)
    return supervisor.run(), supervisor, calls


def test_owned_wip_can_finish_without_another_edit_but_runs_external_verifier(tmp_path, monkeypatch):
    workspace, plan, cfg, log = setup_task(tmp_path)
    success, supervisor, calls = run_with_agent(workspace, cfg, [
        ({"game.txt": "fixed\n"}, "AGENT_ERROR"), ({}, "ALREADY_DONE"),
    ], monkeypatch)
    assert success is True
    assert calls == [{"attempt": 1, "resuming": False}, {"attempt": 2, "resuming": True}]
    assert (workspace / "game.txt").read_text() == "fixed\n"
    assert log.read_text() == "checked\n"
    assert json.loads(plan.read_text())["tasks"][0]["status"] == "completed"
    assert supervisor.git.git("log", "-1", "--format=%s").stdout.strip().endswith("already-done-verified")
    assert supervisor.git.changed_files() == set()
    assert cfg["allow_already_done_if_verified"] is False


def test_owned_wip_survives_a_separate_supervisor_invocation(tmp_path, monkeypatch):
    workspace, plan, cfg, log = setup_task(tmp_path)
    cfg.update(max_retries=1, max_resumes=0)
    success, first, _ = run_with_agent(workspace, cfg, [
        ({"game.txt": "fixed\n"}, "AGENT_ERROR"),
    ], monkeypatch)
    assert success is False
    assert not log.exists()
    assert "Kowalski-Task-Baseline:" in first.git.git("show", "-s", "--format=%B", "HEAD").stdout
    assert json.loads(plan.read_text())["tasks"][0]["status"] == "pending"
    success, second, calls = run_with_agent(workspace, cfg, [({}, "ALREADY_DONE")], monkeypatch)
    assert success is True
    assert len(calls) == 1
    assert log.read_text() == "checked\n"
    assert "WIP" not in second.git.git("show", "-s", "--format=%B", "HEAD").stdout


def test_unowned_already_done_is_still_rejected_even_when_content_is_correct(tmp_path, monkeypatch):
    workspace, plan, cfg, log = setup_task(tmp_path)
    (workspace / "game.txt").write_text("fixed\n")
    cfg.update(max_retries=1, max_resumes=0)
    success, _, _ = run_with_agent(workspace, cfg, [({}, "ALREADY_DONE")], monkeypatch)
    assert success is False
    assert not log.exists()
    assert json.loads(plan.read_text())["tasks"][0]["status"] == "pending"


def test_owned_wip_does_not_waive_a_failing_external_verifier(tmp_path, monkeypatch):
    workspace, plan, cfg, log = setup_task(tmp_path)
    success, supervisor, _ = run_with_agent(workspace, cfg, [
        ({"game.txt": "still wrong\n"}, "AGENT_ERROR"), ({}, "ALREADY_DONE"),
    ], monkeypatch)
    assert success is False
    assert log.read_text() == "checked\n"
    assert json.loads(plan.read_text())["tasks"][0]["status"] == "pending"
    assert "already-done-verified" not in supervisor.git.git("log", "--format=%s").stdout


@pytest.mark.parametrize("policy", [{"max_changed_files": 1}, {"denylist": ["README.md"]}])
def test_risk_policy_sees_all_files_across_wip_and_rolls_back_extra_edit(tmp_path, monkeypatch, policy):
    workspace, plan, cfg, log = setup_task(tmp_path, policy=policy)
    success, supervisor, calls = run_with_agent(workspace, cfg, [
        ({"game.txt": "fixed\n"}, "AGENT_ERROR"),
        ({"README.md": "unrelated edit\n"}, "AGENT_ERROR"),
    ], monkeypatch)
    assert success is False
    assert len(calls) == 2
    assert (workspace / "README.md").read_text() == "original\n"
    assert (workspace / "game.txt").read_text() == "fixed\n"
    assert not log.exists()
    assert json.loads(plan.read_text())["tasks"][0]["status"] == "pending"
    assert "unrelated edit" not in supervisor.git.git("show", "HEAD:README.md").stdout


def test_different_task_specification_cannot_adopt_prior_wip(tmp_path, monkeypatch):
    workspace, plan, cfg, log = setup_task(tmp_path)
    cfg.update(max_retries=1, max_resumes=0)
    success, _, _ = run_with_agent(workspace, cfg, [({"game.txt": "fixed\n"}, "AGENT_ERROR")], monkeypatch)
    assert success is False
    data = json.loads(plan.read_text())
    data["tasks"][0]["prompt"] = "A different task specification."
    plan.write_text(json.dumps(data))
    success, _, _ = run_with_agent(workspace, cfg, [({}, "ALREADY_DONE")], monkeypatch)
    assert success is False
    assert not log.exists()


def test_owned_wip_without_external_verification_does_not_gain_already_done_policy(tmp_path, monkeypatch):
    workspace, plan, cfg, log = setup_task(tmp_path, verifier=False)
    success, _, _ = run_with_agent(workspace, cfg, [
        ({"game.txt": "fixed\n"}, "AGENT_ERROR"), ({}, "ALREADY_DONE"),
    ], monkeypatch)
    assert success is False
    assert not log.exists()
    assert json.loads(plan.read_text())["tasks"][0]["status"] == "pending"


def test_owned_wip_reverted_to_verified_baseline_fails_require_change(tmp_path, monkeypatch):
    workspace, plan, cfg, log = setup_task(tmp_path)
    # An always-passing external command still cannot waive require_change.
    script = tmp_path / "verify_candidate.py"
    script.write_text(f"from pathlib import Path\nPath({str(log)!r}).write_text('checked\\n')\n")
    success, supervisor, _ = run_with_agent(workspace, cfg, [
        ({"game.txt": "fixed\n"}, "AGENT_ERROR"),
        ({"game.txt": "broken\n"}, "ALREADY_DONE"),
    ], monkeypatch)
    assert success is False
    assert log.read_text() == "checked\n"
    assert json.loads(plan.read_text())["tasks"][0]["status"] == "pending"
    assert "already-done-verified" not in supervisor.git.git("log", "--format=%s").stdout


def test_owned_wip_cannot_bypass_independent_checker(tmp_path, monkeypatch):
    workspace, plan, cfg, log = setup_task(tmp_path)
    checker_log = tmp_path / "checker.log"
    checker_script = tmp_path / "reject_candidate.py"
    checker_script.write_text(
        "from pathlib import Path\n"
        f"Path({str(checker_log)!r}).write_text('checked and rejected\\n')\n"
        "raise SystemExit(1)\n"
    )
    data = json.loads(plan.read_text())
    data["tasks"][0]["loop_strategy"]["checker"] = {
        "command": shlex.quote(sys.executable) + " " + shlex.quote(str(checker_script)),
    }
    plan.write_text(json.dumps(data))
    success, supervisor, calls = run_with_agent(workspace, cfg, [
        ({"game.txt": "fixed\n"}, "AGENT_ERROR"), ({}, "ALREADY_DONE"),
    ], monkeypatch)
    assert success is False
    assert len(calls) == 2
    assert checker_log.read_text() == "checked and rejected\n"
    assert not log.exists(), "independent checker rejection must stop acceptance"
    assert json.loads(plan.read_text())["tasks"][0]["status"] == "pending"
    assert "already-done-verified" not in supervisor.git.git("log", "--format=%s").stdout

