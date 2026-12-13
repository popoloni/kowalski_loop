"""M1 — Slugs."""
from _support import Case, api


class TestSlugify(Case):
    def check(self, text, expected, ac):
        got = api("slugify")(text)
        self.assertEqual(got, expected, f"slugify({text!r}) returned {got!r}, expected {expected!r} ({ac})")

    def test_ac_1_1_lowercase(self):
        self.check("Hello World", "hello-world", "AC-1.1: the result is lower-case")
        self.check("ABC", "abc", "AC-1.1: the result is lower-case")

    def test_ac_1_2_separators(self):
        self.check("  Rock & Roll!! ", "rock-roll", "AC-1.2: a run of other characters is one hyphen, none at the ends")
        self.check("a--b__c", "a-b-c", "AC-1.2: hyphens and underscores are separators too")
        self.check("x2 y3", "x2-y3", "AC-1.2: digits are kept")

    def test_ac_1_3_accents(self):
        self.check("naïve café", "naive-cafe", "AC-1.3: accents are removed (NFKD, combining marks dropped)")
        self.check("Crème Brûlée", "creme-brulee", "AC-1.3: accents are removed (NFKD, combining marks dropped)")
        self.check("日本語", "", "AC-1.3: characters that stay non-ASCII are separators")

    def test_ac_1_4_empty(self):
        self.check("", "", "AC-1.4: the empty text gives the empty slug")
        self.check("!!! ---", "", "AC-1.4: a text without letters or digits gives the empty slug")
