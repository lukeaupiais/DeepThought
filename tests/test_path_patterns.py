from fnmatch import fnmatchcase
import unittest

from deepthought.common.path_patterns import matches_any


class MatchesAnyTests(unittest.TestCase):
    def test_answers_as_fnmatchcase_over_every_pattern(self):
        patterns = (
            "src/a.py",
            "src/*.go",
            "docs/?.md",
            "lib/[ab].ts",
            "exact name.txt",
            "a\\b.py",
            "*",
        )
        paths = (
            "src/a.py",
            "src/b.py",
            "src/x.go",
            "src/sub/x.go",
            "docs/a.md",
            "docs/ab.md",
            "lib/a.ts",
            "lib/c.ts",
            "exact name.txt",
            "a\\b.py",
            "",
        )
        for size in range(len(patterns) + 1):
            for chosen in (patterns[:size], tuple(reversed(patterns))[:size]):
                for path in paths:
                    expected = any(fnmatchcase(path, p) for p in chosen)
                    self.assertEqual(matches_any(path, chosen), expected)
                    self.assertEqual(matches_any(path, list(chosen)), expected)
                    self.assertEqual(matches_any(path, iter(chosen)), expected)

    def test_a_long_list_of_names_is_matched_by_lookup(self):
        names = tuple(f"dir/file{n}.go" for n in range(50_000))
        self.assertTrue(all(matches_any(name, names) for name in names[::997]))
        self.assertFalse(matches_any("dir/file.go", names))
