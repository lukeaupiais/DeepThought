"""Declarations of one file or directory, grouped once per analysis."""

import unittest
from dataclasses import dataclass

from deepthought.core.definition_files import in_directory, in_file


@dataclass(frozen=True)
class D:
    file: str
    name: str


class DefinitionFilesTests(unittest.TestCase):
    def test_groups_answer_as_filtering_does_in_order(self):
        definitions = (
            D("a/x.go", "1"),
            D("b.go", "2"),
            D("a/y.go", "3"),
            D("a/x.go", "4"),
            D("a/b/z.go", "5"),
        )
        for file in ("a/x.go", "b.go", "a/b/z.go", "missing.go"):
            self.assertEqual(
                in_file(definitions, file),
                [d for d in definitions if d.file == file],
            )
        for directory in ("a", "", "a/b", "c"):
            self.assertEqual(
                in_directory(definitions, directory),
                [d for d in definitions if d.file.rpartition("/")[0] == directory],
            )
        # Callers may change what they get without changing the groups.
        in_file(definitions, "a/x.go").clear()
        self.assertEqual(len(in_file(definitions, "a/x.go")), 2)

    def test_another_tuple_or_a_list_is_answered_for_itself(self):
        first = (D("a.go", "1"),)
        second = (D("a.go", "2"), D("a.go", "3"))
        self.assertEqual(in_file(first, "a.go"), list(first))
        self.assertEqual(in_file(second, "a.go"), list(second))
        self.assertEqual(in_file(list(second), "a.go"), list(second))
        self.assertEqual(in_directory([D("a/b.go", "4")], "a"), [D("a/b.go", "4")])


if __name__ == "__main__":
    unittest.main()
