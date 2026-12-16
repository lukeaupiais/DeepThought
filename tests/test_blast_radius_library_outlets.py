import asyncio
import unittest
from unittest import mock

from deepthought.query import blast_radius


def _row(packages):
    return {
        "id": "h",
        "data": False,
        "calls": [{"line": 10, "use": None, "unresolved": True}],
        "returns": [],
        "packages": packages,
        "handler": False,
    }


async def _outlets(row):
    async def rows(_tx, _query, **_kw):
        return [row]

    with mock.patch.object(blast_radius, "_rows", rows):
        return await blast_radius._library_outlets(
            None, {"h": {10}}, False, {"h": {"file": "a.go"}}, {}
        )


class LibraryOutletTests(unittest.TestCase):
    def test_line_calling_a_logger_and_another_library_is_not_only_observed(self):
        found = asyncio.run(
            _outlets(
                _row(
                    [
                        {"ecosystem": "go", "name": "go.uber.org/zap", "lines": [10]},
                        {"ecosystem": "go", "name": "example.com/mail", "lines": [10]},
                    ]
                )
            )
        )
        self.assertEqual(len(found), 1)
        self.assertIsNone(found[0][-1])

    def test_logger_only_line_is_observed(self):
        found = asyncio.run(
            _outlets(
                _row([{"ecosystem": "go", "name": "go.uber.org/zap", "lines": [10]}])
            )
        )
        self.assertEqual(found[0][-1], "logging")

    def test_package_without_ecosystem(self):
        found = asyncio.run(
            _outlets(
                _row(
                    [
                        {"ecosystem": None, "name": "b", "lines": [10]},
                        {"ecosystem": "go", "name": "a", "lines": [10]},
                    ]
                )
            )
        )
        self.assertEqual(found[0][1], ("b", "a"))


if __name__ == "__main__":
    unittest.main()


class SharedPieceTests(unittest.TestCase):
    def test_shared_code_the_subject_uses_is_named_least_used_first(self):
        async def rows(tx, query, **parameters):
            self.assertIs(query, blast_radius._SHARED_PIECES)
            return [
                {"name": "rowClass", "file": "ui/rows.ts", "line": 7, "users": 1},
                {
                    "name": "cellCase",
                    "file": "ui/table.test.tsx",
                    "line": 2,
                    "users": 3,
                },
                {"name": "TableCell", "file": "ui/table.tsx", "line": 4, "users": 9},
            ]

        with mock.patch.object(blast_radius, "_rows", rows):
            shown = asyncio.run(blast_radius._shared_pieces(None, ["d"], "r", "s"))
        # Tests are left out.
        self.assertEqual(
            shown,
            [
                "ui/rows.ts:7 rowClass (used from 1 other file)",
                "ui/table.tsx:4 TableCell (used from 9 other files)",
            ],
        )
