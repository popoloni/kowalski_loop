"""Shared helpers for the hidden tests. Every failure message names what was called, with which input,
what came back and which criterion it checks: in an agent loop the message is the agent's only view of the test."""
import importlib
import os
import subprocess
import sys
import unittest


def api(name: str):
    try:
        mod = importlib.import_module("wordfreq")
    except Exception as e:  # noqa: BLE001 - any import failure is reported the same way
        raise AssertionError(f"import wordfreq failed with {type(e).__name__}: {e} "
                             "(the package must be the folder wordfreq/ at the workspace root)") from None
    fn = getattr(mod, name, None)
    if fn is None:
        raise AssertionError(f"wordfreq.{name} is not defined: wordfreq/__init__.py must export {name}()")
    return fn


def run_cli(*args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    cwd = os.environ.get("THREELOOP_WORKSPACE", os.getcwd())
    return subprocess.run([sys.executable, "-m", "wordfreq", *args], cwd=cwd, input=stdin, capture_output=True,
                          text=True, encoding="utf-8", timeout=30)


class Case(unittest.TestCase):
    longMessage = False  # the message below replaces unittest's generic "x != y"
