"""The written code checked against a plan's per-place decisions."""

import unittest

from deepthought.planning.verify import compare


def decl(file, name, start, end, sha):
    return {
        "qn": f"r::{file}::{name}::{start}",
        "file": file,
        "name": name,
        "start": start,
        "end": end,
        "sha": sha,
    }


def place(file, line, name, verdict):
    return {
        "place": f"{file}:{line}",
        "file": file,
        "line": line,
        "name": name,
        "verdict": verdict,
    }


def never_test(path):
    return "test" in (path or "")


class CompareTests(unittest.TestCase):
    def check(self, places, before, after):
        return compare(places, before, after, is_test=never_test)

    def test_each_language_shape(self):
        # Same rule for a Go method, a Python method, a TS function and a JS
        # arrow value: only declaration text and names are read.
        for file, owner, member in (
            ("store/store.go", "Store", "Store.Load"),
            ("app/service.py", "Service", "Service.run"),
            ("web/api.ts", "Api", "Api.get"),
            ("web/util.js", "util", "util.format"),
        ):
            with self.subTest(file=file):
                before = [
                    decl(file, owner, 1, 20, "o1"),
                    decl(file, member, 3, 8, "m1"),
                    decl(file, "other", 22, 25, "x1"),
                ]
                # The member changed and moved down two lines; "other" only moved.
                after = [
                    decl(file, owner, 1, 22, "o2"),
                    decl(file, member, 5, 10, "m2"),
                    decl(file, "other", 24, 27, "x1"),
                ]
                out = self.check(
                    [
                        place(file, 3, member, "change"),
                        place(file, 1, owner, "not_affected"),
                        place(file, 22, "other", "not_affected"),
                    ],
                    before,
                    after,
                )
                self.assertEqual(out["done"], 1)
                self.assertEqual(out["missed"], [])
                # The container changed only through its member: no contradiction.
                self.assertEqual(out["contradicted"], [])
                self.assertEqual(out["kept"], 2)
                self.assertEqual(out["unplanned_changed"], [])

    def test_missed_contradicted_open_and_unplanned(self):
        before = [
            decl("a.go", "f", 1, 3, "f1"),
            decl("a.go", "g", 5, 7, "g1"),
            decl("b.go", "h", 1, 3, "h1"),
            decl("c.go", "k", 1, 3, "k1"),
            decl("d.go", "u", 1, 3, "u1"),
        ]
        after = [
            decl("a.go", "f", 1, 3, "f1"),
            decl("a.go", "g", 5, 8, "g2"),
            decl("b.go", "h", 1, 3, "h2"),
            decl("c.go", "k", 1, 4, "k2"),
            decl("d.go", "u", 1, 3, "u2"),
        ]
        out = self.check(
            [
                place("a.go", 1, "f", "change"),
                place("a.go", 5, "g", "open"),
                place("b.go", 1, "h", "not_affected"),
                place("c.go", 1, "k", "open"),
            ],
            before,
            after,
        )
        self.assertEqual([m["name"] for m in out["missed"]], ["f"])
        # g is undecided in a file the plan changes: counted as a change, done.
        self.assertEqual(out["done"], 1)
        self.assertEqual([c["name"] for c in out["contradicted"]], ["h"])
        self.assertEqual([o["name"] for o in out["open_changed"]], ["k"])
        self.assertEqual(out["unplanned_changed"], ["d.go: u"])

    def test_moved_unchanged_is_missed_and_removed_is_done(self):
        before = [decl("old.ts", "f", 1, 3, "f1"), decl("old.ts", "g", 5, 7, "g1")]
        after = [decl("new.ts", "f", 10, 12, "f1")]
        out = self.check(
            [place("old.ts", 1, "f", "change"), place("old.ts", 5, "g", "change")],
            before,
            after,
        )
        self.assertEqual(
            [(m["name"], m["code"]) for m in out["missed"]], [("f", "moved")]
        )
        self.assertEqual(out["done"], 1)

    def test_tests_are_left_out(self):
        before = [decl("x_test.go", "TestX", 1, 3, "t1")]
        after = [decl("x_test.go", "TestX", 1, 3, "t2")]
        out = self.check(
            [place("x_test.go", 1, "TestX", "not_affected")], before, after
        )
        self.assertEqual(out["contradicted"], [])
        self.assertEqual(out["unplanned_changed"], [])

    def test_same_name_twice_in_a_file_matches_by_text(self):
        before = [decl("a.py", "f", 1, 3, "s1"), decl("a.py", "f", 10, 12, "s2")]
        after = [decl("a.py", "f", 1, 3, "s1"), decl("a.py", "f", 10, 13, "s3")]
        out = self.check(
            [place("a.py", 1, "f", "not_affected"), place("a.py", 10, "f", "change")],
            before,
            after,
        )
        self.assertEqual(out["contradicted"], [])
        self.assertEqual(out["done"], 1)


if __name__ == "__main__":
    unittest.main()
