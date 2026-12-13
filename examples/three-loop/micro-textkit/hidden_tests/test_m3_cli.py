"""M3 — Command line. Input files are written to a temporary folder outside the workspace."""
import tempfile
from pathlib import Path

from _support import Case, run_cli

TEXT = "the quick brown fox jumps over the lazy dog\n"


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
        shown = " ".join(["python3 -m textkit", *args])
        self.assertEqual(p.returncode, 0, f"`{shown}` exited with status {p.returncode}, expected 0 ({ac}); stderr: {p.stderr[-300:]!r}")
        self.assertEqual(p.stdout, stdout, f"`{shown}` printed {p.stdout!r} on stdout, expected {stdout!r} ({ac})")

    def test_ac_3_1_slug(self):
        self.expect(["slug", "Hello", "Wörld!"], "hello-world\n", "AC-3.1: arguments are joined with a space, then slugified")
        self.expect(["slug", "---"], "\n", "AC-3.1: an empty slug prints just a newline")

    def test_ac_3_2_wrap_width(self):
        self.expect(["wrap", "--width", "15", str(self.file)], "the quick brown\nfox jumps over\nthe lazy dog\n",
                    "AC-3.2: --width N wraps the file at N characters")

    def test_ac_3_2_wrap_default_and_stdin(self):
        self.expect(["wrap", str(self.file)], "the quick brown fox jumps over the lazy\ndog\n", "AC-3.2: the default width is 40")
        self.expect(["wrap", "--width", "15", "-"], "the quick brown\nfox jumps over\nthe lazy dog\n", "AC-3.2: FILE `-` reads standard input",
                    stdin=TEXT)

    def test_ac_3_3_errors(self):
        missing = str(Path(self.tmp.name) / "missing.txt")
        p = run_cli("wrap", missing)
        self.assertEqual((p.returncode, p.stdout), (2, ""), f"`wrap {missing}` exited {p.returncode} with stdout {p.stdout!r}, expected exit 2 and no stdout (AC-3.3)")
        self.assertIn(f"textkit: cannot read {missing}", p.stderr, f"stderr was {p.stderr[-200:]!r}, expected `textkit: cannot read FILE` (AC-3.3)")
        q = run_cli("frobnicate")
        self.assertEqual(q.returncode, 2, f"`frobnicate` exited {q.returncode}, expected 2 (AC-3.3: unknown subcommand)")
