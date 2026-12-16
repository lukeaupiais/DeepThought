"""Columns a query returns, and the Go Scans that copy them into fields."""

import unittest

from deepthought.analysis.adapters.languages.go.facts import GoCall
from deepthought.analysis.tools.data_contracts.tables import (
    Statement,
    go_row_scans,
    statement_outputs,
)

SCHEMA = {"items": ("id", "name", "price"), "tags": ("item_id", "tag")}


def read(text):
    return Statement(("items",), (), "sqlglot", text=text, dialect="postgres")


class StatementOutputTests(unittest.TestCase):
    def test_select_list_in_order(self):
        self.assertEqual(
            statement_outputs(read("SELECT id, price AS p FROM items"), SCHEMA),
            (("items", "id"), ("items", "price")),
        )

    def test_star_joins_and_computed_values(self):
        self.assertEqual(
            statement_outputs(
                read("SELECT * FROM items i JOIN tags t ON t.item_id = i.id"), SCHEMA
            ),
            (
                ("items", "id"),
                ("items", "name"),
                ("items", "price"),
                ("tags", "item_id"),
                ("tags", "tag"),
            ),
        )
        self.assertEqual(
            statement_outputs(read("SELECT count(*), max(price) FROM items"), SCHEMA),
            (None, None),
        )

    def test_derived_tables_and_returning(self):
        self.assertEqual(
            statement_outputs(
                read("SELECT x.p FROM (SELECT price AS p FROM items) x"), SCHEMA
            ),
            (("items", "price"),),
        )
        self.assertEqual(
            statement_outputs(
                read("INSERT INTO items (name) VALUES ($1) RETURNING id, name"), SCHEMA
            ),
            (("items", "id"), ("items", "name")),
        )
        self.assertIsNone(statement_outputs(read("UPDATE items SET price = 1"), SCHEMA))

    def test_unknown_columns_give_no_row(self):
        self.assertIsNone(statement_outputs(read("SELECT * FROM items"), {}))


def call(method, line, reference, operand=None, assigned=None, refs=()):
    return GoCall(
        "repo.go",
        line,
        1,
        method,
        "database/sql",
        (),
        ("database/sql", "Rows"),
        (),
        (),
        operand=operand,
        assigned=assigned,
        reference=reference,
        refs=refs,
    )


FIELD_A = ("o", "model.go", 4, 1)
FIELD_B = ("o", "model.go", 5, 1)
LOCAL = ("o", "repo.go", 9, 5)


class GoRowScanTests(unittest.TestCase):
    def test_scan_of_the_query_call_or_its_variable(self):
        rows = ("o", "repo.go", 10, 1)
        scans = go_row_scans(
            [
                call("QueryRow", 3, ("c", "repo.go", 3, 9)),
                call(
                    "Scan",
                    3,
                    ("c", "repo.go", 3, 30),
                    ("c", "repo.go", 3, 9),
                    refs=(FIELD_A, FIELD_B),
                ),
                call("Query", 10, ("c", "repo.go", 10, 9), assigned=rows),
                call(
                    "Scan",
                    12,
                    ("c", "repo.go", 12, 3),
                    rows,
                    refs=(FIELD_A, ("c", "repo.go", 12, 20)),
                ),
            ]
        )
        self.assertEqual(
            scans,
            {
                ("repo.go", 3, 1): [(3, (FIELD_A, FIELD_B))],
                ("repo.go", 10, 1): [(12, (FIELD_A, None))],
            },
        )

    def test_reassigned_rows_and_prepared_statements(self):
        stmt, rows = ("o", "repo.go", 20, 1), ("o", "repo.go", 22, 1)
        scans = go_row_scans(
            [
                call("Prepare", 20, ("c", "repo.go", 20, 9), assigned=stmt),
                call("Query", 22, ("c", "repo.go", 22, 9), stmt, assigned=rows),
                call("Scan", 24, ("c", "repo.go", 24, 3), rows, refs=(FIELD_A,)),
                call("Prepare", 26, ("c", "repo.go", 26, 9), assigned=stmt),
                call("Query", 28, ("c", "repo.go", 28, 9), stmt, assigned=rows),
                call("Scan", 30, ("c", "repo.go", 30, 3), rows, refs=(LOCAL,)),
            ]
        )
        self.assertEqual(
            scans,
            {
                ("repo.go", 20, 1): [(24, (FIELD_A,))],
                ("repo.go", 26, 1): [(30, (LOCAL,))],
            },
        )


if __name__ == "__main__":
    unittest.main()


class HelperSqlTests(unittest.TestCase):
    def test_sql_passed_to_a_helper_parameter(self):
        from deepthought.analysis.tools.data_contracts.tables import go_sql_from_facts

        param = ("o", "repo.go", 3, 30)
        query = GoCall(
            "repo.go",
            4,
            1,
            "QueryContext",
            "database/sql",
            (),
            ("database/sql", "DB"),
            (None, None),
            (),
            refs=(("o", "repo.go", 3, 10), param),
        )
        passed = {
            param: {
                ("repo.go", 20): ("SELECT id FROM items WHERE id = ?",),
                ("repo.go", 30): ("SELECT id FROM items WHERE name = ?",),
            }
        }
        self.assertEqual(go_sql_from_facts([query], []), [])
        (use,) = go_sql_from_facts([query], [], passed)
        self.assertEqual(use.statement.reads, ("items",))
        self.assertEqual(len(use.statement.alternatives), 2)
        self.assertEqual(statement_outputs(use.statement, SCHEMA), (("items", "id"),))


