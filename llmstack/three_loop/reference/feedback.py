"""Lint the hidden tests' failure messages: in an agent loop, a failure message is a prompt.

The heuristic flags messages that an agent cannot act on: too short, naming no field, function or input,
or a bare comparison such as `3 != 4` that says what differs but not what was measured. It is a filter
for human review, not a guarantee: read every message it does not flag, too.
"""
from __future__ import annotations

import re

NAMES = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+|[A-Za-z_]\w*\(|`[^`]+`|'[^']+'|\"[^\"]+\"|\b[A-Za-z_]+_[A-Za-z_]\w*\b")
BARE = re.compile(r"^\s*(?:AssertionError:\s*)?(?:assert\s+)?[^\s]+\s*(?:!=|==|<=|>=|<|>|is not|not in|in)\s*[^\s]+\s*$")


def lint_message(message: str) -> list[str]:
    first = (message or "").strip().splitlines()[0] if (message or "").strip() else ""
    reasons = []
    if len(first) < 15:
        reasons.append("too short to act on")
    if not NAMES.search(first):
        reasons.append("names no field, function or input")
    if BARE.match(first):
        reasons.append("bare comparison: says what differs, not what was measured")
    return reasons


def lint_results(rows: list[dict]) -> list[dict]:
    return [{"id": r["id"], "milestone": r["milestone"], "message": r["message"][:200], "reasons": reasons}
            for r in rows if not r["pass"] for reasons in [lint_message(r["message"])] if reasons]


UNARY = {"assertTrue", "assertFalse", "assertIsNone", "assertIsNotNone"}
BINARY = {"assertEqual", "assertNotEqual", "assertIs", "assertIsNot", "assertIn", "assertNotIn", "assertIsInstance",
          "assertNotIsInstance", "assertGreater", "assertGreaterEqual", "assertLess", "assertLessEqual",
          "assertCountEqual", "assertListEqual", "assertDictEqual", "assertSetEqual", "assertTupleEqual",
          "assertSequenceEqual", "assertMultiLineEqual", "assertRegex", "assertNotRegex"}


def lint_python_tests(folder) -> list[dict]:
    """Static check of Python test files: every assertion should carry its own message."""
    import ast
    from pathlib import Path
    out = []
    for f in sorted(Path(folder).rglob("*.py")):
        try:
            tree = ast.parse(f.read_text(encoding="utf-8"), filename=str(f))
        except SyntaxError as e:
            out.append({"file": str(f.relative_to(folder)), "line": e.lineno, "reason": "syntax error"})
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Assert) and node.msg is None:
                out.append({"file": str(f.relative_to(folder)), "line": node.lineno, "reason": "assert without a message"})
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                name = node.func.attr
                arity = 1 if name in UNARY else 2 if name in BINARY else None
                if arity and len(node.args) <= arity and not any(k.arg == "msg" for k in node.keywords):
                    out.append({"file": str(f.relative_to(folder)), "line": node.lineno, "reason": f"{name} without msg"})
    return out
