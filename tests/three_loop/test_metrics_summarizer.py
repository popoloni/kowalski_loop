"""C7: per-stage metrics, deterministic failure classes and the read-only archive summarizer."""
import csv
import hashlib
import json
from pathlib import Path

import pytest

from llmstack.m4.common import write_json
from llmstack.three_loop import run_metrics
from llmstack.tools import summarize_three_loop_runs as summarizer
from tests.three_loop.test_validation_runner import make_prepared, offline  # noqa: F401  (autouse fixture)

SECRET = "ASSISTANT SECRET TEXT"


def row(identifier, milestone="M3", ok=False, message=""):
    return {"id": identifier, "milestone": milestone, "pass": ok, "message": message}


@pytest.mark.parametrize("rows,expected", [
    ([row("AC-3.1", ok=True)], "pass"),
    ([row("AC-3.1", message="Game prerequisite missing: index.html")], "absent"),
    ([row("AC-3.1", message="window.SparkRun.getState is not available within 5 s")], "absent"),
    ([row("AC-1.1", "M1", message="errors while loading: pageerror: x is not defined"), row("AC-3.1")], "load_error"),
    ([row("AC-3.1"), row("AC-1.4", "M1", message="expected 3")], "regression"),
    ([row("AC-3.1", message="expected 3, got 2")], "logic"),
    # precedence: absent beats load_error beats regression beats logic
    ([row("AC-1.1", "M1", message="pageerror"), row("AC-3.1", message="getState is not available")], "absent"),
    ([row("AC-1.1", "M1", message="pageerror"), row("AC-1.4", "M1", message="x")], "load_error"),
    ([row("AC-1.1", "M1", message="no page problem"), row("AC-3.1")], "regression"),
])
def test_failure_class_is_deterministic(rows, expected):
    assert run_metrics.failure_class(rows, "M3") == expected


def test_failure_class_ignores_criteria_waived_as_technical_debt():
    rows = [row("AC-3.1", message="expected 3, got 2"), row("AC-1.4", "M1", message="inherited debt")]
    assert run_metrics.failure_class(rows, "M3") == "regression"
    assert run_metrics.failure_class(rows, "M3", waived={"AC-1.4"}) == "logic"
    assert run_metrics.failure_class([rows[1]], "M3", waived={"AC-1.4"}) == "pass"
    # a regression on a criterion that is not waived is still a regression
    assert run_metrics.failure_class(rows + [row("AC-1.5", "M1")], "M3", waived={"AC-1.4"}) == "regression"


def test_stage_metrics_does_not_call_inherited_debt_a_regression(tmp_path):
    job = make_job(tmp_path, accepted=False)
    state = json.loads((job / "M3" / "state.json").read_text())
    state["steps"]["M3"]["debt"] = ["AC-1.4"]
    write_json(job / "M3" / "state.json", state)
    for attempt in sorted((job / "M3" / "episodes" / "M3").glob("attempt_*")):
        write_json(attempt / "verify.json", {"results": [row("AC-3.1", message="x"), row("AC-1.4", "M1", message="debt")]})
    assert run_metrics.stage_metrics(job, "M3")["failure_classes"] == ["logic", "logic"]


def test_failure_class_of_a_missing_report_is_unknown():
    assert run_metrics.failure_class(None, "M3") is None


@pytest.mark.parametrize("record,kind", [
    ({"stop": "bounded_handoff", "client_terminal_reason": "max_turns"}, "turns"),
    ({"stop": "bounded_handoff", "client_terminal_reason": "blocking_limit"}, "context"),
    ({"stop": "bounded_handoff"}, "other"), ({"stop": "success"}, "completed"),
    ({"stop": "request_rejected"}, "other"), (None, None)])
def test_stop_kind(record, kind):
    assert run_metrics.stop_kind(record) == kind


