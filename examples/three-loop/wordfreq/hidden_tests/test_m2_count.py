"""M2 — Counting."""
from _support import Case, api


class TestCount(Case):
    def test_ac_2_1_count(self):
        count = api("count")
        for text, expected in [("a b a", {"a": 2, "b": 1}), ("", {}), ("Hi hi HI", {"hi": 3})]:
            got = count(text)
            self.assertEqual(got, expected, f"count({text!r}) returned {got!r}, expected {expected!r} (AC-2.1)")

    def test_ac_2_2_top_order(self):
        top = api("top")
        cases = [
            (("b a b c a b", 2), [("b", 3), ("a", 2)], "AC-2.2: highest count first, at most n pairs"),
            (("z y x y z", 3), [("y", 2), ("z", 2), ("x", 1)], "AC-2.2: equal counts in alphabetical order"),
            (("one two", 10), [("one", 1), ("two", 1)], "AC-2.2: fewer words than n returns them all"),
        ]
        for args, expected, ac in cases:
            got = top(*args)
            self.assertEqual(got, expected, f"top{args!r} returned {got!r}, expected {expected!r} ({ac})")

    def test_ac_2_2_non_positive_n(self):
        top = api("top")
        for n in (0, -3):
            got = top("a a b", n)
            self.assertEqual(got, [], f"top('a a b', {n}) returned {got!r}, expected [] (AC-2.2: n <= 0 gives [])")

    def test_ac_2_3_ignore(self):
        count, top = api("count"), api("top")
        got = count("The cat the", ignore={"THE"})
        self.assertEqual(got, {"cat": 1}, f"count('The cat the', ignore={{'THE'}}) returned {got!r}, expected {{'cat': 1}} "
                                          "(AC-2.3: ignored words compare without regard to case)")
        got = top("a a b", 5, ignore=["A"])
        self.assertEqual(got, [("b", 1)], f"top('a a b', 5, ignore=['A']) returned {got!r}, expected [('b', 1)] (AC-2.3)")
        got = count("x y x", ignore=(w for w in ["y"]))
        self.assertEqual(got, {"x": 2}, f"count('x y x', ignore=<generator of 'y'>) returned {got!r}, expected {{'x': 2}} "
                                        "(AC-2.3: ignore accepts any iterable)")
