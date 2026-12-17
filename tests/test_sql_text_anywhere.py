"""SQL written as text anywhere (``sql-text``): a string or template that is
whole SQL naming tables is read wherever it is written, whatever runs it
(a helper in another file, a constant, a request to another service), and
linked from the declaration holding it. Sentences and log messages that
start with a statement verb are not SQL."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from deepthought.analysis.tools.data_contracts.tool import DataContractTool
from deepthought.analysis.tools.data_contracts.tables import (
    PLACEHOLDER,
    sql_text_statement,
)
from deepthought.analysis.adapters.languages.go.facts import GoFacts


def _grammar(name):
    return importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(name)


def write(directory, files):
    for name, text in files.items():
        path = Path(directory) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def edges(output):
    return sorted(
        (
            r.type,
            r.source_match["qualified_name"].split("::")[-2],
            r.target_match["qualified_name"].rsplit("::", 1)[1],
        )
        for r in output.relationships
        if r.properties.get("rule_id") == "data-contracts.sql-text"
    )


def analyze(files, languages):
    def unchecked(root, paths, modules):
        return GoFacts(uncovered=dict.fromkeys(paths, "not_checked"))

    with (
        tempfile.TemporaryDirectory() as directory,
        mock.patch(
            "deepthought.analysis.adapters.languages.go.facts.collect",
            side_effect=unchecked,
        ),
    ):
        write(directory, files)
        return asyncio.run(
            DataContractTool(directory).analyze("r", languages=languages)
        )


class StatementTests(unittest.TestCase):
    def tables(self, text):
        statement = sql_text_statement(text)
        if statement is None:
            return None
        return (statement.reads, statement.writes)

    def test_whole_sql_statements(self):
        self.assertEqual(
            self.tables("SELECT id FROM users WHERE id = ?"), (("users",), ())
        )
        self.assertEqual(self.tables("select * from users"), (("users",), ()))
        self.assertEqual(
            self.tables("INSERT INTO events (id, kind) VALUES ($1, $2)"),
            ((), ("events",)),
        )
        self.assertEqual(
            self.tables("UPDATE accounts SET name = %s WHERE id = %(id)s"),
            ((), ("accounts",)),
        )
        self.assertEqual(
            self.tables("delete from sessions where token = @token"),
            ((), ("sessions",)),
        )
        self.assertEqual(self.tables("DELETE FROM logs"), ((), ("logs",)))
        self.assertEqual(self.tables("TRUNCATE TABLE events"), ((), ("events",)))
        self.assertEqual(
            self.tables("WITH t AS (SELECT * FROM a) SELECT * FROM t JOIN b ON true"),
            (("b", "a"), ()),
        )

    def test_lines_joined_in_by_the_code_are_fragments(self):
        # A template whose joins and filters the code adds on lines of their
        # own reads without them; a value the code fills in stays a value.
        unfixed = PLACEHOLDER
        text = (
            "\n    select count(*) as views\n    from website_event\n"
            f"    {unfixed}\n    {unfixed}\n"
            f"    where website_id = $1 and event_type != {unfixed}\n"
            f"    {unfixed}\n    group by 1\n"
        )
        self.assertEqual(self.tables(text), (("website_event",), ()))
        # Without a FROM of its own, a fragment-built query names no table.
        self.assertIsNone(self.tables(f"select count(*) as count {unfixed}"))

    def test_pieces_joined_in_after_a_word_or_bracket_are_fragments(self):
        # An optional filter or ordering the code joins in at the end of a
        # line: the SQL reads with the pieces left out.
        unfixed = PLACEHOLDER
        text = (
            "\nSELECT o.id, jsonb_agg(items" + unfixed + ") AS items\n"
            "FROM orders o\n  JOIN order_items items ON items.order_id = o.id\n"
            "WHERE (o.paid OR o.shipped)" + unfixed + "\nGROUP BY o.id\n"
        )
        self.assertEqual(self.tables(text), (("orders", "order_items"), ()))
        # A piece that is a value leaves SQL without it broken: no table.
        self.assertIsNone(self.tables(f"select * from {unfixed}"))
        # Nor does a piece that names the table: the next word is not one.
        self.assertIsNone(
            self.tables(
                f"select count(*) from (select * from {unfixed} limit {unfixed})"
            )
        )
        self.assertIsNone(
            self.tables(f"select * from {unfixed} limit 5 order by id{unfixed}")
        )

    def test_sentences_and_messages_are_not_sql(self):
        for text in (
            "Delete from list",
            "Select a file to upload",
            "Update user profile",
            "Insert into the table",
            "Truncate log",
            "delete from cache",
            "delete from cache failed: %v",
            "select a file from disk",
            "select the name from the list",
            "update the cache",
            "update failed for user %s",
            "truncate log",
            "SELECT * FROM ?",  # the table is text the code does not fix
            "select 1",
        ):
            with self.subTest(text=text):
                self.assertIsNone(sql_text_statement(text))


PYTHON_FILES = {
    "app/queries.py": '''
ACTIVE = "SELECT id FROM users WHERE active = %s"


def rename(db, user_id, name):
    """Select the user and update the name."""
    db.run(f"UPDATE accounts SET name = %s WHERE id = {user_id}", name)


def report(log):
    log.info("delete from cache failed: %s", "x")
    return "Select a file to upload"
''',
    "app/runner.py": """
from app.queries import ACTIVE


def active(helper):
    return helper(ACTIVE, True)
""",
}

SCRIPT_FILES = {
    "web/package.json": "{}",
    "web/queries.ts": """
export function expire(token: string) {
  return `DELETE FROM sessions WHERE token = '${token}'`;
}

export async function record(id: number) {
  await fetch('/sql', {
    method: 'POST',
    body: JSON.stringify({ sql: 'INSERT INTO events (id) VALUES (' + id + ')' }),
  });
  return 'Update available';
}
""",
}

GO_FILES = {
    "go.mod": "module example.com/svc\n\ngo 1.22\n",
    "store/teams.go": """package store

import "log"

func Team(run func(string, ...any) error, id int) error {
\tconst query = "SELECT name FROM teams WHERE id = $1"
\tif err := run(query, id); err != nil {
\t\tlog.Printf("delete from cache failed: %v", err)
\t\treturn err
\t}
\treturn nil
}
""",
}


class TextAnywhereTests(unittest.TestCase):
    @unittest.skipUnless(_grammar("tree_sitter_python"), "Install the python grammar")
    def test_python(self):
        output = analyze(PYTHON_FILES, ["python"])
        self.assertEqual(
            edges(output),
            [
                ("READS", "app/queries.py", "users"),
                ("WRITES", "rename", "accounts"),
            ],
        )
        self.assertEqual(
            output.metadata.custom_metrics["sql_text_anywhere"],
            {"linked": 2, "linked_already": 0},
        )

    @unittest.skipUnless(
        _grammar("tree_sitter_typescript"), "Install the typescript grammar"
    )
    def test_typescript(self):
        output = analyze(SCRIPT_FILES, ["typescript"])
        self.assertEqual(
            edges(output),
            [
                ("WRITES", "expire", "sessions"),
                ("WRITES", "record", "events"),
            ],
        )

    @unittest.skipUnless(_grammar("tree_sitter_go"), "Install the go grammar")
    def test_go(self):
        output = analyze(GO_FILES, ["go"])
        self.assertEqual(edges(output), [("READS", "Team", "teams")])


if __name__ == "__main__":
    unittest.main()
