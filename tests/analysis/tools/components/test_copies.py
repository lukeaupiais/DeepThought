"""Code two files hold alike: shared runs, their lines, and the ties
the components tool writes for them."""

import asyncio
import os
import tempfile
import unittest

from deepthought.analysis.tools.components import copies
from deepthought.analysis.tools.components.tool import ComponentsTool
from deepthought.core.tools.evidence import get_rule


def write(directory, files):
    for name, text in files.items():
        path = os.path.join(directory, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)


# A query text of about 120 tokens, as SQL builders hold one.
QUERY = """
select c.oid::int8 as id, nc.nspname as schema, c.relname as name,
  coalesce(pk.primary_keys, '[]') as primary_keys
from pg_namespace nc join pg_class c on nc.oid = c.relnamespace
left join (
  select i.indrelid as table_id, jsonb_agg(jsonb_build_object('name', a.attname))
    as primary_keys
  from pg_index i join pg_attribute a on a.attrelid = i.indrelid
    and a.attnum = any (i.indkey)
  where i.indisprimary group by i.indrelid
) as pk on pk.table_id = c.oid
where c.relkind in ('r', 'p') and not pg_is_other_temp_schema(nc.oid)
"""


class SharedCodeTests(unittest.TestCase):
    def test_files_holding_the_same_code_are_tied_by_its_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            write(
                directory,
                {
                    "sql/tables.ts": "export const TABLES = sql`" + QUERY + "`\n",
                    # The same text further down, inside a function, one
                    # line spelled in capitals.
                    "studio/table.ts": "import { x } from 'y'\n\n"
                    "export function tableSql(id: number) {\n"
                    "  return `"
                    + QUERY.replace("select i.indrelid", "SELECT i.indrelid")
                    + "  and c.oid = ${id}`\n}\n",
                    # The same text in another language family: not compared.
                    "api/tables.py": 'TABLES = """' + QUERY + '"""\n',
                    # A test's copy is not code a change belongs in.
                    "sql/tables.test.ts": "const t = `" + QUERY + "`\n",
                    "other.ts": "export const other = 1\n",
                },
            )
            pairs = copies.shared_code(directory)
        self.assertEqual(
            sorted(pairs),
            [
                ("sql/tables.ts", "studio/table.ts"),
                ("studio/table.ts", "sql/tables.ts"),
            ],
        )
        size, mine, theirs = pairs[("sql/tables.ts", "studio/table.ts")]
        self.assertGreaterEqual(size, copies.LONGEST)
        # The run's lines in each file, at the same positions.
        self.assertEqual(len(mine), 2)
        self.assertEqual(len(theirs), 2)
        self.assertLessEqual(mine[0], 3)
        self.assertGreaterEqual(theirs[0], 4)
        self.assertEqual(
            pairs[("studio/table.ts", "sql/tables.ts")][1:], (theirs, mine)
        )

    def test_text_many_files_hold_is_not_a_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            write(
                directory,
                {
                    f"m{i}.py": f'Q = """{QUERY}"""\nN = {i}\n'
                    for i in range(copies.COMMON + 1)
                },
            )
            self.assertEqual(copies.shared_code(directory), {})

    def test_short_shared_runs_tie_nothing(self):
        line = 'if err != nil { return nil, fmt.Errorf("read: %w", err) }\n'
        with tempfile.TemporaryDirectory() as directory:
            write(
                directory,
                {
                    "a.go": "package a\nfunc A() {\n"
                    + line
                    + "}\n"
                    + "var a = 1\n" * 40,
                    "b.go": "package b\nfunc B() {\n"
                    + line
                    + "}\n"
                    + "var b = 2\n" * 40,
                },
            )
            self.assertEqual(copies.shared_code(directory), {})

    def test_copies_are_written_between_files_the_graph_holds(self):
        with tempfile.TemporaryDirectory() as directory:
            write(
                directory,
                {
                    "app/a.py": f'A = """{QUERY}"""\n',
                    "app/b.py": f'def b():\n    return """{QUERY}"""\n',
                },
            )
            output = asyncio.run(ComponentsTool(directory).analyze("repo"))
        shared = sorted(
            (
                r.source_match["qualified_name"].split("::")[1],
                r.target_match["qualified_name"].split("::")[1],
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type == "SHARES_CODE"
        )
        self.assertEqual(
            shared,
            [
                ("app/a.py", "app/b.py", "components.shared-code"),
                ("app/b.py", "app/a.py", "components.shared-code"),
            ],
        )
        self.assertIsNotNone(get_rule("components.shared-code"))


if __name__ == "__main__":
    unittest.main()
