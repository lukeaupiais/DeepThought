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
