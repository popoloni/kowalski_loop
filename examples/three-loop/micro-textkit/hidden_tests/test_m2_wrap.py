"""M2 — Wrapping."""
from _support import Case, api


class TestWrap(Case):
    def check(self, text, width, expected, ac):
        got = api("wrap")(text, width)
        self.assertEqual(got, expected, f"wrap({text!r}, {width}) returned {got!r}, expected {expected!r} ({ac})")

    def test_ac_2_1_greedy(self):
        self.check("the quick brown fox", 10, ["the quick", "brown fox"], "AC-2.1: greedy lines of at most `width` characters")
        self.check("aa bb cc", 5, ["aa bb", "cc"], "AC-2.1: a line takes as many words as fit")
        self.check("one", 3, ["one"], "AC-2.1: a word that exactly fits stays on its line")

    def test_ac_2_2_long_words(self):
        self.check("a extraordinarily b", 5, ["a", "extraordinarily", "b"], "AC-2.2: a too-long word is alone and not split")

    def test_ac_2_3_whitespace(self):
        self.check("a\n\nb   c", 3, ["a b", "c"], "AC-2.3: newlines and repeated whitespace are ordinary whitespace")

    def test_ac_2_4_edges(self):
        self.check("", 10, [], "AC-2.4: no words, no lines")
        self.check(" \n\t ", 10, [], "AC-2.4: whitespace only gives no lines")
        for width in (0, -3):
            with self.assertRaises(ValueError, msg=f"wrap('a', {width}) did not raise ValueError (AC-2.4)"):
                api("wrap")("a", width)
