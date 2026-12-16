"""SQL kept in .sql files of the repository and read at run time: a string
naming the file (or a Go ``//go:embed`` directive) is the file's SQL,
read where the path is written."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from deepthought.analysis.adapters.languages.go.facts import GoFacts
from deepthought.analysis.tools.data_contracts.tables import sql_file_paths
from deepthought.analysis.tools.data_contracts.tool import DataContractTool

QUERY = "SELECT id, state FROM jobs WHERE queue = %(queue)s\n"
UPDATE = "-- name: ack\nUPDATE jobs SET state = 'done' WHERE id = $1;\n"


def _grammar(name):
    return importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(name)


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
        for name, text in files.items():
            path = Path(directory) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return asyncio.run(
            DataContractTool(directory).analyze("r", languages=languages)
        )


def edges(output):
    return sorted(
        (
            r.type,
            r.source_match["qualified_name"].split("::")[-2],
            r.target_match["qualified_name"].rsplit("::", 1)[1],
            r.properties["rule_id"],
        )
        for r in output.relationships
        if r.properties.get("rule_id")
        in ("data-contracts.sql-file", "data-contracts.sql-file-name")
    )


class PathTests(unittest.TestCase):
    def test_paths_strings_and_embed_directives_name(self):
        self.assertEqual(sql_file_paths("queries/get_job.sql"), ["queries/get_job.sql"])
        self.assertEqual(
            sql_file_paths("//go:embed a.sql b/*.sql c.sql"), ["a.sql", "c.sql"]
        )
        self.assertEqual(sql_file_paths("/etc/x.sql"), [])
        self.assertEqual(sql_file_paths("run query.sql now"), [])
        self.assertEqual(sql_file_paths("SELECT 1"), [])


@unittest.skipUnless(_grammar("tree_sitter_python"), "needs tree-sitter-python")
class PythonSqlFileTests(unittest.TestCase):
    def test_a_path_beside_the_module_and_a_file_named_from_a_package(self):
        output = analyze(
            {
                "app/queries/fetch_jobs.sql": QUERY,
                "app/queries/ack_job.sql": UPDATE,
                "app/sql/schema.sql": "CREATE TABLE jobs (id int, state text);\n",
                "app/store.py": (
                    "from importlib.resources import files\n"
                    "from pathlib import Path\n\n"
                    "def load(name, package='app.queries'):\n"
                    "    return files(package).joinpath(name).read_text()\n\n"
                    "def fetch(cur):\n"
                    "    cur.execute(load('fetch_jobs.sql'))\n\n"
                    "def ack(cur):\n"
                    "    cur.execute((Path(__file__).parent / 'queries/ack_job.sql').read_text())\n\n"
                    "def migrate(cur):\n"
                    "    cur.execute(open('app/sql/schema.sql').read())\n"
                ),
            },
            ["python"],
        )
        self.assertEqual(
            edges(output),
            [
                ("READS", "fetch", "jobs", "data-contracts.sql-file-name"),
                ("READS_COLUMN", "ack", "id", "data-contracts.sql-file"),
                ("READS_COLUMN", "fetch", "id", "data-contracts.sql-file-name"),
                ("READS_COLUMN", "fetch", "state", "data-contracts.sql-file-name"),
                ("WRITES", "ack", "jobs", "data-contracts.sql-file"),
                ("WRITES_COLUMN", "ack", "state", "data-contracts.sql-file"),
            ],
        )

    def test_a_name_that_two_files_end_with_links_nothing(self):
        output = analyze(
            {
                "a/get.sql": QUERY,
                "b/get.sql": QUERY,
                "app/store.py": "def fetch(cur):\n    cur.execute(load('get.sql'))\n",
            },
            ["python"],
        )
        self.assertEqual(edges(output), [])


@unittest.skipUnless(_grammar("tree_sitter_go"), "needs tree-sitter-go")
class GoSqlFileTests(unittest.TestCase):
    def test_an_embedded_file_is_read_where_the_directive_is(self):
        # Without an index naming the variable, the file holds it.
        output = analyze(
            {
                "store/queries/ack.sql": UPDATE,
                "store/store.go": (
                    "package store\n\n"
                    'import _ "embed"\n\n'
                    "//go:embed queries/ack.sql\n"
                    "var ackSQL string\n"
                ),
            },
            ["go"],
        )
        self.assertEqual(
            edges(output),
            [("WRITES", "store/store.go", "jobs", "data-contracts.sql-file")],
        )


@unittest.skipUnless(_grammar("tree_sitter_typescript"), "needs tree-sitter-typescript")
class ScriptSqlFileTests(unittest.TestCase):
    def test_a_path_joined_to_the_module_folder(self):
        output = analyze(
            {
                "src/sql/fetch.sql": QUERY,
                "src/repo.ts": (
                    "import { readFileSync } from 'fs';\n"
                    "import { join } from 'path';\n"
                    "export function fetch() {\n"
                    "  return readFileSync(join(__dirname, 'sql/fetch.sql'), 'utf8');\n"
                    "}\n"
                ),
            },
            ["typescript"],
        )
        self.assertEqual(
            edges(output), [("READS", "fetch", "jobs", "data-contracts.sql-file")]
        )


if __name__ == "__main__":
    unittest.main()
