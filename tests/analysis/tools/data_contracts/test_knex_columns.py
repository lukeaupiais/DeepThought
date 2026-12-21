"""Knex: schema builder migrations replay into tables with their columns,
and the columns a query's clauses name are read and written."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.data_contracts.tables import (
    extract_ddl,
    objection_snake_case,
)
from deepthought.analysis.tools.data_contracts.tool import DataContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

PACKAGE = '{"name": "app", "dependencies": {"knex": "^3.0.0"}}\n'

CREATE = """const table = 'users'

exports.up = function (knex) {
  return knex.schema.createTable(table, (t) => {
    t.increments()
    t.string('email').notNullable()
    t.string('nick')
    t.timestamps()
  })
}

exports.down = function (knex) {
  return knex.schema.dropTable(table)
}
"""

ALTER = """exports.up = async (knex) => {
  await knex.schema.alterTable('users', (t) => {
    t.boolean('active')
    t.renameColumn('nick', 'handle')
    t.dropColumn('updated_at')
  })
}

exports.down = async (knex) => {
  await knex.schema.alterTable('users', (t) => {
    t.dropColumn('active')
  })
}
"""

QUERIES = """import knex from 'knex';
const db = knex({});

export const find = (email: string) =>
  db('users').select('id', 'handle').where({ email }).first();
export const add = (email: string) => db('users').insert({ email, active: true });
export const activate = (id: number) =>
  db('users').where('id', id).update({ active: true });
export const all = () => db.from('users').where({ active: true });
export const raw = () => db('users').whereRaw('lower(email) = ?', ['a']);
export const withTeam = (id: number) =>
  db('users as u')
    .leftJoin('teams as tm', 'u.handle', 'tm.name')
    .select('u.email', 'tm.name')
    .where('u.id', id);
export async function page(active?: boolean) {
  const query = db('users').where({ email: 'x' });
  if (active) query.andWhere('active', true);
  const rows = await query.clone().select('handle');
  await query.update({ active: false });
  return rows;
}
"""

TEAMS = """exports.up = (knex) =>
  knex.schema.createTable('teams', (t) => {
    t.increments();
    t.string('name');
  });
