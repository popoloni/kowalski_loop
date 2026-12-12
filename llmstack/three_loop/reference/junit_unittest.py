"""Run unittest discovery on a hidden-tests folder and write a JUnit XML report (standard library only).

Usage: python3 junit_unittest.py --tests DIR --out report.xml [--pattern "test*.py"]

The current directory (the throwaway copy of the workspace) goes first on sys.path, so the tests import the
project under test. Failing tests are reported in the XML; the exit code is 0 whenever the report was written.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
import unittest
import xml.etree.ElementTree as ET


class Collector(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.cases, self._t0 = [], {}

    def startTest(self, test):
        super().startTest(test)
        self._t0[test.id()] = time.time()

    def _add(self, test, kind, err=None, reason=None):
        dur = time.time() - self._t0.get(test.id(), time.time())
        text = self._exc_info_to_string(err, test) if err else (reason or "")
        msg = (str(err[1]) if err else reason or "").strip()
        if err and not msg:
            msg = err[0].__name__
        self.cases.append((test, kind, msg, text, dur))

    def addSuccess(self, test):
        self._add(test, "pass")

    def addFailure(self, test, err):
        self._add(test, "failure", err)

    def addError(self, test, err):
        self._add(test, "error", err)

    def addSkip(self, test, reason):
        self._add(test, "skipped", reason=f"skipped: {reason}")

    def addExpectedFailure(self, test, err):
        self._add(test, "pass")

    def addUnexpectedSuccess(self, test):
        self._add(test, "failure", reason="unexpected success")

    def addSubTest(self, test, subtest, err):
        if err is not None:
            kind = "failure" if issubclass(err[0], test.failureException) else "error"
            self._add(subtest, kind, err)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tests", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--pattern", default="test*.py")
    a = ap.parse_args(argv)
    tests = os.path.abspath(a.tests)
    sys.path[:0] = [os.getcwd(), tests]
    suite = unittest.defaultTestLoader.discover(tests, pattern=a.pattern, top_level_dir=tests)
    result = Collector()
    t0 = time.time()
    suite.run(result)
    root = ET.Element("testsuites")
    counts = {k: sum(c[1] == k for c in result.cases) for k in ("failure", "error", "skipped")}
    ts = ET.SubElement(root, "testsuite", name="hidden", tests=str(len(result.cases)), failures=str(counts["failure"]),
                       errors=str(counts["error"]), skipped=str(counts["skipped"]), time=f"{time.time() - t0:.3f}")
    for test, kind, msg, text, dur in result.cases:
        tid = test.id()
        classname, _, name = tid.rpartition(".")
        mod = sys.modules.get(type(test).__module__)
        file = os.path.relpath(mod.__file__, tests) if getattr(mod, "__file__", None) else ""
        tc = ET.SubElement(ts, "testcase", classname=classname or tid, name=name or tid, file=file, time=f"{dur:.3f}")
        if kind != "pass":
            el = ET.SubElement(tc, kind, message=msg[:2000], type=kind)
            el.text = text[-8000:]
    ET.ElementTree(root).write(a.out, encoding="utf-8", xml_declaration=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
