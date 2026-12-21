"""Table names written after a prefix the code does not fix (a configured
table prefix: ``tablePrefix + "blocks"``, ``f"{prefix}users"``,
```${prefix}users```) reach the table of that name the repository
declares, and SQL migrations rendered from a template
(``CREATE TABLE {{.prefix}}users``) declare their tables."""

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


if __name__ == "__main__":
    unittest.main()
