"""Reading a JavaScript project's package files."""

from pathlib import Path
import tempfile
import unittest

from deepthought.common.npm import enclosing_directories, read_json


class NpmTest(unittest.TestCase):
    def test_enclosing_directories_climb_to_the_root(self):
        root = Path("/repo")
        self.assertEqual(
            list(enclosing_directories(root, "packages/api/src/schema.prisma")),
            [
                root / "packages/api/src",
                root / "packages/api",
                root / "packages",
                root,
            ],
        )
        self.assertEqual(list(enclosing_directories(root, "schema.prisma")), [root])

    def test_unreadable_json_is_none(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch, "package.json")
            self.assertIsNone(read_json(path))
            path.write_text("{not json")
            self.assertIsNone(read_json(path))
            path.write_text('{"version": "1.2.3"}')
            self.assertEqual(read_json(path), {"version": "1.2.3"})


if __name__ == "__main__":
    unittest.main()