def make_job(tmp_path, *, name="b1-qwen4-m3", stage="M3", attempts=2, accepted=False):
    job = tmp_path / "work" / name
    episodes = job / stage / "episodes" / stage
    history = []
    for number in range(1, attempts + 1):
        att = episodes / f"attempt_{number:02}"
        att.mkdir(parents=True)
        write_json(att / "executor.json", {"stop": "bounded_handoff", "client_terminal_reason": "max_turns" if number == 1 else "blocking_limit",
                                           "ok": True, "turns": 20})
        write_json(att / "verify.json", {"results": [row("AC-3.1", message="expected 3")] if number < attempts or not accepted
                                         else [row("AC-3.1", ok=True)]})
        lines = [json.dumps({"type": "assistant", "message": {"content": [
            {"type": "text", "text": SECRET}, {"type": "tool_use", "name": "Read", "input": {"file_path": "/w/a.js"}},
            {"type": "tool_use", "name": "Read", "input": {}}, {"type": "tool_use", "name": "Edit", "input": {}},
            {"type": "tool_use", "name": "Bash", "input": {}}]}})]
        (att / "transcript.jsonl").write_text("\n".join(lines))
        history.append({"attempt": number, "passed": 30 + number, "total": 41, "failing": [] if accepted and number == attempts else ["AC-3.1"]})
    step = {"status": "accepted" if accepted else "escalated", "attempts": attempts, "history": history,
            "best_passed": 30 + attempts, "total": 41}
    write_json(job / stage / "state.json", {"steps": {stage: step}})
    write_json(job / stage / "summary.json", {"status": "completed" if accepted else "escalated", "reason": "M3:stagnation",
                                              "milestones": {stage: step},
                                              "budget": {"input_tokens": 1000, "output_tokens": 200, "native_calls": 40,
                                                         "duration_s": 3600}})
    return job


def test_stage_metrics_summarizes_a_finished_job(tmp_path):
    job = make_job(tmp_path, accepted=True)
    metrics = run_metrics.stage_metrics(job, "M3", round_seed="best_checkpoint", l3_seed="v0002-abc",
                                        controller_revision="2.13-l3-carry")
    assert metrics["first_attempt"] == {"passed": 31, "total": 41, "stop": "turns"}
    assert metrics["attempts"] == 2 and metrics["accepted_at"] == 2 and metrics["pass_history"] == [31, 32]
    assert metrics["stops"] == {"turns": 1, "context": 1, "completed": 0, "other": 0}
    assert metrics["tools"] == {"read": 4, "grep": 0, "glob": 0, "write": 0, "edit": 2}
    assert metrics["tokens"] == {"input": 1000, "output": 200, "native_calls": 40} and metrics["duration_s"] == 3600
    assert (metrics["l3_seed"], metrics["round_seed"], metrics["controller_revision"]) == ("v0002-abc", "best_checkpoint", "2.13-l3-carry")
    assert metrics["failure_classes"] == ["logic", "pass"]
    assert SECRET not in json.dumps(metrics)


def test_stage_metrics_leaves_missing_fields_blank_on_an_old_archive(tmp_path):
    job = tmp_path / "work" / "old-qwen4-m1"
    (job / "M1").mkdir(parents=True)
    metrics = run_metrics.stage_metrics(job, "M1")
    assert metrics["first_attempt"] is None and metrics["attempts"] is None and metrics["tokens"]["input"] is None
    assert metrics["failure_classes"] == []


def test_result_json_gets_metrics_for_every_job_with_evidence(tmp_path, monkeypatch):
    worker, _, _ = make_prepared(tmp_path, monkeypatch, round_seed="best_checkpoint")
    job = make_job(worker.root, name=f"{worker.plan['name']}-qwen4-m3")
    outcome = {"status": "failed", "stage": "M3", "work": str(job)}
    monkeypatch.setattr(worker, "run_job", lambda *a, **k: outcome)
    monkeypatch.setattr(worker, "promote_job", lambda *a: None)
    worker.run_with_recovery(worker.plan["models"][1], "M3", None)
    saved = json.loads((worker.batch / "result.json").read_text())
    metrics = saved["metrics"][job.name]
    assert metrics["round_seed"] == "best_checkpoint" and metrics["controller_revision"] == "2.18-visual-retries"
    assert metrics["stops"]["turns"] == 1


def test_jobs_without_evidence_add_no_metrics(tmp_path, monkeypatch):
    worker, _, _ = make_prepared(tmp_path, monkeypatch)
    monkeypatch.setattr(worker, "run_job", lambda *a, **k: {"status": "failed", "stage": "M3", "work": str(tmp_path / "nowhere")})
    worker.run_with_recovery(worker.plan["models"][1], "M3", None)
    assert "metrics" not in json.loads((worker.batch / "result.json").read_text()) if (worker.batch / "result.json").exists() else True


# ---- summarizer ---------------------------------------------------------------------------------------------------

def make_archive(tmp_path):
    root = tmp_path / "archive"
    for batch, status, error in (("qwen4-offline-04", "blocked", "Managed session is unowned, busy, or uncertain."),
                                 ("qwen4-offline-05", "bounded_failure", None), ("qwen4-offline-06", "running", None),
                                 ("other-batch", "blocked", "x")):
        folder = root / "work" / batch
        folder.mkdir(parents=True)
        write_json(folder / "manifest.json", {"plan": {"models": [{"config": {"claude": {"max_turns": 12},
                                                                                  "session": {"context_tokens": 49152}}}]}})
        write_json(folder / "result.json", {"status": status, **({"error": error} if error else {})})
    make_job(root, name="qwen4-offline-05-qwen4-m3", accepted=False)
    write_json(root / "work/qwen4-offline-05-qwen4-m3/frozen-inputs.json", {"round": 1})
    make_job(root, name="qwen4-offline-05-qwen4-m3-r2", accepted=True)
    write_json(root / "work/qwen4-offline-05-qwen4-m3-r2/M3-gate.json", {"status": "accepted"})
    write_json(root / "work/qwen4-offline-05-qwen4-m3-r2/frozen-inputs.json",
               {"round": 2, "seed_source": {"kind": "best_checkpoint"}, "l3_seed": {"version": "v0001-abc"}})
    return root


