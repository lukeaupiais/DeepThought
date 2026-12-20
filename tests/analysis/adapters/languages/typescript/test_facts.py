"""The TypeScript helper's JSON lines are read line by line on newlines
only: JSON.stringify leaves U+2028, U+2029 and U+0085 raw in strings, and
str.splitlines() would split a record there."""

from pathlib import Path
import json
import subprocess
import tempfile
import unittest
from unittest import mock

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


class HeapSplitTest(unittest.TestCase):
    """A compiler run Node's heap cannot hold is run again with a sized
    heap, then in halves; a file no run holds is left unread, and the
    others' facts are kept."""

    def collect(self, too_big):
        calls = []

        def run_node(argv, *, input, sized=False, **options):
            files = input.split()
            calls.append((len(files), sized))
            if len(files) > 2 or too_big & set(files):
                raise subprocess.CalledProcessError(
                    134, argv, stderr="FATAL ERROR: Reached heap limit"
                )
            lines = [
                json.dumps({"file": f, "start": 0, "end": 1, "value": f}) for f in files
            ]
            return subprocess.CompletedProcess(argv, 0, "\n".join(lines), "")

        with (
            mock.patch.object(facts, "run_node", run_node),
            mock.patch.object(facts, "node", lambda: "node"),
            mock.patch.object(facts, "typescript", lambda: "typescript"),
        ):
            found = facts.collect("/repo", [f"{n}.ts" for n in "abcdefgh"])
        return found, calls

    def test_halves_are_read_when_the_whole_run_runs_out_of_heap(self):
        found, calls = self.collect(set())
        self.assertEqual(sorted(found.values), [f"{n}.ts" for n in "abcdefgh"])
        self.assertEqual(found.unread_files, ())
        # Unsized first, then alone with a sized heap, then in halves.
        self.assertEqual(
            calls[:3],
            [(8, False), (8, facts.SHARED_HEAP_SHARE), (4, facts.SHARED_HEAP_SHARE)],
        )

    def test_a_file_no_run_holds_is_left_unread(self):
        found, _ = self.collect({"c.ts"})
        self.assertEqual(found.unread_files, ("c.ts",))
        self.assertEqual(found.unread_reasons, ("out of Node's heap",))
        self.assertNotIn("c.ts", found.values)
        self.assertEqual(len(found.values), 7)


if __name__ == "__main__":
    unittest.main()
