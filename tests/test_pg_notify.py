"""PostgreSQL LISTEN/NOTIFY: the SQL text code runs and the statements of SQL
files publish and consume channels named by SQL's identifier rules, in every
language, through whatever driver runs them."""

import asyncio
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.analysis.tools.service_contracts.brokers import pg_notify
from go_stubs import go_mod, go_stub_files, needs_go
from test_python_jobs import READY, _Index


def _sites(found):
    return sorted((e.role, e.destination, e.client, e.line) for e in found)


class StatementTests(unittest.TestCase):
    def test_statements_name_channels_by_identifier_rules(self):
        self.assertEqual(
            pg_notify.statements("LISTEN Jobs"), [("consume", "channel", "jobs", 7)]
        )
        self.assertEqual(
            pg_notify.statements("NOTIFY \"Jobs\", 'x';"),
            [("publish", "channel", "Jobs", 7)],
        )
        self.assertEqual(
            pg_notify.statements("SELECT pg_notify('Jobs', '')"),
            [("publish", "channel", "Jobs", 7)],
        )

    def test_pg_notify_parameters(self):
        self.assertEqual(
            pg_notify.statements("SELECT pg_notify($2, $1)"),
            [("publish", "position", 1, 7)],
        )
        self.assertEqual(
            pg_notify.statements("SELECT %s, pg_notify(%s, %s)"),
            [("publish", "position", 1, 11)],
        )
        self.assertEqual(
            pg_notify.statements("SELECT pg_notify(:channel, '')"),
            [("publish", "name", "channel", 7)],
        )
        self.assertEqual(
            pg_notify.statements("SELECT pg_notify(current_schema() || '.x', '')"),
            [("publish", "unread", None, 7)],
        )

    def test_lower_case_statements_need_a_sql_client(self):
        self.assertEqual(pg_notify.statements("Listen carefully", lower_case=False), [])
        self.assertEqual(pg_notify.statements("listen tcp 127.0.0.1:80: bind"), [])

    def test_sql_files(self):
        text = """-- NOTIFY commented_out;
create table settings (notify boolean, x int);
CREATE FUNCTION f() RETURNS trigger AS $$
BEGIN
    NOTIFY "/app/config-refresh";
    PERFORM pg_notify('Orders', row_to_json(NEW)::text);
    PERFORM pg_notify(TG_ARGV[0], '');
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""
        self.assertEqual(
            pg_notify.sql_file_sites(text),
            [
                ("publish", "/app/config-refresh", 5, 4),
                ("publish", "Orders", 6, 12),
                ("publish", None, 7, 12),
            ],
        )


TYPESCRIPT = b"""import { Client } from "pg";

const CHANNEL = "argo_events";

export async function publish(client: Client, body: string) {
  await client.query("SELECT pg_notify($1, $2)", [CHANNEL, body]);
  await db.execute(sql`SELECT pg_notify('realtime', ${body})`);
}

export async function listen(client: Client) {
  await client.query(`LISTEN ${CHANNEL}`);
  await client.query("LISTEN realtime");
}
"""

PYTHON = b"""import asyncpg
from sqlalchemy import text

CHANNEL = "runtime_config"


async def changed(session):
    await session.execute(text("SELECT pg_notify(:channel, '')"), {"channel": CHANNEL})
    await session.execute("NOTIFY other")


async def listen(url, callback):
    connection = await asyncpg.connect(url)
    await connection.add_listener(CHANNEL, callback)
"""

GO = b"""package bus

const channel = "jobs"

func publish(ctx context.Context, pool *pgxpool.Pool, payload string) {
	pool.Exec(ctx, "SELECT pg_notify($1, $2)", channel, payload)
	pool.Exec(ctx, "LISTEN "+channel)
}
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class CodeTests(unittest.TestCase):
    def _found(self, language, suffix, source, index=None):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        tree = make_parser(language, suffix).parse(source)
        return pg_notify.endpoints(
            "f" + suffix,
            language,
            tree,
            source,
            "r",
            (),
            indexed=index,
            sql_client=True,
        )

    def test_typescript(self):
        found, unread = self._found("typescript", ".ts", TYPESCRIPT)
        self.assertEqual(
            _sites(found),
            [
                ("consume", "argo_events", "postgres-sql", 11),
                ("consume", "realtime", "postgres-sql", 12),
                ("publish", "argo_events", "postgres-sql", 6),
                ("publish", "realtime", "postgres-sql", 7),
            ],
        )
        self.assertEqual(unread, [])

    def test_python(self):
        references = {
            ("f.py", "add_listener", 0, 0): "scip-python python asyncpg 0.30.0 "
            "`asyncpg.connection`/Connection#add_listener().",
        }
        index = _Index({"f.py": PYTHON}, references, {})
        found, unread = self._found("python", ".py", PYTHON, index)
        self.assertEqual(
            _sites(found),
            [
                ("consume", "runtime_config", "asyncpg", 14),
                ("publish", "other", "postgres-sql", 9),
                ("publish", "runtime_config", "postgres-sql", 8),
            ],
        )
        self.assertEqual(unread, [])

    def test_go(self):
        found, unread = self._found("go", ".go", GO)
        self.assertEqual(
            _sites(found),
            [
                ("consume", "jobs", "postgres-sql", 7),
                ("publish", "jobs", "postgres-sql", 6),
            ],
        )
        self.assertEqual(unread, [])


LISTENER = """package events

import "github.com/jackc/pgxlisten"

const refresh = "/app/config-refresh"

func listen(l *pgxlisten.Listener, h pgxlisten.Handler) {
\tl.Handle(refresh, h)
}
"""

TRIGGER = """CREATE FUNCTION notify_refresh() RETURNS trigger AS $$
BEGIN
    NOTIFY "/app/config-refresh";
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_go
class RepositoryTests(unittest.TestCase):
    def test_sql_trigger_reaches_go_listener(self):
        files = {
            **go_stub_files(),
            "app/go.mod": go_mod("app", "github.com/jackc/pgxlisten"),
            "app/events/listen.go": LISTENER,
            "migrations/001_refresh.sql": TRIGGER,
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        edges = sorted(
            (
                r.target_match["qualified_name"].split("::")[-1],
                r.type,
                r.properties["client"],
                r.source_match["qualified_name"].split("::")[1],
                r.properties["line"],
            )
            for r in output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        self.assertEqual(
            edges,
            [
                (
                    "/app/config-refresh",
                    "CONSUMES",
                    "pgxlisten",
                    "app/events/listen.go",
                    8,
                ),
                (
                    "/app/config-refresh",
                    "PUBLISHES",
                    "postgres-sql-file",
                    "migrations/001_refresh.sql",
                    3,
                ),
            ],
        )
        self.assertTrue(
            any(
                n.properties.get("path") == "migrations/001_refresh.sql"
                for n in output.nodes
                if "File" in n.labels
            )
        )


if __name__ == "__main__":
    unittest.main()
