"""Kysely: schema builder migrations replay into tables with their
columns, a query's clauses (also those added where a variable holds it)
read and write columns, and a CamelCasePlugin the package configures
names them."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.data_contracts.tables import objection_snake_case
from deepthought.analysis.tools.data_contracts.tool import DataContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

FILES = {
    "package.json": '{"name": "app", "dependencies": {"kysely": "0.29.8"}}',
    "src/db.ts": "import { Kysely, CamelCasePlugin } from 'kysely';\n"
    "export const db = new Kysely<any>({ plugins: [new CamelCasePlugin()] } as any);\n",
    "migrations/001_users.ts": "import { Kysely } from 'kysely';\n"
    "export async function up(db: Kysely<any>) {\n"
    "  await db.schema\n"
    "    .createTable('userProfiles')\n"
    "    .addColumn('id', 'serial')\n"
    "    .addColumn('displayName', 'text')\n"
    "    .addColumn('teamId', 'integer')\n"
    "    .execute();\n"
    "  await db.schema.alterTable('userProfiles').addColumn('isActive', 'boolean').execute();\n"
    "}\n"
    "export async function down(db: Kysely<any>) {\n"
    "  await db.schema.dropTable('userProfiles').execute();\n"
    "}\n",
    "src/repo.ts": "import { db } from './db';\n"
    "export const byTeam = (teamId: number) =>\n"
    "  db.selectFrom('userProfiles').select(['displayName']).where('teamId', '=', teamId).execute();\n"
    "export const rename = (id: number) =>\n"
    "  db.updateTable('userProfiles').set({ displayName: 'x' }).where('id', '=', id).execute();\n"
    "export const dynamic = () =>\n"
    "  db.selectFrom('userProfiles').select((eb) => eb.ref('id').as('x')).execute();\n"
    "export async function held(active: boolean) {\n"
    "  let q = db.selectFrom('userProfiles').select(['id']);\n"
    "  if (active) q = q.where('isActive', '=', true);\n"
    "  q = q.where((eb) => eb.exists(eb.selectFrom('teams')));\n"
    "  return q.execute();\n"
    "}\n",
}


def index(directory):
    """A scip-typescript index resolving the statement methods of
    src/repo.ts to Kysely's own."""
    import deepthought
    from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

    creator = (
        "scip-typescript npm kysely 0.29.8 dist/`query-creator.d.ts`/QueryCreator#"
    )
    lines = FILES["src/repo.ts"].split("\n")
    wanted = [
        (2, "selectFrom"),
        (4, "updateTable"),
        (6, "selectFrom"),
        (8, "selectFrom"),
    ]
    built = wire.Index()
    built.metadata.tool_info.name = "scip-typescript"
    built.metadata.tool_info.version = "0.6.2"
    document = built.documents.add(relative_path="src/repo.ts")
    for line, method in wanted:
        column = lines[line].index("." + method + "(") + 1
        document.occurrences.add(
            symbol=creator + method + "().",
            range=[line, column, column + len(method)],
        )
    path = Path(directory) / ".index.scip"
    path.write_bytes(built.SerializeToString())
    return deepthought.ingest_scip(path, repository_id="r"), "sha256:test"


@unittest.skipUnless(READY, "tree-sitter TypeScript grammar not installed")
class KyselyColumnTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as directory:
            for name, text in FILES.items():
                path = Path(directory) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            cls.output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["typescript"], scip_indexes=(index(directory),)
                )
            )

    def links(self, *types):
        return sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].split("::db-table::")[1],
            )
            for r in self.output.relationships
            if r.type in types
        )

    def test_migrations_replay_into_columns_named_by_the_plugin(self):
        columns = sorted(
            r.target_match["qualified_name"].split("::db-table::")[1]
            for r in self.output.relationships
            if r.type == "HAS_COLUMN"
        )
        self.assertEqual(
            columns,
            [
                "user_profiles::column::display_name",
                "user_profiles::column::id",
                "user_profiles::column::is_active",
                "user_profiles::column::team_id",
            ],
        )

    def test_query_clauses_read_and_write_columns(self):
        self.assertEqual(
            self.links("READS_COLUMN", "WRITES_COLUMN"),
            [
                ("READS_COLUMN", "byTeam", "user_profiles::column::display_name"),
                ("READS_COLUMN", "byTeam", "user_profiles::column::team_id"),
                ("READS_COLUMN", "held", "user_profiles::column::id"),
                ("READS_COLUMN", "held", "user_profiles::column::is_active"),
                ("READS_COLUMN", "rename", "user_profiles::column::id"),
                ("WRITES_COLUMN", "rename", "user_profiles::column::display_name"),
            ],
        )

    def test_kysely_snake_case_never_doubles_an_underscore_before_a_digit(self):
        options = {"underscoreBeforeDigits", "noDoubleUnderscoresBeforeDigits"}
        self.assertEqual(objection_snake_case("foo_1", options), "foo_1")
        self.assertEqual(objection_snake_case("foo1", options), "foo_1")
        self.assertEqual(
            objection_snake_case("foo_1", {"underscoreBeforeDigits"}), "foo__1"
        )


if __name__ == "__main__":
    unittest.main()
