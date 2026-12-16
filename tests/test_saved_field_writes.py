"""Field writes an ORM stores only on save are kept where the object can
still reach a write of the table, and left out where it is only sent on
(a field blanked before a reply)."""

from types import SimpleNamespace
import unittest

from deepthought.analysis.engine.post_processing.saved_field_writes import (
    saved_field_writes,
)

TABLE = "r::db::clients"
COLUMN = TABLE + "::column::token"
OTHER = "r::db::audit"


def rel(kind, source, target, target_labels=("Symbol",), **properties):
    # The relationship fields the pass reads (``RelationshipData``).
    return SimpleNamespace(
        type=kind,
        source_labels=["DbTable"] if kind == "HAS_COLUMN" else ["Symbol"],
        source_match={"qualified_name": source},
        target_labels=list(target_labels),
        target_match={"qualified_name": target},
        properties=properties,
    )


def held(source, line, statement_line=None):
    return rel(
        "WRITES_COLUMN",
        source,
        COLUMN,
        ("DbColumn",),
        line=line,
        until_saved=True,
        **({"statement_line": statement_line} if statement_line else {}),
    )


def node(name, stores=None):
    return SimpleNamespace(
        labels=["Symbol"],
        properties={
            "qualified_name": name,
            **({"field_store_lines": stores} if stores else {}),
        },
    )


BASE = [
    rel("HAS_COLUMN", TABLE, COLUMN, ("DbColumn",)),
    rel("WRITES", "store.Create", TABLE, ("DbTable",), line=5),
    rel("READS", "store.List", TABLE, ("DbTable",), line=9),
]


class SavedFieldWriteTests(unittest.TestCase):
    def left_out(self, relationships, nodes=()):
        dropped, _ = saved_field_writes(list(nodes), BASE + relationships)
        return sorted(
            (r.source_match["qualified_name"], r.properties["line"]) for r in dropped
        )

    def test_a_field_set_before_the_object_is_stored_is_a_write(self):
        self.assertEqual(
            self.left_out(
                [
                    held("create", 10),
                    rel("CALLS", "create", "store.Create", line=12),
                ]
            ),
            [],
        )

    def test_a_field_blanked_after_storing_and_before_a_reply_is_not(self):
        self.assertEqual(
            self.left_out(
                [
                    rel("CALLS", "create", "store.Create", line=12),
                    held("create", 14),
                ]
            ),
            [("create", 14)],
        )

    def test_a_helper_blanking_its_parameter_follows_its_callers(self):
        nodes = [node("blank", ["3:p0"])]
        # One caller lists then blanks; one blanks then stores.
        listed = [
            held("blank", 3),
            rel("CALLS", "list", "store.List", line=20),
            rel("CALLS", "list", "blank", line=21),
        ]
        self.assertEqual(self.left_out(listed, nodes), [("blank", 3)])
        stored = listed + [
            rel("CALLS", "update", "blank", line=30),
            rel("CALLS", "update", "store.Create", line=31),
        ]
        self.assertEqual(self.left_out(stored, nodes), [])

    def test_a_local_object_reaches_its_caller_only_when_returned(self):
        nodes = [node("build", ["3:l"])]
        built = [
            held("build", 3),
            rel("CALLS", "build", "store.List", line=2),
        ]
        returned = built + [
            rel("CALLS", "make", "build", line=40, result_use="assigned"),
            rel("CALLS", "make", "store.Create", line=41),
        ]
        self.assertEqual(self.left_out(returned, nodes), [])
        dropped = built + [
            rel("CALLS", "make", "build", line=40, result_use="dropped"),
            rel("CALLS", "make", "store.Create", line=41),
        ]
        self.assertEqual(self.left_out(dropped, nodes), [("build", 3)])

    def test_a_literal_counts_from_the_start_of_its_statement(self):
        self.assertEqual(
            self.left_out(
                [
                    held("set", 22, statement_line=20),
                    rel("CALLS", "set", "store.List", line=10),
                    rel("CALLS", "set", "store.Create", line=20),
                ]
            ),
            [],
        )

    def test_code_that_never_reaches_the_table_is_not_judged(self):
        # Its own save calls are not resolved: a missing write says nothing.
        self.assertEqual(
            self.left_out(
                [
                    held("seed", 3),
                    rel("CALLS", "seed", "log", line=9),
                    rel("WRITES", "audit.Add", OTHER, ("DbTable",), line=1),
                    rel("CALLS", "seed", "audit.Add", line=10),
                ]
            ),
            [],
        )


if __name__ == "__main__":
    unittest.main()
