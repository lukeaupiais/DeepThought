"""Table names written after a prefix the code does not fix (a configured
table prefix: ``tablePrefix + "blocks"``, ``f"{prefix}users"``,
```${prefix}users```) reach the table of that name the repository
declares, and SQL migrations rendered from a template
(``CREATE TABLE {{.prefix}}users``) declare their tables, as does a
CREATE TABLE the code runs itself. The columns such statements read and
write are linked once their tables are known."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.data_contracts.tables import (
    _builder_table,
    _without_template,
    extract_ddl,
    statement_tables,
)
from deepthought.analysis.tools.data_contracts.tool import DataContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)

MIGRATION = """CREATE TABLE IF NOT EXISTS {{.prefix}}users (
    id VARCHAR(100),
    props {{if .postgres}}JSON{{else}}TEXT{{end}},
    created BIGINT
);
"""


class TemplateTests(unittest.TestCase):
    def test_a_rendered_migration_declares_its_tables(self):
        (table,) = extract_ddl("migrations/0001.up.sql", MIGRATION.encode())
        self.assertEqual(table.name, "users")
        self.assertEqual(table.line, 1)
        self.assertEqual([c[0] for c in table.columns], ["id", "props", "created"])

    def test_the_first_branch_of_a_conditional_is_kept(self):
        self.assertEqual(
            _without_template("a {{if .x}}B{{else}}C{{end}} d\n{{- .y -}}e"),
            "a B d\ne",
        )

    def test_text_without_actions_is_unchanged(self):
        self.assertEqual(_without_template("SELECT 1"), "SELECT 1")


class NameTests(unittest.TestCase):
    def test_a_name_after_an_unknown_prefix_is_kept_marked(self):
        statement = statement_tables("INSERT INTO \x00blocks (id) VALUES (?)")
        self.assertEqual(statement.writes, ("\x00blocks",))
        self.assertEqual(
            statement_tables("SELECT * FROM \x00a JOIN b\x00 ON 1").reads, ("\x00a",)
        )

    def test_a_builder_table_after_an_unknown_prefix_is_kept_marked(self):
        self.assertEqual(_builder_table("\x00blocks"), "\x00blocks")
        self.assertIsNone(_builder_table("t_\x00"))


def analyze(files, languages=frozenset({"python"})):
    with tempfile.TemporaryDirectory() as directory:
        for name, text in files.items():
            path = Path(directory) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return asyncio.run(
            DataContractTool(directory).analyze("r", languages=set(languages))
        )


@unittest.skipUnless(READY, "tree-sitter Python grammar not installed")
class ResolutionTests(unittest.TestCase):
    def test_a_prefixed_name_reaches_only_a_declared_table(self):
        output = analyze(
            {
                "migrations/0001.up.sql": MIGRATION,
                "app/store.py": (
                    "import sqlite3\n"
                    "PREFIX = load_prefix()\n\n"
                    "def users(db):\n"
                    '    return db.execute(f"SELECT id FROM {PREFIX}users")\n\n'
                    "def audit(db):\n"
                    '    db.execute(f"INSERT INTO {PREFIX}audit (id) VALUES (1)")\n'
                ),
            }
        )
        linked = sorted(
            (r.type, r.target_match["qualified_name"].rsplit("::", 1)[1])
            for r in output.relationships
            if r.type in ("READS", "WRITES")
            and r.properties.get("table_prefix_unknown")
        )
        self.assertEqual(linked, [("READS", "users")])
        tables = {n.properties["name"] for n in output.nodes if "DbTable" in n.labels}
        self.assertNotIn("audit", tables)
        metrics = output.metadata.custom_metrics
        self.assertEqual(metrics["prefixed_tables_resolved"], 1)
        self.assertEqual(metrics["prefixed_tables_undeclared"], 1)

    @unittest.skipUnless(
        importlib.util.find_spec("tree_sitter_typescript"),
        "tree-sitter TypeScript grammar not installed",
    )
    def test_a_knex_table_in_a_template_reaches_the_declared_table(self):
        output = analyze(
            {
                "migrations/0001.up.sql": MIGRATION,
                "src/users.ts": (
                    "import knex from 'knex';\n"
                    "const db = knex({});\n"
                    "export const all = (prefix: string) =>\n"
                    "  db(`${prefix}users`).select('id');\n"
                ),
            },
            {"typescript"},
        )
        linked = sorted(
            (r.type, r.target_match["qualified_name"].rsplit("::", 1)[1])
            for r in output.relationships
            if r.type in ("READS", "WRITES")
            and r.properties.get("table_prefix_unknown")
        )
        self.assertEqual(linked, [("READS", "users")])


def links(output, *types):
    return sorted(
        (r.type, r.target_match["qualified_name"].split("::", 2)[2])
        for r in output.relationships
        if r.type in types
    )


@unittest.skipUnless(READY, "tree-sitter Python grammar not installed")
class CodeCreatedTableTests(unittest.TestCase):
    def test_a_table_the_code_creates_is_declared_and_its_columns_read(self):
        output = analyze(
            {
                "app/store.py": (
                    "import sqlite3\n\n"
                    "class Store:\n"
                    "    def setup(self, db):\n"
                    '        db.execute(f"""CREATE TABLE IF NOT EXISTS '
                    "{self.prefix}_orders (\n"
                    "            id TEXT PRIMARY KEY,\n"
                    "            amount REAL\n"
                    '        )""")\n\n'
                    "    def save(self, db, order):\n"
                    "        db.execute(\n"
                    '            f"INSERT INTO {self.prefix}_orders (id, amount) '
                    'VALUES (?, ?)",\n'
                    "            (order.id, order.amount),\n"
                    "        )\n\n"
                    "    def total(self, db):\n"
                    "        return db.execute(\n"
                    '            f"SELECT sum(amount) FROM {self.prefix}_orders"\n'
                    "        )\n"
                ),
            }
        )
        tables = {n.properties["name"] for n in output.nodes if "DbTable" in n.labels}
        self.assertEqual(tables, {"_orders"})
        self.assertEqual(
            links(output, "READS", "WRITES"),
            [("READS", "db-table::_orders"), ("WRITES", "db-table::_orders")],
        )
        self.assertEqual(
            links(output, "READS_COLUMN", "WRITES_COLUMN"),
            [
                ("READS_COLUMN", "db-table::_orders::column::amount"),
                ("WRITES_COLUMN", "db-table::_orders::column::amount"),
                ("WRITES_COLUMN", "db-table::_orders::column::id"),
            ],
        )
        metrics = output.metadata.custom_metrics
        self.assertEqual(metrics["prefixed_tables_resolved"], 2)
        self.assertEqual(metrics["prefixed_statements_columns_read"], 2)

    def test_foreign_keys_of_tables_the_code_creates(self):
        output = analyze(
            {
                "app/schema.py": (
                    "import sqlite3\n\n"
                    "def setup(db):\n"
                    '    db.execute("CREATE TABLE users (id INTEGER PRIMARY KEY)")\n'
                    '    db.execute("""CREATE TABLE orders (\n'
                    "        id INTEGER PRIMARY KEY,\n"
                    "        user_id INTEGER,\n"
                    "        FOREIGN KEY (user_id) REFERENCES users (id)\n"
                    '    )""")\n'
                ),
            }
        )
        self.assertEqual(
            [
                (
                    r.source_match["qualified_name"].rsplit("::", 1)[-1],
                    r.target_match["qualified_name"].rsplit("::", 1)[-1],
                    r.properties["columns"],
                    r.properties["line"],
                    r.properties["rule_id"],
                )
                for r in output.relationships
                if r.type == "REFERENCES_TABLE"
            ],
            [("orders", "users", ["user_id"], 8, "data-contracts.code-foreign-key")],
        )

    def test_prose_about_creating_a_table_declares_nothing(self):
        output = analyze({"app/help.py": 'HELP = "create table rows from the form"\n'})
        self.assertFalse(any("DbTable" in n.labels for n in output.nodes))

    @unittest.skipUnless(
        importlib.util.find_spec("tree_sitter_typescript"),
        "tree-sitter TypeScript grammar not installed",
    )
    def test_statements_kept_in_a_list_declare_their_tables(self):
        output = analyze(
            {
                "src/store.ts": (
                    "import { Client } from 'pg';\n"
                    "export class Store {\n"
                    "  constructor(private client: Client, private prefix: string) {}\n"
                    "  async setup() {\n"
                    "    const queries = [\n"
                    "      `CREATE TABLE IF NOT EXISTS ${this.prefix}keyvalue (\n"
                    "        key VARCHAR(255) PRIMARY KEY,\n"
                    "        value JSONB\n"
                    "      )`,\n"
                    "    ];\n"
                    "    for (const query of queries) await this.client.query(query);\n"
                    "  }\n"
                    "  async get(key: string) {\n"
                    "    return this.client.query(\n"
                    "      `SELECT value FROM ${this.prefix}keyvalue WHERE key = $1`,\n"
                    "      [key],\n"
                    "    );\n"
                    "  }\n"
                    "}\n"
                ),
            },
            {"typescript"},
        )
        self.assertEqual(links(output, "READS"), [("READS", "db-table::keyvalue")])
        self.assertEqual(
            links(output, "READS_COLUMN"),
            [
                ("READS_COLUMN", "db-table::keyvalue::column::key"),
                ("READS_COLUMN", "db-table::keyvalue::column::value"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
