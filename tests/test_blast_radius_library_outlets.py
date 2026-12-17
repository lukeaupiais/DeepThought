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
            shown, _ = asyncio.run(blast_radius._shared_pieces(None, ["d"], "r", "s"))
        # Tests are left out.
        self.assertEqual(
            shown,
            [
                "ui/rows.ts:7 rowClass (used from 1 other file)",
                "ui/table.tsx:4 TableCell (used from 9 other files)",
            ],
        )


class LikelyFixPlaceTests(unittest.TestCase):
    def test_lists_then_shared_code_then_reached_files_history_ties(self):
        nodes = {
            "s": {"file": "app/route.ts", "start_line": 3, "name": "route"},
            "a": {"file": "app/handler.ts", "start_line": 9, "name": "handle"},
            "b": {"file": "app/other.ts", "start_line": 2, "name": "other"},
            "c": {"file": "app/handler.test.ts", "start_line": 1, "name": "t"},
            "d": {"file": "app/cold.ts", "start_line": 4, "name": "cold"},
        }
        depth = {"s": 0, "a": 1, "b": 2, "c": 1, "d": 3}
        listed = [
            {
                "file": "app/routes.ts",
                "line": 5,
                "subject": "/new",
                "siblings": ["/a", "/b"],
            }
        ]
        shared = [{"file": "ui/cell.tsx", "line": 4, "name": "Cell", "users": 2}]
        asked = {}

        async def rows(tx, query, **parameters):
            self.assertIs(query, blast_radius._CHANGED_WITH_REACHED)
            asked.update(parameters)
            return [
                {
                    "file": "app/other.ts",
                    "weight": 2.5,
                    "commits": 4,
                    "with": ["app/route.ts"],
                },
                {
                    "file": "app/handler.ts",
                    "weight": 0.5,
                    "commits": 1,
                    "with": ["app/route.ts"],
                },
            ]

        with mock.patch.object(blast_radius, "_rows", rows):
            starts, reached = blast_radius.reached_files(nodes, depth, ["s"])
            found = asyncio.run(
                blast_radius.likely_fix_places(
                    None, starts, reached, listed, shared, "r", "s"
                )
            )
        # History is asked only about files the walk reached, tests aside.
        self.assertEqual(asked["starts"], ["app/route.ts"])
        self.assertEqual(
            asked["reached"], ["app/cold.ts", "app/handler.ts", "app/other.ts"]
        )
        self.assertEqual(
            found,
            [
                "app/routes.ts:5 lists /a, /b but not /new",
                "ui/cell.tsx:4 Cell: shared code this uses, from 2 other files",
                (
                    "app/other.ts:2 other: reached, and changed in the same "
                    "commits as app/route.ts (4 commits)"
                ),
                (
                    "app/handler.ts:9 handle: reached, and changed in the same "
                    "commits as app/route.ts (1 commit)"
                ),
            ],
        )


