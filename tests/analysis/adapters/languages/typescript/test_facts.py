"""The TypeScript helper's JSON lines are read line by line on newlines
only: JSON.stringify leaves U+2028, U+2029 and U+0085 raw in strings, and
str.splitlines() would split a record there."""

from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.adapters.languages.typescript import facts
from typescript_ready import needs_typescript

SEPARATED = "a\u2028b\u2029c\u0085d"


@needs_typescript
class LineSeparatorTest(unittest.TestCase):
    def test_a_constant_holding_line_separators_is_read(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "a.ts").write_text(
                f'export const SEP = "{SEPARATED}";\n'
                "export function f() { return SEP; }\n",
                encoding="utf-8",
            )
            found = facts.collect(root, ["a.ts"])
        self.assertIn(SEPARATED, found.values["a.ts"].values())


if __name__ == "__main__":
    unittest.main()
