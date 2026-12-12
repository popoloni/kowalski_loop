"""Governed L1 coding, L2 verification/rollback, and L3 memory evolution.

All inference is injected through one executor. There are no provider defaults,
USD budgets, subscription waits, or nested supervisor retries in this engine.
"""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict
import fcntl
import os
from pathlib import Path
import shutil

from llmstack.m4.common import LocalError, write_json
from .ledger import Ledger, validate_limits
from .reference import config, prompts, spec, verify
from .reference.util import Audit, digest, read_json, restore, snapshot, tree_hash

# A fresh coding attempt is only started with at least this much run time left (observed attempts take up to ~15 min).
MIN_ATTEMPT_SECONDS = 1200


@contextmanager
def _run_lock(run_dir: Path):
    run_dir.mkdir(parents=True, exist_ok=True)
    path = run_dir / "run.lock"
    if path.is_symlink():
        raise LocalError("Symlinked run lock is refused.")
    with path.open("a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise LocalError("Another controller owns this run directory.", 409) from exc
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
        try:
            yield
        finally:
            # Never unlink an advisory lock: waiters must share the same inode.
            fcntl.flock(handle, fcntl.LOCK_UN)


def _plain_tree(path: Path):
    if path.is_symlink() or any(p.is_symlink() for p in path.rglob("*")):
        raise LocalError("Symlinked project artifacts are refused.", 409)


def _rows(report: dict, ids: list[str]) -> list[dict]:
    rows = report.get("results") if isinstance(report, dict) else None
    if not isinstance(rows, list) or not rows:
        raise verify.VerifierError("Verifier must return a nonempty test matrix.")
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
            raise verify.VerifierError("Invalid test identifier.")
        if row["id"] in seen:
            raise verify.VerifierError("Duplicate test identifier.")
        seen.add(row["id"])
        if row.get("milestone") not in ids or type(row.get("pass")) is not bool:
            raise verify.VerifierError("Unmapped tests or nonboolean verdicts cannot establish acceptance.")
        if row["pass"] and row.get("status", "pass") != "pass":
            raise verify.VerifierError("Contradictory test status.")
    summary = report.get("summary", {})
    if summary and (summary.get("total") != len(rows) or summary.get("passed") != sum(r["pass"] for r in rows)):
        raise verify.VerifierError("Verifier totals contradict its test matrix.")
    return rows


class _Run:
    def __init__(self, cfg, run_dir, executor, limits, observer, verifier):
        self.cfg, self.dir, self.executor = cfg, run_dir, executor
        self.ws = run_dir / "workspace"
        self.state_path = run_dir / "state.json"
        self.observer = observer
        self.verifier = verifier or verify.run
        self.milestones = spec.load(cfg)
        self.ids = [m.id for m in self.milestones]
        self.policy = validate_limits(limits)
        attempt_limit = cfg["budget"]["max_attempts_per_milestone"]
        if type(attempt_limit) is not int or attempt_limit <= 0:
            raise LocalError("Project attempt limit must be a positive integer.")
        self.frozen = {**cfg.frozen(), "seed": tree_hash(cfg.seed) if cfg.seed else None,
                       "limits": digest(self.policy)}
        self.audit = Audit(run_dir / "governance.jsonl")
        if self.state_path.is_symlink():
            raise LocalError("Symlinked state is refused.")
        if self.state_path.exists():
            self.state = read_json(self.state_path)
            if self.state.get("schema_version") != 1 or self.state.get("frozen") != self.frozen:
                raise LocalError("Frozen spec/tests/config/seed/budget changed; resume refused.", 409)
        else:
            if self.ws.is_symlink() or self.ws.exists() and (not self.ws.is_dir() or any(self.ws.iterdir())):
                raise LocalError("Nonempty workspace without controller state is refused.", 409)
            # Managed session setup may create dev_root before the engine starts.
            self.ws.mkdir(exist_ok=True)
            if cfg.seed:
                _plain_tree(cfg.seed)
                restore(cfg.seed, self.ws, cfg.ignore)
            self._install_spec()
            self.state = {"schema_version": 1, "frozen": self.frozen,
                          "status": "running", "steps": {}, "baseline": None,
                          "memory": {"store": None, "log": []},
                          "workspace_sha": tree_hash(self.ws, ignore=cfg.ignore)}
            self.save()
        self.ledger = Ledger(run_dir / "ledger.json", self.policy)

    def save(self):
        write_json(self.state_path, self.state)

    def event(self, event, **data):
        self.audit.append(event, **data)
        if self.observer:
            self.observer(event, data)

    def _install_spec(self):
        for index, source in enumerate(self.cfg.spec_files):
            target = self.ws / ("SPEC.md" if index == 0 else source.name)
            if target.is_symlink():
                raise LocalError("Symlinked specification copy is refused.", 409)
            shutil.copy2(source, target)

    def integrity(self, workspace=None):
        current = {**self.cfg.frozen(), "seed": tree_hash(self.cfg.seed) if self.cfg.seed else None,
                   "limits": digest(self.policy)}
        # Reload disk configuration: Config.raw alone would hide mid-run edits.
        if current != self.frozen or config.load(self.cfg.path).frozen() != self.cfg.frozen():
            raise LocalError("Frozen project inputs changed during the run.", 409)
        ws = workspace or self.ws
        _plain_tree(ws)
        for index, source in enumerate(self.cfg.spec_files):
            target = ws / ("SPEC.md" if index == 0 else source.name)
            if not target.is_file() or target.read_bytes() != source.read_bytes():
                raise LocalError("The workspace specification was modified.", 409)

    def verify(self, workspace, scope, out, *, baseline=False):
        self.integrity(workspace)
        report = self.verifier(self.cfg, workspace, scope, out)
        self.integrity(workspace)
        rows = _rows(report, self.ids)
        matrix = {row["id"]: row["milestone"] for row in rows}
        if baseline:
            if set(matrix.values()) != set(self.ids):
                raise verify.VerifierError("Baseline must exercise every milestone.")
        else:
            expected = {k: v for k, v in self.state["baseline"]["matrix"].items() if v in scope}
            if matrix != expected:
                raise verify.VerifierError("Test IDs/counts/milestone mapping differ from the validated baseline.")
        write_json(out, report)
        self.event("verification", scope=scope, passed=sum(row["pass"] for row in rows),
                   total=len(rows), evidence=str(out), evidence_sha=digest(report))
        return report

    def call(self, role, prompt, workspace, out, timeout_s=None):
        self.integrity()
        out = Path(out)
        if not out.resolve().is_relative_to(self.dir):
            raise LocalError("Role artifacts must stay inside the run directory.")
        out.mkdir(parents=True, exist_ok=True)
        (out / "prompt.md").write_text(prompt, encoding="utf-8")
        record = self.ledger.begin(role, out, timeout_s)
        try:
            self.event("role_started", role=role, out=str(out), reservation=record["id"])
            result = self.executor.run(role, prompt, Path(workspace), out, timeout_s=record["timeout_s"])
            write_json(out / "executor.json", result)
            self.ledger.finish(record, result)
            if result["stop"] == "budget_exhausted":
                raise LocalError("Native admission exhausted the run budget.", 429)
            self.integrity()
            self.event("role_finished", role=role, ok=result["ok"], stop=result["stop"], usage=result["usage"])
            return result
        except BaseException as exc:
            self.ledger.failed(record, exc)
            raise

    def _memory_text(self):
        store = self.state["memory"]["store"]
        if not store:
            return None
        path = Path(store)
        if not path.is_relative_to(self.dir / "memory") or not path.is_dir():
            raise LocalError("Active memory store is missing or outside the run.", 409)
        _plain_tree(path)
        if tree_hash(path) != self.state["memory"].get("store_sha"):
            raise LocalError("Active memory store was modified.", 409)
        text = "\n\n".join(f"## {p.relative_to(path)}\n{p.read_text(encoding='utf-8')}"
                           for p in sorted(path.rglob("*.md")))
        return path.name, text

    def episode(self, ms, scope):
        ep = self.dir / "episodes" / ms.id
        step = self.state["steps"].get(ms.id)
        if step and step["status"] != "running":
            return step
        if not step:
            ep.mkdir(parents=True, exist_ok=True)
            initial = self.verify(self.ws, scope, ep / "initial_verify.json")
            failing = [r for r in initial["results"] if not r["pass"]]
            snapshot(self.ws, ep / "start", self.cfg.ignore)
            step = {"milestone": ms.id, "status": "running", "reason": "", "attempts": 0,
                    "history": [], "best_passed": len(initial["results"]) - len(failing),
                    "best_snapshot": str(ep / "start"), "best_failing": failing,
                    "best_workspace_sha": tree_hash(self.ws, ignore=self.cfg.ignore),
                    "best_evidence": str(ep / "initial_verify.json"), "best_evidence_sha": digest(initial),
                    "total": len(initial["results"]), "strategy": "build", "switches": 0,
                    "repeat_count": 0, "plateau": 0, "previous_fingerprint": None,
                    "active_attempt": None, "memory_store": self.state["memory"]["store"]}
            self.state["steps"][ms.id] = step
            # A later stage can start with an already accepted product. Fresh
            # cumulative verification, rather than another model edit, proves
            # that its earlier milestones still hold in this run.
            if not failing:
                step.update(status="accepted", reason="initial_workspace_verified")
            self.save()
            if step["status"] == "accepted":
                write_json(ep / "episode.json", step)
                self.event("milestone_verified_without_edits", milestone=ms.id,
                           passed=step["best_passed"], total=step["total"])
                return step
        cap = min(self.policy["max_attempts"], self.cfg["budget"]["max_attempts_per_milestone"])
        while step["attempts"] < cap or step["active_attempt"]:
            active = step["active_attempt"]
            if active:
                att = Path(active["artifact_dir"])
                if not (att / "executor.json").is_file() or not self.ledger.settled(att):
                    raise LocalError("Interrupted attempt has no settled result; replay refused.", 503)
                result = read_json(att / "executor.json")
            else:
                if self.ledger.remaining_seconds() < MIN_ATTEMPT_SECONDS:
                    # Never begin a call that the duration budget would cut off mid-request: that leaves native
                    # state uncertain. End the milestone cleanly instead so the caller can recover.
                    step.update(status="escalated", reason="duration_budget_low")
                    self.save()
                    write_json(ep / "episode.json", step)
                    self.event("duration_budget_low", milestone=ms.id, remaining_seconds=round(self.ledger.remaining_seconds()))
                    return step
                n = step["attempts"] + 1
                att = ep / f"attempt_{n:02}"
                att.mkdir()
                focus = [c for c, _ in Counter(r.get("cls", r["id"]) for r in step["best_failing"]).most_common(3)]
                previous = step["history"][-1].get("rejected_candidate") if step["history"] else None
                # Only the immediately preceding rejected candidate belongs to
                # this restored checkpoint. Do not revive stale rejected work
                # after a later candidate has become the best checkpoint.
                feedback_kwargs = {}
                if previous and previous["checkpoint_sha"] == tree_hash(self.ws, ignore=self.cfg.ignore):
                    feedback_kwargs["rejected_candidate"] = previous
                if self.cfg["agent"].get("embed_spec") is True:
                    feedback_kwargs["spec_text"] = self.cfg.spec_files[0].read_text(encoding="utf-8")
                if self.cfg["agent"].get("workspace_map") is True:
                    feedback_kwargs["workspace_text"] = prompts.workspace_map(self.ws)
                prompt = prompts.build(self.cfg, ms, scope, step["strategy"], step["best_failing"],
                                       step["total"], focus, self._memory_text(), **feedback_kwargs)
                step["attempts"] = n
                step["active_attempt"] = {"attempt": n, "artifact_dir": str(att)}
                self.save()
                result = self.call(step["strategy"], prompt, self.ws, att,
                                   timeout_s=self.cfg["agent"]["per_call_timeout_s"])
            report = self.verify(self.ws, scope, att / "verify.json")
            rows = report["results"]
            best_failed = {row["id"] for row in step["best_failing"]}
            # Every pass in the verified checkpoint is protected, including
            # current-milestone checks that already passed in the initial seed.
            # Matrix identity was validated above; a new failure cannot be
            # traded for a larger aggregate pass count.
            failing = [{**r, "regression": r["milestone"] != ms.id or r["id"] not in best_failed}
                       for r in rows if not r["pass"]]
            failed_ids = {row["id"] for row in failing}
            lost_ids = failed_ids - best_failed
            passed = len(rows) - len(failing)
            fingerprint = digest(sorted((r["id"], r.get("message", "")) for r in failing))
            improved = passed > step["best_passed"] and not lost_ids
            candidate_sha = tree_hash(self.ws, ignore=self.cfg.ignore)
            # A changed, independently verified candidate may fix part of a
            # failing criterion without changing its verdict yet. Keep that
            # repair only when every pass/fail verdict matches the checkpoint.
            # This is still a plateau, not acceptance or measured progress.
            retained_equal = (result["ok"] and passed == step["best_passed"]
                              and failed_ids == best_failed
                              and candidate_sha != tree_hash(Path(step["best_snapshot"]), ignore=self.cfg.ignore))
            # Failed executor outcomes never establish acceptance, even if their
            # partially edited product happens to pass tests.
            accepted = result["ok"] and not failing
            checkpoint_updated = result["ok"] and not lost_ids and (improved or retained_equal)
            rejected_candidate = None
            checkpoint_sha = tree_hash(Path(step["best_snapshot"]), ignore=self.cfg.ignore)
            if result["ok"] and not accepted and not checkpoint_updated and candidate_sha != checkpoint_sha:
                rejected_candidate = {
                    "milestone": ms.id, "attempt": step["attempts"], "candidate_sha": candidate_sha,
                    "checkpoint_sha": checkpoint_sha,
                    "evidence_path": (att / "verify.json").relative_to(self.dir).as_posix(),
                    "evidence_sha": digest(report),
                    "lost_ids": [row["id"] for row in failing if row["id"] in lost_ids],
                    "gained_ids": [row["id"] for row in rows
                                   if row["milestone"] == ms.id and row["pass"] and row["id"] in best_failed],
                    "prior_milestone_failures": sum(row["milestone"] != ms.id for row in failing),
                }
                rejected_candidate["prompt_feedback"] = prompts.rejected_candidate_lines(rejected_candidate, failing)
            if checkpoint_updated:
                snapshot(self.ws, att / "snapshot", self.cfg.ignore)
                step.update(best_passed=passed, best_snapshot=str(att / "snapshot"), best_failing=failing,
                            best_workspace_sha=candidate_sha, best_evidence=str(att / "verify.json"),
                            best_evidence_sha=digest(report))
            step["plateau"] = 0 if improved and result["ok"] else step["plateau"] + 1
            step["repeat_count"] = step["repeat_count"] + 1 if fingerprint == step["previous_fingerprint"] else 1
            step["previous_fingerprint"] = fingerprint
            step["history"].append({"attempt": step["attempts"], "strategy": step["strategy"],
                                     "passed": passed, "total": len(rows), "improved": improved,
                                     "retained_equal": retained_equal, "checkpoint_updated": checkpoint_updated,
                                     "candidate_sha": candidate_sha,
                                     "failing": [r["id"] for r in failing],
                                     "regressions": [r["id"] for r in failing if r["regression"]],
                                     "fingerprint": fingerprint, "artifact_dir": str(att),
                                     "executor_summary": result["summary"], "executor_ok": result["ok"],
                                     "usage": result["usage"], "duration_s": result["duration_s"],
                                     "evidence_sha": digest(report)})
            if rejected_candidate is not None:
                step["history"][-1]["rejected_candidate"] = rejected_candidate
            step["active_attempt"] = None
            if accepted:
                step.update(status="accepted", reason="all_tests_passed")
            else:
                restore(Path(step["best_snapshot"]), self.ws, self.cfg.ignore)
                if not result["ok"]:
                    # Contract/transport failures are not ordinary L2 feedback.
                    step.update(status="escalated", reason="executor_failed:" + result["stop"])
                # The project may allow more equal-score candidates within its
                # original budgets. Repeated failure evidence still stops early;
                # a changed message alone never counts as measured progress.
                elif step["repeat_count"] >= 2 or step["plateau"] >= self.cfg["progress"]["plateau_limit"]:
                    if step["switches"] < 1 and step["attempts"] < cap:
                        step.update(strategy="repair", switches=1)
                        self.event("strategy_changed", milestone=ms.id, strategy="repair")
                    else:
                        step.update(status="escalated", reason="stagnation")
            self.state["workspace_sha"] = tree_hash(self.ws, ignore=self.cfg.ignore)
            self.save()
            write_json(ep / "episode.json", step)
            self.event("attempt_verified", milestone=ms.id, attempt=step["attempts"],
                       status=step["status"], passed=passed, total=len(rows), retained_equal=retained_equal)
            if step["status"] != "running":
                return step
        step.update(status="escalated", reason="attempt_budget_exhausted")
        self.save()
        write_json(ep / "episode.json", step)
        return step

    def learn(self, ms, step):
        from . import memory
        entries = self.state["memory"]["log"]
        prior = [e for e in entries if e["milestone"] == ms.id]
        if any(e["status"] == "accepted" for e in prior):
            return True
        for attempt in range(len(prior) + 1, 3):
            old = self.state["memory"]["store"]
            self._memory_text()  # Validate the active store before exposing it.
            previous = next((entry for entry in reversed(entries)
                             if entry["milestone"] == ms.id and entry["status"] in {"rejected", "failed"}), None)
            record = {"milestone": ms.id, "attempt": attempt, "status": "running"}
            entries.append(record)
            self.save()
            result = memory.learn(self.cfg, self.dir, asdict(ms), step["history"],
                                  Path(old) if old else None, self.call,
                                  **({"previous_rejection": dict(previous)} if previous is not None else {}))
            self._memory_text()  # Learning must not mutate the previously active version.
            if not isinstance(result, dict) or result.get("status") not in {"accepted", "rejected", "failed"}:
                raise LocalError("Malformed memory-learning result.", 503)
            record.update(result)
            record.update(milestone=ms.id, attempt=attempt)
            if result["status"] == "accepted":
                candidate = Path(result["candidate_store"]).resolve()
                if not candidate.is_relative_to(self.dir / "memory") or not candidate.is_dir():
                    raise LocalError("Memory candidate is outside the controlled store.", 409)
                _plain_tree(candidate)
                self.state["memory"].update(store=str(candidate), store_sha=tree_hash(candidate))
            self.save()
            self.event("learning_finished", milestone=ms.id, attempt=attempt, status=result["status"])
            if result["status"] == "accepted":
                return True
        return False

    def finish(self, status, reason, *, verify_product=True, resume_product=False):
        final = None
        if verify_product:
            product = self.dir / "product"
            if not resume_product:
                self.integrity()
                snapshot(self.ws, product, self.cfg.ignore)
            try:
                final = self.verify(product, self.ids, self.dir / "final_verify.json")
                if not all(r["pass"] for r in final["results"]):
                    if status == "completed":
                        status, reason = "verification_failed", "final_tests_failed"
            except Exception as exc:
                final = {"error_type": type(exc).__name__, "error": str(exc)}
                if status == "completed":
                    status, reason = "verification_failed", "final_verifier_error"
        self.state.update(status=status, reason=reason)
        summary = {"status": status, "reason": reason, "project": self.cfg["project"],
                   "frozen": self.frozen, "milestones": self.state["steps"],
                   "memory": self.state["memory"], "budget": self.ledger.summary(),
                   "final_verification": final}
        self.save()
        write_json(self.dir / "summary.json", summary)
        self.event("run_finished", status=status, reason=reason)
        return summary

    def run(self):
        try:
            self.ledger.check_safe()
            self.integrity()
            if self.state["status"] == "completed":
                return self.finish("completed", "completed_product_reverified", resume_product=True)
            if self.state["status"] not in {"running", "learning_failed"}:
                return self.finish(self.state["status"], self.state.get("reason", "stopped"), verify_product=False)
            active = any(s.get("active_attempt") for s in self.state["steps"].values())
            if not active and tree_hash(self.ws, ignore=self.cfg.ignore) != self.state["workspace_sha"]:
                raise LocalError("Workspace differs from its durable checkpoint.", 409)
            if self.state["baseline"] is None:
                baseline = self.verify(self.ws, None, self.dir / "baseline_verify.json", baseline=True)
                self.state["baseline"] = {"matrix": {r["id"]: r["milestone"] for r in baseline["results"]},
                                           "evidence_sha": digest(baseline)}
                self.save()
            for index, ms in enumerate(self.milestones):
                step = self.episode(ms, self.ids[:index + 1])
                if step["status"] != "accepted":
                    return self.finish("escalated", f"{ms.id}:{step['reason']}")
                # No coding session exists to learn from when the initial
                # product already satisfies this milestone.
                if step["history"] and self.cfg["memory"]["enabled"] and not self.learn(ms, step):
                    return self.finish("learning_failed", f"{ms.id}:memory_not_adopted")
            return self.finish("completed", "all_milestones_and_learning_accepted")
        except Exception as exc:
            if self.ledger.state.get("pending") or isinstance(exc, LocalError) and exc.status >= 500:
                status = "uncertain"
            elif isinstance(exc, LocalError) and exc.status == 429:
                status = "budget_exhausted"
            elif isinstance(exc, verify.VerifierError):
                status = "verification_failed"
            else:
                status = "blocked"
            # No verifier/model side effects after uncertainty or integrity loss.
            return self.finish(status, str(exc), verify_product=False)


def run_project(project_config: Path, run_dir: Path, executor, *, limits: dict,
                observer=None, verifier=None) -> dict:
    """Run/resume with one exclusive controller; injected verifiers match verify.run.

    Executor.run(role, prompt, workspace, out, timeout_s=...) returns an explicit
    verdict and nonnegative integer input/output/native-call usage. Persistent
    pending roles forbid automatic replay. A completed run still re-verifies its
    saved product. Observer receives (event: str, data: dict).
    """
    original = Path(run_dir).expanduser()
    if original.is_symlink():
        raise LocalError("Symlinked run directory is refused.")
    run_dir = original.resolve()
    cfg = config.load(Path(project_config))
    if cfg["verify"]["in_place"]:
        raise LocalError("Three-loop verification must use a disposable copy.")
    if run_dir == cfg.base or cfg.base.is_relative_to(run_dir):
        raise LocalError("Run directory must not contain frozen project inputs.")
    with _run_lock(run_dir):
        return _Run(cfg, run_dir, executor, limits, observer, verifier).run()