class SamePatternTests(unittest.TestCase):
    def test_call_roles_come_from_each_calls_facts(self):
        roles = blast_radius._call_roles(
            [
                ["CALLS", "returned", None, None],
                ["CALLS", "used", "answer:stops", ["0:4,p1"]],
                ["USES_TYPE", "returned", None, None],
            ]
        )
        self.assertEqual(roles, {"returns", "branches on", "passes its input to"})
        self.assertEqual(
            blast_radius._call_roles([["READS_VALUE", None, None, None]]), set()
        )

    def test_peers_share_two_pieces_and_run_one_of_them(self):
        def links(kinds):
            return [k if isinstance(k, list) else [k, None, None, None] for k in kinds]

        def row(id, file, piece, n, theirs, mine=("CALLS",)):
            return {
                "id": id,
                "name": id,
                "file": file,
                "line": 3,
                "piece": piece,
                "piece_name": piece.split(".")[-1],
                "n": n,
                "mine": links(mine),
                "theirs": links(theirs),
                "uses": 4,
            }

        rows = [
            # Calls the same two functions and reads the same value.
            row("a", "x/a.py", "m.paginate", 7, ["CALLS"]),
            # Both return what serialize answers.
            row(
                "a",
                "x/a.py",
                "m.serialize",
                3,
                [["CALLS", "returned", None, None]],
                [["CALLS", "returned", None, ["0:p0"]]],
            ),
            row("a", "x/a.py", "m.LIMIT", 2, ["READS_VALUE"], ["READS_VALUE"]),
            # Shares only a label and a type: the same kind of code, not
            # the same work.
            row("b", "x/b.py", "m.LABEL", 2, ["READS_VALUE"], ["READS_VALUE"]),
            row("b", "x/b.py", "m.Request", 4, ["USES_TYPE"], ["USES_TYPE"]),
            # Picks a class into a variable and calls it through that (a
            # type use), and calls the other piece: the same work.
            row("e", "x/e.py", "m.Serializer", 5, ["USES_TYPE"]),
            row("e", "x/e.py", "m.paginate", 7, ["CALLS"]),
            # Calls only helpers many places call (date ranges, request
            # parsing): code of the same layer, not the same work.
            row("f", "x/f.py", "m.dates", 40, ["CALLS"]),
            row("f", "x/f.py", "m.environments", 34, ["CALLS"]),
            # Only one piece in common.
            row("c", "x/c.py", "m.serialize", 3, ["CALLS"]),
            # A test file is never a peer.
            row("d", "x/test_d.py", "m.serialize", 3, ["CALLS"]),
            row("d", "x/test_d.py", "m.paginate", 7, ["CALLS"]),
        ]

        async def rows_(tx, query, **parameters):
            self.assertEqual(parameters["widest"], blast_radius._PEER_WIDEST)
            return rows if query is blast_radius._PEER_USES else []

        with mock.patch.object(blast_radius, "_rows", rows_):
            found = asyncio.run(blast_radius._same_pattern(None, ["s"], "r", "s"))
        self.assertEqual([p["file"] for p in found], ["x/a.py", "x/e.py"])
        self.assertEqual(
            blast_radius._same_pattern_lines(found),
            [
                "x/a.py:3 a does the same work: returns the result of serialize; "
                "calls paginate; reads LIMIT",
                "x/e.py:3 e does the same work: calls Serializer, paginate",
            ],
        )

    def test_code_holding_a_copy_of_the_change_does_the_same_work(self):
        def row(id, file, line, end, start, last, tokens=80, src=(93, 101)):
            return {
                "id": id,
                "name": id,
                "file": file,
                "line": line,
                "end": end,
                "from_file": "s/table.ts",
                "from_start": src[0],
                "from_end": src[1],
                "start": start,
                "last": last,
                "tokens": tokens,
            }

        copies = [
            # The constant holding the copied text, and the module around
            # it: the innermost declaration is the peer.
            row("TABLES", "q/tables.ts", 3, 99, 39, 49),
            row("tables.ts", "q/tables.ts", 1, 120, 39, 49),
            # A larger copy elsewhere comes first.
            row("columnsSql", "q/columns.ts", 20, 60, 41, 51, tokens=94),
            # A test's copy is never a peer.
            row("fixture", "q/tables.test.ts", 1, 9, 2, 8),
        ]
        uses = [
            {
                "id": id,
                "name": id,
                "file": f"x/{id}.py",
                "line": 1,
                "piece": f"m.{piece}",
                "piece_name": piece,
                "n": 2,
                "mine": [["CALLS", None, None, None]],
                "theirs": [["CALLS", None, None, None]],
                "uses": 2,
            }
            for id, piece in (("p", "a"), ("p", "b"))
        ]

        async def rows_(tx, query, **parameters):
            if query is blast_radius._PEER_COPIES:
                return copies
            return uses if query is blast_radius._PEER_USES else []

        with mock.patch.object(blast_radius, "_rows", rows_):
            found = asyncio.run(blast_radius._same_pattern(None, ["s"], "r", "s"))
        self.assertEqual(
            blast_radius._same_pattern_lines(found),
            [
                "q/columns.ts:20 columnsSql does the same work: repeats the code "
                "of s/table.ts:93-101 (here lines 41-51)",
                "q/tables.ts:3 TABLES does the same work: repeats the code of "
                "s/table.ts:93-101 (here lines 39-49)",
                "x/p.py:1 p does the same work: calls a, b",
            ],
        )

    def test_queries_over_the_same_tables_do_the_same_work(self):
        def row(id, piece, n, theirs="READS", mine="READS"):
            return {
                "id": id,
                "name": id,
                "file": f"q/{id}.ts",
                "line": 1,
                "piece": f"db::{piece}",
                "piece_name": piece,
                "n": n,
                "mine": [[mine, None, None, None]],
                "theirs": [[theirs, None, None, None]],
                "uses": 2,
            }

        data = [
            # Reads two of the same tables, one few others read.
            row("types", "enum", 3),
            row("types", "class", 31),
            # Writes a table the change reads and reads another.
            row("save", "type", 4, theirs="WRITES"),
            row("save", "attribute", 10),
            # Reads only tables most queries read.
            row("names", "class", 31),
            row("names", "namespace", 32),
            # One table in common.
            row("enums", "enum", 3),
        ]

        async def rows_(tx, query, **parameters):
            return data if query is blast_radius._PEER_DATA else []

        with mock.patch.object(blast_radius, "_rows", rows_):
            found = asyncio.run(blast_radius._same_pattern(None, ["s"], "r", "s"))
        self.assertEqual(
            blast_radius._same_pattern_lines(found),
            [
                "q/save.ts:1 save does the same work: reads attribute; writes type",
                "q/types.ts:1 types does the same work: reads enum, class",
            ],
        )
