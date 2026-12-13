"""Read-only summary of validation batches: one CSV and one Markdown table per level.

    python -m llmstack.tools.summarize_three_loop_runs <runs_root> --out <dir> [--batches REGEX] [--until BATCH]

<runs_root> holds work/<batch>/{manifest,result}.json and work/<job>/... as written by run_three_loop_validation
(2.12 or later). It never writes inside <runs_root>. Fields that an older archive does not have are left blank.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import re
import sys

from llmstack.three_loop import run_metrics

BATCH_COLUMNS = ["batch", "status", "block_reason", "max_turns", "context_tokens", "round_seed", "l3_carry",
                 "controller_revision", "stage_runs", "stages_accepted"]
STAGE_COLUMNS = ["batch", "job", "model", "stage", "round", "status", "reason", "pass_history", "best_passed", "total",
                 "first_attempt", "attempts", "accepted_at", "stops_turns", "stops_context", "stops_completed",
                 "stops_other", "read", "grep", "glob", "write", "edit", "input_tokens", "output_tokens", "hours",
                 "gate", "seed", "l3_seed", "round_seed", "failure_classes"]


def _json(path: Path):
    return run_metrics._json(path)


def _number(batch: str):
    match = re.search(r"(\d+)$", batch)
    return int(match.group(1)) if match else -1


def _blank(value):
    return "" if value is None else value


def batch_rows(work: Path, pattern, until, include_running):
    rows = []
    for manifest in sorted(work.glob("*/manifest.json")):
        batch = manifest.parent.name
        if not re.search(pattern, batch) or (until and _number(batch) > _number(until)):
            continue
        result = _json(manifest.parent / "result.json") or {}
        status = result.get("status", "unprepared")
        if status == "running" and not include_running:
            continue
        plan = (_json(manifest) or {}).get("plan") or {}
        first = (plan.get("models") or [{}])[0].get("config") or {}
        rows.append({"batch": batch, "status": status,
                     "block_reason": (result.get("error") or "") if status == "blocked" else "",
                     "max_turns": (first.get("claude") or {}).get("max_turns"),
                     "context_tokens": (first.get("session") or {}).get("context_tokens"),
                     "round_seed": plan.get("round_seed"), "l3_carry": plan.get("l3_carry"),
                     "controller_revision": result.get("controller_revision")})
    return rows


def stage_rows(work: Path, batches):
    names = {row["batch"] for row in batches}
    rows = []
    for job_dir in sorted(p for p in work.iterdir() if p.is_dir()):
        match = run_metrics.JOB_NAME.match(job_dir.name)
        if not match or match["batch"] not in names:
            continue
        stage = "Wordfreq" if match["stage"] == "wordfreq" else match["stage"].upper()
        if not (job_dir / stage).is_dir():
            continue
        binding = _json(job_dir / "frozen-inputs.json") or {}
        source = binding.get("seed_source") or {}
        l3 = (binding.get("l3_seed") or {}).get("version")
        plan = (_json(work / match["batch"] / "manifest.json") or {}).get("plan") or {}
        metrics = run_metrics.stage_metrics(job_dir, stage, round_seed=plan.get("round_seed"), l3_seed=l3)
        summary = _json(job_dir / stage / "summary.json") or {}
        state = _json(job_dir / stage / "state.json") or {}
        gate = (_json(job_dir / f"{stage}-gate.json") or {}).get("status") if stage != "Wordfreq" else None
        status = ("accepted" if summary.get("status") == "completed" else summary.get("status") or state.get("status")
                  or "unfinished")
        # Technical debt (2.14): a completed job that still fails inherited debt, or an escalated job the runner closed
        # with debt (its gate record says so), is never counted as a plain accepted stage.
        if gate == "accepted_with_debt" or (status == "accepted" and (summary.get("debt") or {}).get("open")):
            status = "accepted_with_debt"
        if status == "accepted" and gate not in (None, "accepted"):
            status = "visual_rejected" if gate == "failed" else status
        seed = source.get("kind") or ("best_product" if binding.get("seed_from") else "predecessor"
                                      if binding else "")
        first = metrics["first_attempt"] or {}
        rows.append({
            "batch": match["batch"], "job": job_dir.name, "model": match["model"], "stage": stage,
            "round": int(match["round"] or 1), "status": status, "reason": summary.get("reason") or "",
            "pass_history": ",".join(f"{p}/{metrics['total']}" for p in metrics["pass_history"]),
            "best_passed": metrics["best_passed"], "total": metrics["total"],
            "first_attempt": (f"{first.get('passed')}/{first.get('total')} {first.get('stop') or ''}".strip()
                              if first else ""),
            "attempts": metrics["attempts"], "accepted_at": metrics["accepted_at"],
            **{f"stops_{k}": v for k, v in metrics["stops"].items()}, **metrics["tools"],
            "input_tokens": metrics["tokens"]["input"], "output_tokens": metrics["tokens"]["output"],
            "hours": round(metrics["duration_s"] / 3600, 2) if isinstance(metrics["duration_s"], (int, float)) else None,
            "gate": gate or "", "seed": seed, "l3_seed": l3, "round_seed": plan.get("round_seed"),
            "failure_classes": ",".join(c or "?" for c in metrics["failure_classes"])})
    return sorted(rows, key=lambda r: (_number(r["batch"]), r["stage"], r["round"]))


def write_csv(path: Path, columns, rows):
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(columns)
        for row in rows:
            writer.writerow([_blank(row.get(column)) for column in columns])


def markdown(columns, rows):
    lines = ["| " + " | ".join(columns) + " |", "|" + "|".join("---" for _ in columns) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(str(_blank(row.get(column))).replace("|", "/") for column in columns) + " |")
    return "\n".join(lines) + "\n"


def summarize(runs_root: Path, out: Path, pattern=r"^qwen4-offline-", until=None, include_running=False) -> dict:
    work = Path(runs_root) / "work"
    batches = batch_rows(work, pattern, until, include_running)
    stages = stage_rows(work, batches)
    counts = {row["batch"]: sum(1 for s in stages if s["batch"] == row["batch"]) for row in batches}
    accepted = {row["batch"]: sum(1 for s in stages if s["batch"] == row["batch"] and s["status"] == "accepted")
                for row in batches}
    for row in batches:
        row["stage_runs"], row["stages_accepted"] = counts[row["batch"]], accepted[row["batch"]]
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    write_csv(out / "batches.csv", BATCH_COLUMNS, batches)
    write_csv(out / "stage_runs.csv", STAGE_COLUMNS, stages)
    (out / "summary.md").write_text("# Batches\n\n" + markdown(BATCH_COLUMNS, batches)
                                    + "\n# Stage runs\n\n" + markdown(STAGE_COLUMNS, stages), encoding="utf-8")
    return {"batches": len(batches), "blocked": sum(1 for r in batches if r["status"] == "blocked"),
            "stage_runs": len(stages), "rows": stages, "batch_rows": batches}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs_root", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--batches", default=r"^qwen4-offline-", help="regular expression selecting batch names")
    parser.add_argument("--until", help="last batch to include (by its trailing number), e.g. qwen4-offline-21")
    parser.add_argument("--include-running", action="store_true")
    args = parser.parse_args(argv)
    if args.out.resolve().is_relative_to(args.runs_root.resolve()):
        parser.error("--out must be outside the archive: the summarizer never writes into it")
    result = summarize(args.runs_root, args.out, args.batches, args.until, args.include_running)
    print(json.dumps({k: result[k] for k in ("batches", "blocked", "stage_runs")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
