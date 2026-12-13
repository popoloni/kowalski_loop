"""C1: a seeded L3 store reaches the engine: validation, frozen term, recheck, prompt header."""
import json
from types import SimpleNamespace

import pytest

from llmstack.m4.common import LocalError
from llmstack.three_loop import engine
from llmstack.three_loop.reference.util import tree_hash
from tests.three_loop.test_engine import (  # noqa: F401  (fixtures are imported for pytest)
    LIMITS, Executor, Verifier, enable_memory, make_result, mock_memory, project, run)

LESSON = "When every criterion fails with one page error, look for one load-order defect first.\n"


def add_seed(project, files=None, gate="accepted", version="v0003-abcdef123456", **memory):
    folder = project.parent / "l3-seed"
    folder.mkdir(exist_ok=True)
    for name, text in (files or {"lessons.md": LESSON}).items():
        (folder / name).write_text(text)
    raw = json.loads(project.read_text())
    raw["memory"].update(seed_store="l3-seed", seed_gate=gate, seed_version=version, **memory)
    project.write_text(json.dumps(raw))
    return folder


class CheckingExecutor(Executor):
    """Answers the seed recheck ('check' role) with a scripted verdict and records every role."""

    def __init__(self, verdict, scores=(1, 2)):
        super().__init__(scores)
        self.verdict, self.roles = verdict, []

    def run(self, role, prompt, workspace, out, timeout_s=None):
        self.roles.append(role)
        if role == "check":
            return make_result(summary=self.verdict(prompt) if callable(self.verdict) else self.verdict)
        return super().run(role, prompt, workspace, out, timeout_s)


def sources_of(prompt):
    return json.loads(prompt.split("\n", 2)[2])["sources"]


def flag_first_store_line(prompt):
    sources = sources_of(prompt)
    store = next(item for item in sources if item["kind"] == "store")
    spec = next(item for item in sources if item["kind"] == "spec")
    if "BAD" not in "".join(line for _, line in store["numbered_lines"]):
        return json.dumps({"contradictions": []})
    return json.dumps({"contradictions": [{
        "store": {"source_id": store["source_id"], "start_line": 1, "end_line": 1},
        "spec": {"source_id": spec["source_id"], "start_line": 1, "end_line": 1}, "why": "contradicts the spec"}]})


def test_seeded_store_is_in_the_first_attempt_prompt_with_its_origin_header(project, tmp_path):
    add_seed(project, recheck_seed=False)
    executor = Executor()
    result = run(project, tmp_path, executor)
    first = executor.calls[0]["prompt"]
    assert LESSON.strip() in first
    assert "lessons adopted from earlier accepted stages; SPEC.md wins on any conflict" in first
    seed = result["memory"]["seed"]
    assert seed["gate"] == "accepted" and seed["version"] == "v0003-abcdef123456" and seed["recheck"] == "disabled"
    assert result["memory"]["log"] == []
    assert result["memory"]["store"].endswith("/memory/seed_" + seed["source_sha"][:12])


def test_failed_round_seed_header_says_unverified(project, tmp_path):
    add_seed(project, gate="failed_round", recheck_seed=False)
    executor = Executor()
    run(project, tmp_path, executor)
    assert "observations from a failed round of this stage; unverified; SPEC.md wins on any conflict" in executor.calls[0]["prompt"]


def test_without_a_seed_the_memory_header_is_the_2_12_text(project, tmp_path):
    enable_memory(project)
    raw = json.loads(project.read_text())
    raw["memory"]["enabled"] = False
    project.write_text(json.dumps(raw))
    executor = Executor()
    run(project, tmp_path, executor)
    assert "Memory store" not in executor.calls[0]["prompt"]


def test_changing_the_seed_after_the_run_starts_makes_resume_refuse(project, tmp_path):
    folder = add_seed(project, recheck_seed=False)
    run(project, tmp_path, Executor())
    (folder / "lessons.md").write_text(LESSON + "One more claim.\n")
    with pytest.raises(LocalError, match="resume refused"):
        run(project, tmp_path, Executor(()))


