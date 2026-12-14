"""Read-only measurement of finished three-loop jobs: stops, tool use, tokens and deterministic failure classes.

Used by the validation runner (per-stage metrics in result.json) and by tools/summarize_three_loop_runs.py, so
both read the same artifacts the same way. It works on archives written by 2.12 and leaves fields None when the
artifact that holds them is missing. Nothing here writes, and nothing here may influence acceptance.
"""
from __future__ import annotations

import json
from pathlib import Path
import re

TOOL_KEYS = {"Read": "read", "Grep": "grep", "Glob": "glob", "Write": "write", "Edit": "edit"}
FAILURE_CLASSES = ("pass", "absent", "load_error", "regression", "logic")


def _json(path: Path):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def tool_uses(attempt_dir) -> list[tuple[str, dict]]:
    """(tool name, input) of every tool call in the attempt transcript; assistant text is never returned."""
    path = Path(attempt_dir) / "transcript.jsonl"
    if path.is_symlink() or not path.is_file():
        return []
    uses = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("type") != "assistant":
            continue
        content = (event.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_use" and isinstance(block.get("name"), str):
                uses.append((block["name"], block["input"] if isinstance(block.get("input"), dict) else {}))
    return uses


def tool_counts(attempt_dir) -> dict:
    counts = {key: 0 for key in TOOL_KEYS.values()}
    for name, _ in tool_uses(attempt_dir):
        if name in TOOL_KEYS:
            counts[TOOL_KEYS[name]] += 1
    return counts


def stop_kind(executor: dict | None) -> str | None:
    """turns | context | completed | other, from the executor record (None when there is no record)."""
    if not isinstance(executor, dict):
        return None
    stop = executor.get("stop")
    if stop == "bounded_handoff":
        return {"max_turns": "turns", "blocking_limit": "context"}.get(executor.get("client_terminal_reason"), "other")
    if stop == "error_max_turns":
        return "turns"
    if stop == "blocking_limit":
        return "context"
    return "completed" if stop == "success" else "other"


def failure_class(rows, stage: str, waived=()) -> str | None:
    """Deterministic class of one verifier report: pass | absent | load_error | regression | logic.

    waived names the criteria the controller lets keep failing (technical debt): they are not failures here."""
    if not isinstance(rows, list):
        return None
    failing = [row for row in rows if isinstance(row, dict) and row.get("pass") is not True and row.get("id") not in waived]
    if not failing:
        return "pass"
    messages = [str(row.get("message", "")) for row in failing]
    if any("Game prerequisite missing" in m or "getState is not available" in m for m in messages):
        return "absent"
    if any(row.get("id") == "AC-1.1" and "pageerror" in str(row.get("message", "")) for row in failing):
        return "load_error"
    if any(row.get("milestone") != stage for row in failing):
        return "regression"
    return "logic"


def attempt_dirs(job_dir, stage: str, milestone: str | None = None) -> list[Path]:
    root = Path(job_dir) / stage / "episodes" / (milestone or stage)
    return sorted(p for p in root.glob("attempt_*") if p.is_dir()) if root.is_dir() else []


def stage_metrics(job_dir, stage: str, *, round_seed=None, l3_seed=None, controller_revision=None, milestone=None) -> dict:
    """Per-stage-run metrics from one finished job directory (work/<job>/).

    stage names the run directory; milestone (the project profile, where one job covers every milestone) names the
    milestone whose attempts are measured and defaults to the stage."""
    job_dir = Path(job_dir)
    milestone = milestone or stage
    state = _json(job_dir / stage / "state.json") or {}
    summary = _json(job_dir / stage / "summary.json") or {}
    step = (state.get("steps") or {}).get(milestone) or (summary.get("milestones") or {}).get(milestone) or {}
    history = step.get("history") or []
    stops = {"turns": 0, "context": 0, "completed": 0, "other": 0}
    tools = {key: 0 for key in TOOL_KEYS.values()}
    waived = set(step.get("debt") or ())  # technical debt (2.14): criteria allowed to keep failing
    classes, passes = [], []
    for index, attempt in enumerate(attempt_dirs(job_dir, stage, milestone)):
        kind = stop_kind(_json(attempt / "executor.json"))
        if kind:
            stops[kind] += 1
        for key, value in tool_counts(attempt).items():
            tools[key] += value
        verify = _json(attempt / "verify.json")
        classes.append(failure_class(verify.get("results") if verify else None, milestone, waived))
    for entry in history:
        passes.append(entry.get("passed"))
    first = history[0] if history else None
    budget = summary.get("budget") or {}
    accepted_at = (next((e["attempt"] for e in history if set(e.get("failing") or ()) <= waived), None)
                   if step.get("status") == "accepted" else None)
    return {
        "first_attempt": {"passed": first.get("passed"), "total": first.get("total"),
                          "stop": stop_kind(_json(attempt_dirs(job_dir, stage, milestone)[0] / "executor.json"))
                          if attempt_dirs(job_dir, stage, milestone) else None} if first else None,
        "attempts": step.get("attempts"), "accepted_at": accepted_at, "pass_history": passes,
        "best_passed": step.get("best_passed"), "total": step.get("total"),
        "stops": stops, "tools": tools,
        "tokens": {"input": budget.get("input_tokens"), "output": budget.get("output_tokens"),
                   "native_calls": budget.get("native_calls")},
        "duration_s": budget.get("duration_s"),
        "l3_seed": l3_seed, "round_seed": round_seed, "controller_revision": controller_revision,
        "failure_classes": classes,
    }


JOB_NAME = re.compile(r"^(?P<batch>.+?)-(?P<model>qwen4|qwen36)-(?P<stage>wordfreq|m[1-6])(?:-r(?P<round>\d+))?$")
