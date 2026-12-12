"""Independent verification: run the hidden tests against a throwaway copy of the workspace.

Any test runner works if it writes JUnit XML (pytest --junitxml, Jest/Vitest reporters, go-junit-report,
Maven Surefire, Gradle) or the small JSON format below. Every test is mapped to a milestone by a regular
expression over its file, class and name, so the controller can tell new failures from regressions.

JSON format: {"results": [{"id": "...", "milestone": "M2", "pass": false, "message": "...", "details": "..."}]}
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from .util import read_json, write_json

RUNNER = Path(__file__).with_name("junit_unittest.py")


class VerifierError(RuntimeError):
    pass


def _expand(value: str, ctx: dict) -> str:
    for k, v in ctx.items():
        value = value.replace("{" + k + "}", str(v))
    return value


def _milestone(regex: re.Pattern, *fields: str) -> str | None:
    m = regex.search(" ".join(f for f in fields if f))
    return m.group(1).upper() if m else None


def parse_junit(path: Path, regex: re.Pattern, detail_lines: int) -> list[dict]:
    rows = []
    for tc in ET.parse(path).getroot().iter("testcase"):
        classname, name, file = tc.get("classname", ""), tc.get("name", ""), tc.get("file", "")
        bad = next((c for c in tc if c.tag in ("failure", "error", "skipped")), None)
        message, details = "", ""
        if bad is not None:
            text = (bad.text or "").strip()
            message = (bad.get("message") or (text.splitlines() or [bad.tag])[0]).strip()
            if bad.tag == "skipped" and not message.startswith("skipped"):
                message = "skipped: " + message
            details = "\n".join(text.splitlines()[-detail_lines:]) if detail_lines else ""
        rows.append({"id": f"{classname}.{name}" if classname else name, "milestone": _milestone(regex, file, classname, name),
                     "pass": bad is None, "status": "pass" if bad is None else bad.tag, "cls": classname or file,
                     "message": message[:600], "details": details[:3000]})
    return rows


def parse_json(path: Path, regex: re.Pattern) -> list[dict]:
    rows = []
    for r in read_json(path)["results"]:
        ms = r.get("milestone") or _milestone(regex, r["id"])
        rows.append({"id": r["id"], "milestone": ms.upper() if ms else None, "pass": bool(r["pass"]),
                     "status": "pass" if r["pass"] else "failure", "cls": r.get("cls", r["id"].rsplit(".", 1)[0]),
                     "message": str(r.get("message", ""))[:600], "details": str(r.get("details", ""))[:3000]})
    return rows


def run(cfg, workspace: Path, scope: list[str] | None, out: Path) -> dict:
    """Run the hidden tests; keep the results of the milestones in scope (None = all) plus unmapped tests."""
    v = cfg["verify"]
    regex = re.compile(v["milestone_from"])
    out.parent.mkdir(parents=True, exist_ok=True)
    artifacts = out.parent.resolve()
    with tempfile.TemporaryDirectory(prefix="threeloop-verify-") as tmp:
        tmp = Path(tmp)
        ws = workspace
        if not v["in_place"]:
            ws = tmp / "workspace"
            shutil.copytree(workspace, ws, ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache"))
        report = tmp / ("report.xml" if v["report"] == "junit" else "report.json")
        ctx = {"python": sys.executable, "unittest_runner": RUNNER, "tests": cfg.tests, "report": report,
               "workspace": ws, "milestones": ",".join(scope or []), "artifacts": artifacts}
        cmd = [_expand(str(a), ctx) for a in v["command"]]
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", THREELOOP_WORKSPACE=str(ws),
                   THREELOOP_MILESTONES=ctx["milestones"], **{k: _expand(str(x), ctx) for k, x in v["env"].items()})
        try:
            p = subprocess.run(cmd, cwd=ws, env=env, capture_output=True, text=True, timeout=v["timeout_s"])
        except (OSError, subprocess.TimeoutExpired) as e:
            raise VerifierError(f"verification command failed to run: {e}") from e
        (out.parent / "verify_log.txt").write_text(f"$ {' '.join(cmd)}\nexit {p.returncode}\n\n{p.stdout[-20000:]}\n{p.stderr[-20000:]}",
                                                    encoding="utf-8")
        if not report.exists():
            raise VerifierError(f"no test report written (exit {p.returncode}): {p.stderr[-400:]}")
        try:
            rows = (parse_junit(report, regex, cfg["progress"]["feedback_detail_lines"]) if v["report"] == "junit"
                    else parse_json(report, regex))
        except (ET.ParseError, KeyError, ValueError) as e:
            raise VerifierError(f"unreadable test report: {e}") from e
    if not rows:
        raise VerifierError("the test report contains no tests")
    for r in rows:  # never hand the agent a path to the hidden tests or to the throwaway copy
        for k in ("message", "details"):
            r[k] = r[k].replace(str(cfg.tests), "<tests>").replace(str(ws), "<workspace>")
    in_scope = [r for r in rows if scope is None or r["milestone"] is None or r["milestone"] in scope]
    by_ms = {}
    for r in rows:
        k = r["milestone"] or "unmapped"
        by_ms.setdefault(k, {"passed": 0, "total": 0})
        by_ms[k]["total"] += 1
        by_ms[k]["passed"] += r["pass"]
    result = {"results": in_scope, "scope": scope,
              "summary": {"passed": sum(r["pass"] for r in in_scope), "total": len(in_scope),
                          "unmapped": sum(r["milestone"] is None for r in rows), "by_milestone": by_ms}}
    write_json(out, result)
    return result
