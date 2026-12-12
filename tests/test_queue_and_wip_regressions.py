"""Deterministic queue and WIP-policy regressions; no models or network."""
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from llmstack.core.git_ckpt import GitManager
from llmstack.core.supervisor import Supervisor
from llmstack.modes.continuous_mode import ContinuousMode


def queue_mode(tmp_path, plan):
    queue = tmp_path / "queue.json"
    queue.write_text(json.dumps(plan))
    mode = ContinuousMode(
        {"continuous_queue_file": str(queue), "continuous_poll_seconds": 0},
        str(tmp_path), {"tasks": []}, None, None, SimpleNamespace(),
    )
    return queue, mode


def test_queue_append_with_unchanged_mtime(tmp_path):
    queue, mode = queue_mode(tmp_path, {"tasks": []})
    assert mode._next_available_task() is None
    initial = queue.stat()
    queue.write_text(json.dumps({"tasks": [{"id": 1, "status": "pending"}]}))
    os.utime(queue, ns=(initial.st_atime_ns, initial.st_mtime_ns))
    assert queue.stat().st_mtime_ns == initial.st_mtime_ns
    assert mode._next_available_task()["id"] == 1


def test_queue_same_size_rewrite_with_unchanged_mtime(tmp_path):
    queue, mode = queue_mode(tmp_path, {"tasks": [{"id": 1, "status": "pending"}]})
    assert mode._next_available_task()["id"] == 1
    initial = queue.stat()
    queue.write_text(json.dumps({"tasks": [{"id": 2, "status": "pending"}]}))
    os.utime(queue, ns=(initial.st_atime_ns, initial.st_mtime_ns))
    assert queue.stat().st_size == initial.st_size
    assert queue.stat().st_mtime_ns == initial.st_mtime_ns
    assert mode._next_available_task()["id"] == 2


def test_queue_atomic_replacement_with_unchanged_mtime_and_size(tmp_path):
    queue, mode = queue_mode(tmp_path, {"tasks": [{"id": 1, "status": "pending"}]})
    initial = queue.stat()
    replacement = tmp_path / "replacement.json"
    replacement.write_text(json.dumps({"tasks": [{"id": 2, "status": "pending"}]}))
    os.utime(replacement, ns=(initial.st_atime_ns, initial.st_mtime_ns))
    replacement.replace(queue)
    assert queue.stat().st_size == initial.st_size
    assert queue.stat().st_mtime_ns == initial.st_mtime_ns
    assert mode._next_available_task()["id"] == 2


def test_queue_invalid_write_keeps_tasks_then_recovers_without_time_change(tmp_path):
    queue, mode = queue_mode(tmp_path, {"tasks": [{"id": 1, "status": "pending"}]})
    initial = queue.stat()
    queue.write_text("{not valid")
    os.utime(queue, ns=(initial.st_atime_ns, initial.st_mtime_ns))
    assert mode._next_available_task()["id"] == 1
    queue.write_text(json.dumps({"tasks": [{"id": 2, "status": "pending"}]}))
    os.utime(queue, ns=(initial.st_atime_ns, initial.st_mtime_ns))
    assert mode._next_available_task()["id"] == 2


def test_queue_persisted_status_is_not_reloaded_as_pending(tmp_path):
    queue, mode = queue_mode(tmp_path, {"tasks": [{"id": 1, "status": "pending"}]})
    mode.tasks[0]["status"] = "completed"
    mode._persist_plan()
    assert mode._next_available_task() is None
    assert json.loads(queue.read_text())["tasks"][0]["status"] == "completed"


class LocalGit(GitManager):
    def git(self, *args):
        return subprocess.run(
            ["git", "-c", "user.name=Regression Test", "-c",
             "user.email=regression@localhost", *args],
            cwd=self.dev_root, capture_output=True, text=True,
        )


class Services:
    active_model_name = "fixture"

    def __init__(self):
        self.backend = SimpleNamespace(health_url=lambda: "http://127.0.0.1:1/health",
                                       model_target=lambda: "fixture")
        self.stopped = False

    def warm_up_cache(self):
        pass

    def is_healthy(self):
        return True

    def should_stop(self):
        return False

    def restart(self):
        pass

    def stop(self):
        self.stopped = True


@pytest.mark.parametrize("outcome", ["AGENT_ERROR", "TIMEOUT", "SERVER_CRASH", "ALREADY_DONE"])
@pytest.mark.parametrize("policy", [
    {"denylist": ["README.md"]},
    {"max_changed_files": 1},
])
def test_unsafe_agent_progress_never_enters_wip_checkpoint(tmp_path, monkeypatch, outcome, policy):
    workspace = tmp_path / "work"
    workspace.mkdir()
    (workspace / "main.js").write_text("original game\n")
    (workspace / "README.md").write_text("original documentation\n")
    plan_path = tmp_path / "plan.json"
    task = {"id": "repair", "status": "pending", "file": "main.js", "mode": "agent",
            "loop_strategy": {"risk_policy": policy, "budget": {"max_attempts": 2}}}
    plan_path.write_text(json.dumps({"tasks": [task]}))
    cfg = {"plan_file": str(plan_path), "loop_mode": "plan", "max_retries": 3,
           "max_resumes": 1, "allow_already_done_if_verified": True,
           "runlog_file": str(tmp_path / "runlog.jsonl")}
    calls = []

    class Executor:
        direct_url = "http://127.0.0.1:1/v1/chat/completions"
        model_target = "fixture"

        def __init__(self, config, dev_root, **kwargs):
            self.root = Path(dev_root)

        def choose_executor(self, current):
            return "agent"

        def syntax_ok(self, current):
            return True

        def execute_task(self, current, attempt=1, resuming=False):
            calls.append(attempt)
            (self.root / "main.js").write_text("candidate game\n")
            (self.root / "README.md").write_text("out of scope change\n")
            return outcome

    # This regression verifies transitions, not the wall-clock retry delays.
    monkeypatch.setattr("llmstack.modes.plan_mode.time.sleep", lambda _: None)
    services = Services()
    supervisor = Supervisor(cfg, str(workspace), services,
                            executor_factory=Executor, git_factory=LocalGit)
    assert supervisor.run() is False
    assert calls == [1], "unsafe changes must halt rather than resume"
    assert (workspace / "main.js").read_text() == "original game\n"
    assert (workspace / "README.md").read_text() == "original documentation\n"
    history = supervisor.git.git("log", "--format=%s").stdout
    assert "WIP" not in history
    assert "verified" not in history
    assert json.loads(plan_path.read_text())["tasks"][0]["status"] == "pending"
    entry = json.loads((tmp_path / "runlog.jsonl").read_text())
    assert entry["escalated"] is True
    assert entry["outcome"] == "INCOMPLETE"
    assert services.stopped

