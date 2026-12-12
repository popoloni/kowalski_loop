"""M3 — Command line. Input files are written to a temporary folder outside the workspace."""
import json
import tempfile
from pathlib import Path

from _support import Case, run_cli

TEXT = "a b c d e f g h i j k l a b c a b a\nThe the THE end\n"


class TestCli(Case):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.file = Path(cls.tmp.name) / "input.txt"
        cls.file.write_text(TEXT, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def expect(self, args, stdout, ac, stdin=None):
        p = run_cli(*args, stdin=stdin)
        shown = " ".join(["python3 -m wordfreq", *args])
        self.assertEqual(p.returncode, 0, f"`{shown}` exited with status {p.returncode}, expected 0 ({ac}); stderr: {p.stderr[-300:]!r}")
        self.assertEqual(p.stdout, stdout, f"`{shown}` printed {p.stdout!r} on stdout, expected {stdout!r} ({ac})")

    def test_ac_3_1_default_top_10(self):
        lines = ["a\t4", "b\t3", "the\t3", "c\t2", "d\t1", "e\t1", "end\t1", "f\t1", "g\t1", "h\t1"]
        self.expect([str(self.file)], "\n".join(lines) + "\n", "AC-3.1: top 10 by default, one `word<TAB>count` per line")

    def test_ac_3_1_top_n(self):
        self.expect(["--top", "2", str(self.file)], "a\t4\nb\t3\n", "AC-3.1: --top N limits the lines")

    def test_ac_3_2_json(self):
        p = run_cli("--json", "--top", "3", str(self.file))
        try:
            got = json.loads(p.stdout)
        except json.JSONDecodeError:
            self.fail(f"`python3 -m wordfreq --json --top 3 FILE` printed {p.stdout[:200]!r}, which is not one JSON value (AC-3.2)")
        expected = [{"word": "a", "count": 4}, {"word": "b", "count": 3}, {"word": "the", "count": 3}]
        self.assertEqual(got, expected, f"--json printed {got!r}, expected {expected!r} (AC-3.2: array of {{word, count}} objects)")

    def test_ac_3_3_repeated_ignore(self):
        self.expect(["--top", "2", "--ignore", "a", "--ignore", "THE", str(self.file)], "b\t3\nc\t2\n",
                    "AC-3.3: --ignore may be repeated and compares without regard to case")

    def test_ac_3_4_stdin(self):
        self.expect(["--top", "1", "-"], "x\t2\n", "AC-3.4: FILE '-' reads standard input", stdin="x y x\n")

    def test_ac_3_5_unreadable_file(self):
        missing = str(Path(self.tmp.name) / "missing.txt")
        p = run_cli(missing)
        shown = f"python3 -m wordfreq {missing}"
        self.assertEqual(p.returncode, 2, f"`{shown}` exited with status {p.returncode}, expected 2 (AC-3.5)")
        self.assertEqual(p.stdout, "", f"`{shown}` printed {p.stdout!r} on stdout, expected nothing (AC-3.5)")
        self.assertEqual(p.stderr.strip(), f"wordfreq: cannot read {missing}",
                         f"`{shown}` printed {p.stderr.strip()!r} on stderr, expected 'wordfreq: cannot read {missing}' (AC-3.5)")
