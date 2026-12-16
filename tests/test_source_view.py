"""The viewer's code pane: source text read from a --source directory."""

from hashlib import sha256
from pathlib import Path
import tempfile
import unittest

from deepthought.apps.viewer.source_view import read_source, source_roots


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        (self.root / "src").mkdir()
        self.text = "one\ntwo\nthree\n"
        (self.root / "src" / "a.py").write_text(self.text)
        self.sha = sha256(self.text.encode()).hexdigest()

    def tearDown(self):
        self.tmp.cleanup()

    def test_reads_lines_and_says_whether_the_file_is_the_indexed_one(self):
        answer = read_source(self.root, "src/a.py", self.sha)
        self.assertEqual(answer["lines"], ["one", "two", "three"])
        self.assertEqual((answer["first"], answer["total"]), (1, 3))
        self.assertTrue(answer["available"])
        self.assertFalse(answer["changed"])
        self.assertTrue(read_source(self.root, "src/a.py", "0" * 64)["changed"])

    def test_reads_a_range(self):
        answer = read_source(self.root, "src/a.py", self.sha, 2, 3)
        self.assertEqual((answer["first"], answer["lines"]), (2, ["two", "three"]))

    def test_never_reads_outside_the_directory(self):
        outside = self.root.parent / "outside.txt"
        for path in ("../outside.txt", "/etc/passwd", "src/missing.py"):
            with self.subTest(path=path):
                answer = read_source(self.root, path, None)
                self.assertFalse(answer["available"])
                self.assertEqual(answer["lines"], [])
        self.assertFalse(outside.exists())

    def test_without_a_source_directory_it_says_how_to_add_one(self):
        answer = read_source(None, "src/a.py", self.sha)
        self.assertFalse(answer["available"])
        self.assertIn("--source", answer["reason"])

    def test_source_roots(self):
        roots = source_roots([str(self.root), f"shop={self.root / 'src'}"])
        self.assertEqual(roots, {None: self.root, "shop": self.root / "src"})
        with self.assertRaises(ValueError):
            source_roots([str(self.root / "nope")])