def test_the_seed_hash_is_part_of_the_frozen_inputs_only_when_a_seed_exists(project, tmp_path):
    plain = run(project, tmp_path / "a", Executor())
    assert "memory_seed" not in plain["frozen"]
    folder = add_seed(project, recheck_seed=False)
    seeded = run(project, tmp_path / "b", Executor())
    assert seeded["frozen"]["memory_seed"] == tree_hash(folder)
    assert seeded["frozen"]["config"] != plain["frozen"]["config"]


@pytest.mark.parametrize("files", [{"notes.txt": "x"}, {"../escape.md": "x"}, {"lessons.md": "see /Users/someone/secret"},
                                   {f"f{n}.md": "x\n" for n in range(13)}, {"SPEC.md": "x\n"}])
def test_unsafe_seed_stores_are_refused_before_any_workspace_exists(project, tmp_path, files):
    add_seed(project, files={n: t for n, t in files.items() if "/" not in n} or {"x.txt": "x"})
    with pytest.raises(LocalError, match="Memory seed refused"):
        run(project, tmp_path, Executor())
    assert not (tmp_path / "run/workspace").exists()


def test_config_requires_a_gate_with_the_seed_and_a_boolean_recheck(project, tmp_path):
    add_seed(project)
    raw = json.loads(project.read_text())
    del raw["memory"]["seed_gate"]
    project.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="seed_gate"):
        run(project, tmp_path, Executor())
    raw["memory"]["seed_gate"], raw["memory"]["recheck_seed"] = "accepted", "yes"
    project.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="recheck_seed must be a Boolean"):
        run(project, tmp_path, Executor())


def test_recheck_runs_before_the_first_attempt_and_a_clean_seed_stays_active(project, tmp_path):
    add_seed(project)
    executor = CheckingExecutor(json.dumps({"contradictions": []}))
    result = run(project, tmp_path, executor)
    assert executor.roles[:2] == ["check", "build"]
    assert result["memory"]["seed"]["recheck"] == "clean"
    assert result["memory"]["store"].endswith("seed_" + result["memory"]["seed"]["source_sha"][:12])
    assert result["memory"]["log"] == []


def test_recheck_filters_contradicting_lines_and_adopts_the_filtered_store(project, tmp_path):
    add_seed(project, files={"lessons.md": "BAD claim that contradicts the spec\n" + LESSON})
    executor = CheckingExecutor(flag_first_store_line)
    result = run(project, tmp_path, executor)
    memory = result["memory"]
    assert memory["seed"]["recheck"] == "filtered" and memory["seed"]["removed_lines"] == {"lessons.md": [1]}
    assert executor.roles[:3] == ["check", "check", "build"]
    kept = (tmp_path / "run/memory" / memory["store"].rsplit("/", 1)[1] / "lessons.md").read_text()
    assert kept == LESSON and "BAD" not in executor.calls[0]["prompt"]
    assert "lessons adopted from earlier accepted stages" in executor.calls[0]["prompt"]


def test_a_failing_recheck_blocks_the_run_instead_of_dropping_the_seed(project, tmp_path):
    add_seed(project)

    class Broken(CheckingExecutor):
        def run(self, role, prompt, workspace, out, timeout_s=None):
            if role == "check":
                self.roles.append(role)
                return make_result(ok=False, stop="request_rejected", summary="")
            return super().run(role, prompt, workspace, out, timeout_s)

    executor = Broken("")
    result = run(project, tmp_path, executor)
    assert result["status"] == "blocked" and "Memory seed recheck did not pass" in result["reason"]
    assert executor.roles == ["check"] and not executor.calls


def test_recheck_false_makes_no_checker_call(project, tmp_path):
    add_seed(project, recheck_seed=False)
    executor = CheckingExecutor("unused")
    run(project, tmp_path, executor)
    assert "check" not in executor.roles


def test_learning_builds_on_the_seed_store(project, tmp_path, monkeypatch):
    add_seed(project, recheck_seed=False)
    enable_memory(project)
    raw = json.loads(project.read_text())
    raw["memory"]["enabled"] = True
    project.write_text(json.dumps(raw))
    seen = []

    def learner(cfg, run_dir, milestone, attempts, current_store, call, **kwargs):
        seen.append(current_store)
        return {"status": "rejected", "reason": "test", "audit_path": "x", "audit_sha256": "y"}

    mock_memory(monkeypatch, learner)
    run(project, tmp_path, Executor())
    assert seen and seen[0].name.startswith("seed_") and seen[0].parent.name == "memory"