def tree_digest(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.rglob("*")) if p.is_file()}


def test_summary_counts_batches_filters_running_and_reads_stage_runs(tmp_path):
    root = make_archive(tmp_path)
    before = tree_digest(root)
    result = summarizer.summarize(root, tmp_path / "out")
    assert (result["batches"], result["blocked"], result["stage_runs"]) == (2, 1, 2)
    assert summarizer.summarize(root, tmp_path / "out2", include_running=True)["batches"] == 3
    assert summarizer.summarize(root, tmp_path / "out3", until="qwen4-offline-04")["batches"] == 1
    assert tree_digest(root) == before  # strictly read-only
    rows = list(csv.DictReader((tmp_path / "out/stage_runs.csv").open()))
    first, second = rows
    assert (first["round"], first["status"], first["seed"], first["failure_classes"]) == ("1", "escalated", "predecessor", "logic,logic")
    assert (second["round"], second["status"], second["gate"], second["seed"], second["l3_seed"]) == ("2", "accepted", "accepted", "best_checkpoint", "v0001-abc")
    assert second["stops_turns"] == "1" and second["stops_context"] == "1" and second["hours"] == "1.0"
    batches = list(csv.DictReader((tmp_path / "out/batches.csv").open()))
    assert batches[0]["block_reason"].startswith("Managed session") and batches[1]["stages_accepted"] == "1"
    markdown = (tmp_path / "out/summary.md").read_text()
    assert "# Batches" in markdown and "qwen4-offline-05" in markdown


def test_summarizer_refuses_to_write_inside_the_archive(tmp_path, capsys):
    root = make_archive(tmp_path)
    with pytest.raises(SystemExit):
        summarizer.main([str(root), "--out", str(root / "out")])


# ---- technical debt (2.14) ---------------------------------------------------------------------------------------

def test_accepted_at_counts_an_attempt_whose_only_failures_are_waived_debt(tmp_path):
    job = make_job(tmp_path, accepted=True)
    state = json.loads((job / "M3/state.json").read_text())
    step = state["steps"]["M3"]
    step["debt"] = ["AC-3.1"]
    step["history"][0]["failing"] = ["AC-3.1"]
    step["history"][1]["failing"] = ["AC-3.1"]
    write_json(job / "M3/state.json", state)
    assert run_metrics.stage_metrics(job, "M3")["accepted_at"] == 1
    step["debt"] = []
    write_json(job / "M3/state.json", state)
    assert run_metrics.stage_metrics(job, "M3")["accepted_at"] is None


def summarize_job(tmp_path, *, completed_open=(), gate=None, escalated=False):
    batch = tmp_path / "work" / "qwen4-offline-30"
    batch.mkdir(parents=True)
    write_json(batch / "manifest.json", {"plan": {"models": [{"config": {"claude": {"max_turns": 12}, "session": {"context_tokens": 49152}}}]}})
    write_json(batch / "result.json", {"status": "completed_with_debt"})
    job = make_job(tmp_path, name="qwen4-offline-30-qwen4-m3", accepted=not escalated)
    summary = json.loads((job / "M3/summary.json").read_text())
    if completed_open:
        summary["debt"] = {"ids": list(completed_open), "open": list(completed_open)}
    write_json(job / "M3/summary.json", summary)
    if gate:
        write_json(job / "M3-gate.json", {"status": gate})
    return summarizer.summarize(tmp_path, tmp_path / "out")["rows"][0]["status"]


@pytest.mark.parametrize("kwargs,status", [
    ({}, "accepted"), ({"completed_open": ["AC-3.1"], "gate": "accepted_with_debt"}, "accepted_with_debt"),
    ({"completed_open": ["AC-3.1"]}, "accepted_with_debt"),
    ({"escalated": True, "gate": "accepted_with_debt"}, "accepted_with_debt"), ({"escalated": True}, "escalated")])
def test_summarizer_never_counts_a_debt_stage_as_a_plain_accepted_one(tmp_path, kwargs, status):
    assert summarize_job(tmp_path, **kwargs) == status
