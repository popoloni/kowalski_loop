"""Golden cases for the 2.12 behaviour of prompts and frozen digests.

Run as a script with PYTHONPATH pointing at a 2.12 tree to (re)generate golden_2_12.json:
    PYTHONPATH=/path/to/2.12-tree python tests/three_loop/golden_2_12.py tests/three_loop/golden_2_12.json
The test compares the current code with that file: with every 2.13 option off nothing may change.
"""
from __future__ import annotations

import copy
import json
import sys
import tempfile
from pathlib import Path

from llmstack.three_loop import engine
from llmstack.three_loop.reference import config, prompts
from llmstack.three_loop.reference.config import DEFAULTS, Config
from llmstack.three_loop.reference.spec import Milestone

LIMITS = {"max_run_seconds": 7200, "max_native_calls": 200, "max_total_tokens": 2_000_000, "max_attempts": 4}


def _cfg(rules=()):
    raw = copy.deepcopy(DEFAULTS)
    raw["context"] = "a fixture project"
    raw["agent"].update(tools="Read,Write,Edit,Glob", allowed_bash=[], rules=list(rules))
    return Config(Path("threeloop.json"), raw)


def prompt_cases():
    ms = Milestone("M3", "Current feature", "Current body", ("AC-3.1 current requirement", "AC-3.2 another"))
    failing = [{"id": "AC-3.1", "milestone": "M3", "message": "expected 3, got 2", "details": "field: lives",
                "regression": False},
               {"id": "AC-3.2", "milestone": "M3", "message": "no event", "details": "", "regression": False}]
    regression = [{"id": "AC-1.2", "milestone": "M1", "message": "expected 3, got 2", "details": "x", "regression": True}]
    rejected = {"milestone": "M3", "attempt": 2, "candidate_sha": "a" * 64, "checkpoint_sha": "b" * 64,
                "evidence_path": "episodes/M3/attempt_02/verify.json", "evidence_sha": "c" * 64,
                "lost_ids": ["AC-3.2"], "gained_ids": ["AC-3.1"], "prior_milestone_failures": 1}
    rejected["prompt_feedback"] = prompts.rejected_candidate_lines(rejected, failing)
    cases = {}
    for strategy in ("build", "repair"):
        for label, feedback in (("none", []), ("failing", failing), ("regression", regression)):
            cases[f"{strategy}-{label}"] = prompts.build(_cfg(["Read SPEC.md once.", "Edit small."]), ms,
                                                         ["M1", "M2", "M3"], strategy, feedback, 41, ["state", "ai"], None)
    cases["memory"] = prompts.build(_cfg(["Rule one."]), ms, ["M1", "M2", "M3"], "build", failing, 41, [],
                                    ("mem_abc", "## lessons.md\nCheck load order first.\n"))
    cases["rejected"] = prompts.build(_cfg(), ms, ["M3"], "repair", failing, 41, ["ai"], None, rejected_candidate=rejected)
    return cases


def _project(base: Path) -> Path:
    base.mkdir(parents=True)
    (base / "seed").mkdir()
    (base / "seed" / "score.txt").write_text("0")
    (base / "tests").mkdir()
    (base / "tests" / "frozen.txt").write_text("trusted tests")
    (base / "SPEC.md").write_text("## M1 — First\n- **AC-1** First works.\n\n## M2 — Second\n- **AC-2** Second works.\n")
    path = base / "threeloop.json"
    path.write_text(json.dumps({"project": "fixture", "spec": "SPEC.md", "seed": "seed",
                                "verify": {"tests": "tests"}, "memory": {"enabled": False}}))
    return path


class _Executor:
    def __init__(self):
        self.prompts, self.scores = [], iter((0, 0, 1, 2))

    def run(self, role, prompt, workspace, out, timeout_s=None):
        self.prompts.append((role, prompt))
        (workspace / "score.txt").write_text(str(next(self.scores)))
        return {"ok": True, "stop": "success", "summary": "changed score",
                "usage": {"input_tokens": 10, "output_tokens": 2, "native_calls": 1}, "duration_s": 0.01}


def _verifier(cfg, workspace, scope, out):
    score = int((workspace / "score.txt").read_text())
    rows = [{"id": f"test_m{n}_works", "milestone": f"M{n}", "pass": score >= n, "message": f"score must reach {n}",
             "details": "", "cls": "score"} for n in (1, 2) if scope is None or f"M{n}" in scope]
    return {"results": rows, "summary": {"passed": sum(r["pass"] for r in rows), "total": len(rows)}}


def digest_cases():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        path = _project(tmp / "project")
        cfg = config.load(path)
        executor = _Executor()
        summary = engine.run_project(path, tmp / "run", executor, limits=LIMITS, verifier=_verifier)
        return {"config_frozen": cfg.frozen(), "run_frozen": summary["frozen"],
                "executor_prompts": [[role, prompt] for role, prompt in executor.prompts],
                "status": [summary["status"], summary["reason"]]}


def all_cases():
    return {"prompts": prompt_cases(), "digests": digest_cases()}


if __name__ == "__main__":
    import llmstack
    print("generated from", llmstack.__file__, file=sys.stderr)
    Path(sys.argv[1]).write_text(json.dumps(all_cases(), indent=1, sort_keys=True, ensure_ascii=False))
