"""M1 — Tokenizer."""
from _support import Case, api


class TestTokenize(Case):
    def check(self, text, expected, ac):
        got = api("tokenize")(text)
        self.assertEqual(got, expected, f"tokenize({text!r}) returned {got!r}, expected {expected!r} ({ac})")

    def test_ac_1_1_lowercase(self):
        self.check("Hello World", ["hello", "world"], "AC-1.1: words are lower-cased")
        self.check("ÉCOLE Été", ["école", "été"], "AC-1.1: lower-casing applies to every alphabet")

    def test_ac_1_2_separators(self):
        self.check("e-mail: x2, 3d!", ["e", "mail", "x2", "3d"], "AC-1.2: runs of letters and digits; anything else separates")
        self.check("naïve café", ["naïve", "café"], "AC-1.2: letters of any alphabet belong to words")
        self.check("snake_case\ttab\nline", ["snake", "case", "tab", "line"], "AC-1.2: underscore, tab and newline separate")

    def test_ac_1_3_apostrophes(self):
        self.check("Don't 'quote' rock'n'roll", ["don't", "quote", "rock'n'roll"],
                   "AC-1.3: an apostrophe between two letters stays in the word, any other separates")
        self.check("dogs' toys", ["dogs", "toys"], "AC-1.3: a trailing apostrophe separates")
        self.check("90's", ["90", "s"], "AC-1.3: an apostrophe after a digit separates (a letter must be on both sides)")

    def test_ac_1_3_typographic_apostrophe(self):
        self.check("Don’t o’clock", ["don't", "o'clock"], "AC-1.3: ’ (U+2019) is an apostrophe and is returned as '")

    def test_ac_1_4_no_words(self):
        for text in ["", "   ", "... --- !!!", "''"]:
            self.check(text, [], "AC-1.4: a text without letters or digits gives []")