"""


def analyze(files):
    with tempfile.TemporaryDirectory() as directory:
        for name, text in files.items():
            path = Path(directory) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return asyncio.run(
            DataContractTool(directory).analyze(
                "r", languages={"typescript", "javascript"}
            )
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


@unittest.skipUnless(READY, "tree-sitter TypeScript grammar not installed")
class KnexTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.output = analyze(
            {
                "package.json": PACKAGE,
                "migrations/001_users.js": CREATE,
                "migrations/002_active.js": ALTER,
                "migrations/003_teams.js": TEAMS,
                "src/users.ts": QUERIES,
            }
        )

    def test_migrations_replay_into_the_columns_left(self):
        columns = sorted(
            r.target_match["qualified_name"].split("::column::")[1]
            for r in self.output.relationships
            if r.type == "HAS_COLUMN"
            and "::users::" in r.target_match["qualified_name"]
        )
        self.assertEqual(columns, ["active", "created_at", "email", "handle", "id"])

    def test_query_clauses_read_and_write_their_columns(self):
        found = [
            (kind, source, column)
            for kind, source, column in links(
                self.output, "READS_COLUMN", "WRITES_COLUMN"
            )
            if source in ("find", "add", "activate", "all", "raw")
        ]
        self.assertIn(("READS_COLUMN", "find", "users::column::handle"), found)
        self.assertIn(("READS_COLUMN", "find", "users::column::email"), found)
        self.assertIn(("WRITES_COLUMN", "add", "users::column::active"), found)
        self.assertIn(("WRITES_COLUMN", "add", "users::column::email"), found)
        self.assertIn(("READS_COLUMN", "activate", "users::column::id"), found)
        self.assertIn(("WRITES_COLUMN", "activate", "users::column::active"), found)
        # No select list: every column is returned.
        self.assertIn(("READS_COLUMN", "all", "users::column::created_at"), found)
        # A raw clause leaves the query's columns unknown.
        self.assertFalse([f for f in found if f[1] == "raw"])

    def test_a_join_reads_the_columns_of_both_tables(self):
        found = [f for f in links(self.output, "READS_COLUMN") if f[1] == "withTeam"]
        self.assertEqual(
            found,
            [
                ("READS_COLUMN", "withTeam", "teams::column::name"),
                ("READS_COLUMN", "withTeam", "users::column::email"),
                ("READS_COLUMN", "withTeam", "users::column::handle"),
                ("READS_COLUMN", "withTeam", "users::column::id"),
            ],
        )

    def test_a_held_query_builds_on_later_calls(self):
        found = [
            f
            for f in links(self.output, "READS_COLUMN", "WRITES_COLUMN")
            if f[1] == "page"
        ]
        self.assertEqual(
            found,
            [
                ("READS_COLUMN", "page", "users::column::active"),
                ("READS_COLUMN", "page", "users::column::email"),
                ("READS_COLUMN", "page", "users::column::handle"),
                ("WRITES_COLUMN", "page", "users::column::active"),
            ],
        )


class IndexClauseTests(unittest.TestCase):
    def test_an_index_clause_is_not_a_column(self):
        (table,) = extract_ddl(
            "schema.sql",
            b"CREATE TABLE t (\n  id INT,\n  gym_id CHAR(36),\n"
            b"  INDEX t_gym_idx (gym_id),\n"
            b"  CONSTRAINT t_fk FOREIGN KEY (gym_id) REFERENCES g(id)\n);",
        )
        self.assertEqual([c[0] for c in table.columns], ["id", "gym_id"])


MAPPED_CONFIG = """const { knexSnakeCaseMappers } = require('objection');
module.exports = { client: 'pg', ...knexSnakeCaseMappers() };
"""

MAPPED_MIGRATION = """exports.up = (knex) =>
  knex.schema.createTable('userProfiles', (t) => {
    t.increments();
    t.string('displayName');
    t.integer('userId');
  });
"""

MAPPED_QUERIES = """import knex from 'knex';
import config from '../knexfile';
const db = knex(config);

export const byUser = (userId: number) =>
  db('userProfiles').select('displayName').where({ userId });
"""


@unittest.skipUnless(READY, "tree-sitter TypeScript grammar not installed")
class IdentifierMapperTests(unittest.TestCase):
    def test_a_configured_mapper_names_tables_and_columns(self):
        output = analyze(
            {
                "package.json": PACKAGE,
                "knexfile.js": MAPPED_CONFIG,
                "migrations/001_profiles.js": MAPPED_MIGRATION,
                "src/profiles.ts": MAPPED_QUERIES,
            }
        )
        self.assertEqual(
            links(output, "READS_COLUMN"),
            [
                ("READS_COLUMN", "byUser", "user_profiles::column::display_name"),
                ("READS_COLUMN", "byUser", "user_profiles::column::user_id"),
            ],
        )

    def test_without_a_mapper_names_stay_as_written(self):
        output = analyze(
            {
                "package.json": PACKAGE,
                "migrations/001_profiles.js": MAPPED_MIGRATION,
                "src/profiles.ts": MAPPED_QUERIES.replace("../knexfile", "./c"),
            }
        )
        self.assertEqual(
            links(output, "READS_COLUMN"),
            [
                ("READS_COLUMN", "byUser", "userprofiles::column::displayname"),
                ("READS_COLUMN", "byUser", "userprofiles::column::userid"),
            ],
        )

    def test_objection_snake_case_options(self):
        # Checked against objection 3.9.6's snakeCaseMappers().format.
        self.assertEqual(objection_snake_case("userId"), "user_id")
        self.assertEqual(objection_snake_case("fooBAR"), "foo_bar")
        self.assertEqual(
            objection_snake_case("fooBAR", {"underscoreBetweenUppercaseLetters"}),
            "foo_b_a_r",
        )
        self.assertEqual(
            objection_snake_case("foo1", {"underscoreBeforeDigits"}), "foo_1"
        )
        self.assertEqual(objection_snake_case("ID"), "id")


if __name__ == "__main__":
    unittest.main()
