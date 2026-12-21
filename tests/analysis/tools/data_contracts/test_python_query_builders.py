"""Python query builders: SQLAlchemy Core and PyPika statements on a table
object read and write the columns they name."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.data_contracts.tool import DataContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)

CORE_TABLES = """from sqlalchemy import Column, Integer, MetaData, String, Table

metadata = MetaData()

notes = Table(
    "notes",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("title", String),
    Column("body", String),
)
"""

CORE_QUERIES = """from sqlalchemy import select

from app import db


def add(title):
    return db.notes.insert().values(title=title)


def titles(note_id):
    return select(db.notes.c.title).where(db.notes.c["id"] == note_id)


def unknown():
    return select(db.notes.c.missing)
"""

SELF_HELD = """from sqlalchemy import Column, MetaData, String, Table, select


class Store:
    def __init__(self, meta: MetaData):
        self.tokens = Table(
            "tokens", meta, Column("key", String), Column("owner", String)
        )

    def add_token(self, key):
        return self.tokens.insert().values(key=key)

    def owners(self):
        t = self.tokens
        return select(t.c.owner).where(t.c.key == "x")
"""

SCHEMA = """CREATE TABLE merch (id INTEGER PRIMARY KEY, title TEXT, price INTEGER);
CREATE TABLE orders (id INTEGER PRIMARY KEY, merch_id INTEGER, user_id INTEGER);
"""

PYPIKA_QUERIES = """from pypika import Query, Table

merch, orders = Table("merch"), Table("orders")


def cheap():
    return Query.from_(merch).select(merch.id, merch.title).where(merch.price < 5)


def order(user_id):
    return Query.into(orders).columns("merch_id", "user_id").insert(1, user_id)


def rename(item_id):
    return Query.update(merch).set(merch.title, "x").where(merch.id == item_id)


def with_orders():
    return (
        Query.from_(merch)
        .join(orders)
        .on(orders.merch_id == merch.id)
        .select(orders.field("user_id"))
    )


def drop(item_id):
    return Query.from_(merch).where(merch.id == item_id).delete()
"""


def analyze(files):
    with tempfile.TemporaryDirectory() as directory:
        for name, text in files.items():
            path = Path(directory) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return asyncio.run(
            DataContractTool(directory).analyze("r", languages={"python", "sql"})
        )


def links(output, *types):
    return sorted(
        (
            r.type,
            r.source_match["qualified_name"].split("::")[-2],
            r.target_match["qualified_name"].split("::db-table::")[1],
        )
        for r in output.relationships
        if r.type in types
    )


@unittest.skipUnless(READY, "tree-sitter Python grammar not installed")
class PythonQueryBuilderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.output = analyze(
            {
                "app/__init__.py": "",
                "app/db.py": CORE_TABLES,
                "app/crud.py": CORE_QUERIES,
                "schema.sql": SCHEMA,
                "shop/queries.py": PYPIKA_QUERIES,
                "app/store.py": SELF_HELD,
            }
        )

    def test_core_table_declares_its_columns(self):
        columns = sorted(
            r.target_match["qualified_name"].split("::column::")[1]
            for r in self.output.relationships
            if r.type == "HAS_COLUMN"
            and "::notes::" in r.target_match["qualified_name"]
        )
        self.assertEqual(columns, ["body", "id", "title"])

    def test_core_statements_on_a_module_member(self):
        found = [
            link
            for link in links(
                self.output, "READS", "WRITES", "READS_COLUMN", "WRITES_COLUMN"
            )
            if link[1] in ("add", "titles", "unknown")
        ]
        self.assertEqual(
            found,
            [
                ("READS_COLUMN", "titles", "notes::column::id"),
                ("READS_COLUMN", "titles", "notes::column::title"),
                ("WRITES", "add", "notes"),
                ("WRITES_COLUMN", "add", "notes::column::title"),
            ],
        )

    def test_pypika_tables_and_columns(self):
        found = [
            link
            for link in links(
                self.output, "READS", "WRITES", "READS_COLUMN", "WRITES_COLUMN"
            )
            if link[1] in ("cheap", "order", "rename", "with_orders", "drop")
        ]
        self.assertEqual(
            found,
            [
                ("READS", "cheap", "merch"),
                ("READS", "with_orders", "merch"),
                ("READS", "with_orders", "orders"),
                ("READS_COLUMN", "cheap", "merch::column::id"),
                ("READS_COLUMN", "cheap", "merch::column::price"),
                ("READS_COLUMN", "cheap", "merch::column::title"),
                ("READS_COLUMN", "drop", "merch::column::id"),
                ("READS_COLUMN", "rename", "merch::column::id"),
                ("READS_COLUMN", "with_orders", "merch::column::id"),
                ("READS_COLUMN", "with_orders", "orders::column::merch_id"),
                ("READS_COLUMN", "with_orders", "orders::column::user_id"),
                ("WRITES", "drop", "merch"),
                ("WRITES", "order", "orders"),
                ("WRITES", "rename", "merch"),
                ("WRITES_COLUMN", "order", "orders::column::merch_id"),
                ("WRITES_COLUMN", "order", "orders::column::user_id"),
                ("WRITES_COLUMN", "rename", "merch::column::title"),
            ],
        )

    def test_tables_held_on_self(self):
        found = [
            link
            for link in links(
                self.output, "READS", "WRITES", "READS_COLUMN", "WRITES_COLUMN"
            )
            if link[1] in ("Store.add_token", "Store.owners")
        ]
        self.assertEqual(
            found,
            [
                ("READS", "Store.owners", "tokens"),
                ("READS_COLUMN", "Store.owners", "tokens::column::key"),
                ("READS_COLUMN", "Store.owners", "tokens::column::owner"),
                ("WRITES", "Store.add_token", "tokens"),
                ("WRITES_COLUMN", "Store.add_token", "tokens::column::key"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
