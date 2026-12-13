"""Resuming a batch that itself resumed an older one: each reused stage is re-verified against its own batch's evidence."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from llmstack.m4.common import LocalError, write_json
from tests.three_loop.test_validation_runner import make_prepared, offline  # noqa: F401  (autouse fixture)


class Earlier:
    def __init__(self, batch, seen):
        self.batch, self.seen = batch, seen

    def accepted(self, work, stage, *, visual=False, debt=None):
        self.seen.append((self.batch.name, stage))
        return {"status": "accepted", "stage": stage, "work": str(work)}


def chained(tmp_path, monkeypatch, rows):
    worker, _, _ = make_prepared(tmp_path / "w", monkeypatch)
    seen, root = [], tmp_path / "batches"
    newer, older = root / "b23", root / "b21"
    for folder in (newer, older):
        folder.mkdir(parents=True)
    write_json(newer / "result.json", {"spark": {"qwen4": rows}})
    worker.plan["resume_from"] = {"batch": "b23"}
    monkeypatch.setattr(worker, "resumed_worker", lambda: Earlier(newer, seen))
    worker.__dict__["_lineage"] = {"b21": Earlier(older, seen)}
    return worker, seen


def row(stage, work, **extra):
    return {"status": "accepted", "stage": stage, "work": work, **extra}


def test_stages_reused_by_the_resumed_batch_are_verified_by_their_original_batch(tmp_path, monkeypatch):
    worker, seen = chained(tmp_path, monkeypatch, [row("M1", "/w/b21-qwen4-m1", reused_from="b21"),
                                                   row("M2", "/w/b21-qwen4-m2-r3", reused_from="b21"),
                                                   row("M3", "/w/b23-qwen4-m3-r2")])
    done, best = worker.resume_state({"label": "qwen4"})
    assert seen == [("b21", "M1"), ("b21", "M2"), ("b23", "M3")]
    assert [(o["stage"], o["reused_from"]) for o in done] == [("M1", "b21"), ("M2", "b21"), ("M3", "b23")] and best is None


def test_a_reused_stage_naming_an_unsafe_or_current_batch_is_refused(tmp_path, monkeypatch):
    for origin in ("../evil", "x"):
        worker, _ = chained(tmp_path / origin.replace("/", "_"), monkeypatch, [row("M1", "/w/p", reused_from=origin)])
        if origin == "x":
            worker.plan["name"] = "x"
        with pytest.raises(LocalError, match="earlier batch"):
            worker.resume_state({"label": "qwen4"})