def typescript(text):
    from tree_sitter import Language, Parser
    import tree_sitter_typescript

    source = text.encode()
    parser = Parser(Language(tree_sitter_typescript.language_typescript()))
    return source, parser.parse(source)


class ScriptRowTypeTests(unittest.TestCase):
    def test_row_types_of_generic_driver_calls(self):
        from deepthought.analysis.tools.data_contracts.tables import (
            extract_script_sql,
            script_row_types,
        )

        source, tree = typescript(
            'import { Pool } from "pg";\n'
            "const pool = new Pool();\n"
            "async function f() {\n"
            '  const a = await pool.query<Item>("SELECT id FROM items");\n'
            '  const b = await pool.query<(Row & Packet)[]>("SELECT id FROM items");\n'
            '  const c = await pool.query<Array<Item>>("SELECT id FROM items");\n'
            '  return pool.query("SELECT id FROM items");\n'
            "}\n"
        )
        self.assertEqual(
            script_row_types(tree),
            {
                (4, 12): ((4, 29),),
                (5, 12): ((5, 30), (5, 36)),
                (6, 12): ((6, 35),),
            },
        )
        # An awaited generic call is a driver call too.
        self.assertEqual(
            [u.line for u in extract_script_sql(tree, source, "a.ts", [])],
            [4, 5, 6, 7],
        )

    def test_fields_of_interfaces_aliases_and_classes(self):
        from deepthought.analysis.tools.data_contracts.tables import (
            script_type_fields,
        )

        _, tree = typescript(
            "interface Item {\n  id: string;\n  'unit price': number;\n  load(): void;\n}\n"
            "type Total = { id: string; total: number };\n"
            "class Row {\n  id = '';\n  count(): number { return 1; }\n}\n"
        )
        self.assertEqual(
            script_type_fields(tree, 1, 10), [("id", 2), ("unit price", 3)]
        )
        self.assertEqual(script_type_fields(tree, 6, 5), [("id", 6), ("total", 6)])
        self.assertEqual(script_type_fields(tree, 7, 6), [("id", 8)])
        self.assertIsNone(script_type_fields(tree, 2, 2))

    def test_statement_row_names_its_outputs(self):
        from deepthought.analysis.tools.data_contracts.tables import statement_row

        self.assertEqual(
            statement_row(
                read("SELECT id, price AS cost, 1 AS one FROM items"), SCHEMA
            ),
            (("id", ("items", "id")), ("cost", ("items", "price")), ("one", None)),
        )


def python(text):
    from tree_sitter import Language, Parser
    import tree_sitter_python

    return Parser(Language(tree_sitter_python.language())).parse(text.encode())


class PythonRowClassTests(unittest.TestCase):
    def test_cursors_made_with_or_given_a_row_class(self):
        from deepthought.analysis.tools.data_contracts.tables import python_row_classes

        tree = python(
            "async def load(conn):\n"
            "    async with conn.cursor(row_factory=class_row(Item)) as cur:\n"
            '        await cur.execute("SELECT id FROM items")\n'
            '        await conn.execute("SELECT id FROM items")\n'
            "def scan(conn):\n"
            "    cur = conn.cursor()\n"
            '    cur.execute("SELECT 1")\n'
            "    cur.row_factory = rows.class_row(models.Item)\n"
            '    cur.execute("SELECT id FROM items")\n'
        )
        self.assertEqual(
            python_row_classes(tree),
            {(3, 14): ((2, 39), (2, 49)), (9, 4): ((8, 27), (8, 44))},
        )

    def test_annotated_class_fields(self):
        from deepthought.analysis.tools.data_contracts.tables import (
            python_class_fields,
        )

        tree = python(
            "@dataclass\n"
            "class Item:\n"
            "    id: str\n"
            "    price: int = 0\n"
            "    kind: ClassVar[str] = 'x'\n"
            "    def total(self): return self.price\n"
        )
        self.assertEqual(python_class_fields(tree, 2, 6), [("id", 3), ("price", 4)])
        self.assertIsNone(python_class_fields(tree, 3, 4))

    def test_the_class_row_symbol(self):
        from deepthought.analysis.tools.data_contracts.tables import (
            PSYCOPG_CLASS_ROW_SYMBOL,
        )

        self.assertTrue(
            PSYCOPG_CLASS_ROW_SYMBOL.fullmatch(
                "scip-python python psycopg 3.2.3 `psycopg.rows`/class_row()."
            )
        )
        self.assertFalse(
            PSYCOPG_CLASS_ROW_SYMBOL.fullmatch(
                "scip-python python mylib 1.0 `mylib.rows`/class_row()."
            )
        )
