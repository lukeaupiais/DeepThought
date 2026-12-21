"""Database tables: SQL DDL, JPA entity mappings and Spring Data repositories."""

import asyncio
import json
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from uuid import uuid4

from deepthought.analysis.tools.components.tool import ComponentsTool
from deepthought.analysis.tools.data_contracts.tool import DataContractTool
from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool
from deepthought.core.tools.evidence import get_rule
from deepthought.analysis.tools.scip import indexers
from deepthought.analysis.adapters.languages.go.facts import GoFacts, GoMissing
from deepthought.analysis.tools.data_contracts.tables import (
    extract_sql_queries,
    statement_columns,
    UNKNOWN,
    default_table_name,
    extract_column_changes,
    extract_ddl,
    extract_schema_changes,
    extract_foreign_keys,
    is_rollback_migration,
    migration_set,
    mongoose_majors,
    mongoose_pluralize,
    statement_tables,
)
from deepthought.analysis.adapters.frameworks.spring.web import _text_block
from deepthought.analysis.engine.write_coordinator import (
    WriteCoordinatorConfig,
    _combine,
)
from deploy_tools_ready import needs_deploy_tools
from go_stubs import go_mod, go_stub_files, needs_go

JAVA = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_java"
)
PYTHON = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)
DJANGO = {
    "pyproject.toml": '[project]\nname = "site"\n',
    "shop/apps.py": "from django.apps import AppConfig\n"
    "class ShopConfig(AppConfig):\n"
    '    name = "shop"\n'
    '    label = "store"\n',
    "shop/models/__init__.py": "from .orders import Order\n",
    "shop/models/base.py": "from django.db import models\n"
    "class Tagged(models.Model):\n"
    "    tags = models.ManyToManyField('Tag')\n"
    "    class Meta:\n"
    "        abstract = True\n",
    "shop/models/orders.py": "from django.db import models\n"
    "from django.db.models import Model as DjangoModel, ManyToManyField\n"
    "from .base import Tagged\n"
    "class Tag(DjangoModel):\n"
    "    class Meta:\n"
    '        db_table = "Shop_Tags"\n'
    "class Order(Tagged):\n"
    "    items = ManyToManyField(Tag, through='Line')\n"
    "class Line(models.Model):\n"
    "    class Meta:\n"
    '        app_label = "sales"\n'
    "class Urgent(Order):\n"
    "    class Meta:\n"
    "        proxy = True\n"
    "class Plain:\n"
    "    pass\n",
    "shop/views.py": "from .models import Order, Tag\n"
    "TOTAL = Order.objects.count()\n"
    "def close(pk):\n"
    "    Order.objects.filter(pk=pk).update(open=False)\n"
    "    return Tag.objects.get_or_create(name='closed')\n"
    "def urgent():\n"
    "    return list(Urgent.objects.all())\n"
    "def other():\n"
    "    return Plain.objects.all()\n",
    "shop/migrations/0002_close.py": "def close(apps, schema_editor):\n"
    '    Order = apps.get_model("store", "Order")\n'
    "    Order.objects.filter(open=True).update(open=False)\n",
}

DJANGO_COLUMNS = {
    "requirements.txt": "Django==5.2.8\n",
    "blog/models.py": "from django.db import models\n"
    "class Stamped(models.Model):\n"
    "    created = models.DateTimeField()\n"
    "    class Meta:\n"
    "        abstract = True\n"
    "class Author(Stamped):\n"
    '    name = models.CharField(max_length=10, db_column="full_name")\n'
    "class Post(Stamped):\n"
    "    author = models.ForeignKey(Author, on_delete=models.CASCADE)\n"
    "    title = models.CharField(max_length=10)\n"
    '    tags = models.ManyToManyField("Tag")\n'
    "class Tag(models.Model):\n"
    "    label = models.SlugField(primary_key=True)\n"
    "class Comment(models.Model):\n"
    '    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name="notes")\n'
    "    body = models.TextField()\n",
    "blog/views.py": "from django.db.models import Q, F, Count\n"
    "from .models import Author, Post\n"
    "def recent(name):\n"
    '    return Post.objects.filter(author__name=name, title__icontains="x").values("title", "created")\n'
    "def rename(post):\n"
    '    post.title = "y"\n'
    "    return post.author.name\n"
    "def add(author):\n"
    '    return Post.objects.create(author=author, title="z")\n'
    "def counts():\n"
    '    return Author.objects.annotate(n=Count("post")).filter(Q(name="a") | Q(pk=1)).order_by("-created")\n'
    "def build():\n"
    '    return Post(author_id=1, title=F("title"))\n'
    "def touch(**kw):\n"
    '    return Post.objects.filter(**kw).update(title="t")\n'
    "from . import models\n"
    "def tally(post):\n"
    '    post.title += "!"\n'
    '    return models.Post.objects.order_by("title").get_or_create(title="q")\n'
    "def noted():\n"
    '    return Post.objects.filter(notes__body="x").exists()\n'
    "def loaded():\n"
    '    return Post.objects.select_related("author").prefetch_related("notes", "author__post")\n',
}

SA_COLUMNS = {
    "app/models.py": "from sqlalchemy import Column, Integer, String, ForeignKey\n"
    "from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship\n"
    "class Base(DeclarativeBase):\n"
    "    pass\n"
    "class Stamped:\n"
    "    created = Column(Integer)\n"
    "class User(Stamped, Base):\n"
    '    __tablename__ = "users"\n'
    "    id: Mapped[int] = mapped_column(primary_key=True)\n"
    '    name: Mapped[str] = mapped_column("full_name", String)\n'
    "    email: Mapped[str]\n"
    '    posts = relationship("Post")\n'
    "class Post(Base):\n"
    '    __tablename__ = "posts"\n'
    "    id = Column(Integer, primary_key=True)\n"
    '    author_id = Column(ForeignKey("users.id"))\n'
    '    title = Column("headline", String)\n'
    "class Admin(User):\n"
    "    level = Column(Integer)\n"
    "class Solve(Post):\n"
    '    __tablename__ = "solves"\n'
    '    id = Column(ForeignKey("posts.id"), primary_key=True)\n'
    "    author_id = column_property(Column(Integer), Post.author_id)\n"
    '    _password = Column("password", String)\n',
    "app/views.py": "from sqlalchemy import select, update, insert\n"
    "from .models import User, Post, Admin, Solve\n"
    "def find(session, name):\n"
    '    return session.query(User).filter_by(name=name, email="e").all()\n'
    "def rename(user):\n"
    '    user.name = "x"\n'
    "    user.created += 1\n"
    "    return user.email\n"
    "def bulk(session):\n"
    '    session.execute(update(Post).where(Post.id == 1).values(title="t", author_id=2))\n'
    '    session.execute(insert(Post).values({"title": "u"}))\n'
    '    return session.execute(update(User).values({User.email: "z"}))\n'
    "def make():\n"
    '    return Post(title="v", author_id=1)\n'
    "def joined(session):\n"
    '    return session.query(User).join(Post).filter_by(title="w")\n'
    "def admins(session):\n"
    "    return session.query(Admin).filter_by(level=2)\n"
    "def solved(session):\n"
    '    return session.query(Solve).filter_by(author_id=1, title="x")\n',
}

MODEL = "store/src/main/java/shop/model/"
WORKSPACE = {
    "store/pom.xml": "<project><artifactId>store</artifactId></project>",
    "store/src/main/resources/schema.sql": (
        "-- CREATE TABLE commented_out (id INT);\n"
        "CREATE TABLE IF NOT EXISTS public.Orders (id INT);\n"
        "create table `line_item` (id int);\n"
        "CREATE TEMPORARY TABLE scratch (id INT);\n"
        "INSERT INTO orders VALUES ('CREATE TABLE in_a_string (x INT)');\n"
    ),
    MODEL + "Order.java": "package shop.model;\n"
    "import jakarta.persistence.*;\n"
    "@Entity\n"
    "@Table(name = Order.TABLE)\n"
    "public class Order {\n"
    '  static final String TABLE = "orders";\n'
    "  @ManyToMany\n"
    '  @JoinTable(name = "order_tags")\n'
    "  java.util.Set<String> tags;\n"
    "}\n",
    MODEL + "LineItem.java": "package shop.model;\n"
    "import javax.persistence.Entity;\n"
    "@Entity\n"
    "public class LineItem { }\n",
    MODEL + "Audit.java": "package shop.model;\n"
    "import org.hibernate.annotations.Entity;\n"
    "@Entity\n"
    "public class Audit { }\n",
    "store/src/main/java/shop/data/OrderRepository.java": "package shop.data;\n"
    "import org.springframework.data.jpa.repository.JpaRepository;\n"
    "import shop.model.Order;\n"
    "public interface OrderRepository extends JpaRepository<Order, Long> { }\n",
    "store/src/main/java/shop/data/LineItemReader.java": "package shop.data;\n"
    "import org.springframework.data.repository.PagingAndSortingRepository;\n"
    "import shop.model.*;\n"
    "public interface LineItemReader\n"
    "    extends PagingAndSortingRepository<shop.model.LineItem, Long> { }\n",
    "store/src/main/java/shop/data/Other.java": "package shop.data;\n"
    "import com.example.JpaRepository;\n"
    "import shop.model.Order;\n"
    "public interface Other extends JpaRepository<Order, Long> { }\n",
    "store/src/main/java/shop/data/Unknown.java": "package shop.data;\n"
    "import org.springframework.data.repository.CrudRepository;\n"
    "public interface Unknown extends CrudRepository<Missing, Long> { }\n",
    "store/src/test/java/shop/TestRepo.java": "package shop;\n"
    "import org.springframework.data.repository.CrudRepository;\n"
    "import shop.model.Order;\n"
    "public interface TestRepo extends CrudRepository<Order, Long> { }\n",
    "report/pom.xml": "<project><artifactId>report</artifactId></project>",
    "report/src/main/resources/db/V1__init.sql": "CREATE TABLE orders (id INT);\n",
}


def shared_datasource_files():
    """Three services; billing and report share one persistent database."""
    entity = (
        "package {p};\nimport jakarta.persistence.*;\n"
        '@Entity @Table(name = "orders") public class Order {{ }}\n'
    )
    repository = (
        "package {p};\nimport org.springframework.data.repository.{base};\n"
        "public interface Orders extends {base}<Order, Long> {{ }}\n"
    )
    files = {}
    for module, url, base in (
        ("billing", "jdbc:postgresql://db:5432/shop", "CrudRepository"),
        ("report", "jdbc:postgresql://db:5432/shop", "PagingAndSortingRepository"),
        ("cache", "jdbc:h2:mem:cache", "PagingAndSortingRepository"),
    ):
        java = f"{module}/src/main/java/{module}/"
        files[f"{module}/pom.xml"] = (
            f"<project><artifactId>{module}</artifactId></project>"
        )
        files[f"{module}/src/main/resources/application.yml"] = (
            f"spring:\n  datasource:\n    url: {url}\n"
        )
        files[java + "Order.java"] = entity.format(p=module)
        files[java + "Orders.java"] = repository.format(p=module, base=base)
    return files


def write(directory, files):
    for name, text in files.items():
        path = Path(directory) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


class DdlTests(unittest.TestCase):
    def test_create_table_statements(self):
        found = extract_ddl(
            "s.sql", WORKSPACE["store/src/main/resources/schema.sql"].encode()
        )
        self.assertEqual(
            [(d.line, d.name, d.schema) for d in found],
            [(2, "orders", "public"), (3, "line_item", None)],
        )
        self.assertEqual(
            [
                d.name
                for d in extract_ddl("q.sql", b'CREATE TABLE "Mixed Case" (x INT);')
            ],
            ["mixed case"],
        )
        self.assertIsNone(extract_ddl("bad.sql", b"\xff\xfe"))

    def test_a_file_only_another_warehouse_tokenizes(self):
        # Snowflake's stage names (@stage, file:// URLs) are no token of the
        # DDL dialects; another sqlglot dialect splits the file, and its
        # CREATE TABLE statements are read as usual.
        text = b"""CREATE TABLE pages (user_id VARCHAR(8), path VARCHAR(32));
PUT file:///tmp/csv/*.csv @csv_staging auto_compress=true;
COPY INTO pages from @csv_staging/pages.csv.gz on_error = 'skip_file';
remove @csv_staging pattern='.*.csv.gz';
"""
        found = extract_ddl("load.sql", text)
        self.assertEqual([(d.line, d.name) for d in found], [(1, "pages")])

    def test_an_unreadable_sql_file_is_named_and_the_run_completes(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, {"db/schema.sql": "CREATE TABLE orders (id INT);\n"})
            (Path(directory) / "db/latin1.sql").write_bytes(b"-- caf\xe9\n")
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["python"])
            )
        metrics = output.metadata.custom_metrics
        self.assertEqual(metrics["analysis_status"], "succeeded")
        self.assertIn(
            "sql_file_unread: db/latin1.sql: not UTF-8 text, or no sqlglot "
            "dialect tokenizes it",
            output.metadata.warnings,
        )
        # Publishing takes the run; the warning stays on it.
        _combine([output], "r", None, WriteCoordinatorConfig())

    def test_a_database_dump_reads_around_its_copied_rows(self):
        # pg_dump writes each table's rows after a psql COPY ... FROM stdin,
        # up to a line holding \\.; the rows are data, with quotes that
        # never close, not SQL.
        text = b"""CREATE TABLE public.realm (id varchar(36) NOT NULL);
COPY public.realm (id) FROM stdin;
it's\tquoted
\\.

CREATE TABLE public.client (
    id varchar(36) NOT NULL,
    realm_id varchar(36) REFERENCES public.realm (id)
);
"""
        found = extract_ddl("dump.sql", text)
        self.assertEqual(
            [(d.line, d.name) for d in found], [(1, "realm"), (6, "client")]
        )
        keys, unparsed = extract_foreign_keys("dump.sql", text)
        self.assertEqual(unparsed, [])
        self.assertEqual(len(keys), 1)

    def test_create_table_readers(self):
        text = b"""-- a comment; not a statement end
CREATE TEMPORARY TABLE scratch (x INT);
CREATE FUNCTION f() RETURNS void AS $$ BEGIN CREATE TABLE inner_t (x INT); END $$ LANGUAGE plpgsql;
CREATE TABLE IF NOT EXISTS events
(
  id String CODEC(ZSTD(1))
) ENGINE = MergeTree ORDER BY id;
CREATE TABLE "Ids" (
  seq bigint GENERATED ALWAYS AS IDENTITY (sequence name "s" INCREMENT BY 1),
  n int
);
CREATE TABLE broken (((;
"""
        found = extract_ddl("m.sql", text)
        self.assertEqual(
            [(d.line, d.name, d.schema, d.reader) for d in found],
            [
                (4, "events", None, "sqlglot"),
                # sqlglot rejects the sequence options; PostgreSQL reads them.
                (8, "ids", None, "postgres"),
                (12, "broken", None, "tokens_not_parsed"),
            ],
        )

    def test_foreign_keys(self):
        text = b"""CREATE TABLE users (id int PRIMARY KEY);
CREATE TABLE orders (
  id int,
  user_id int REFERENCES public.users (id) ON DELETE CASCADE,
  a int, b int,
  CONSTRAINT pair FOREIGN KEY (a, b) REFERENCES "Pairs" (x, y)
);
CREATE TEMPORARY TABLE scratch (u int REFERENCES users (id));
ALTER TABLE ONLY public.orders
  ADD CONSTRAINT owner FOREIGN KEY (user_id) REFERENCES public.users(id);
CREATE TABLE `m` (`x` int, FOREIGN KEY (`x`) REFERENCES `users` (`id`));
CREATE TABLE odd (x int REFERENCES users NOT SQL AT ALL (((;
"""
        found, unparsed = extract_foreign_keys("m.sql", text)
        self.assertEqual(
            sorted(
                (
                    k.line,
                    k.table,
                    k.references,
                    k.columns,
                    k.referenced_columns,
                    k.on_delete,
                )
                for k in found
            ),
            [
                (4, "orders", "users", ("user_id",), ("id",), "CASCADE"),
                (6, "orders", "pairs", ("a", "b"), ("x", "y"), None),
                (10, "orders", "users", ("user_id",), ("id",), None),
                (11, "m", "users", ("x",), ("id",), None),
            ],
        )
        self.assertEqual(unparsed, [12])
        self.assertIsNone(extract_foreign_keys("bad.sql", b"\xff\xfe"))

    def test_foreign_key_edges(self):
        files = {
            "pyproject.toml": '[project]\nname = "shop"\n',
            "db/schema.sql": "CREATE TABLE users (id int);\n"
            "CREATE TABLE orders (id int, user_id int REFERENCES users (id));\n"
            "CREATE TABLE odd (x int REFERENCES users NOT SQL (((;\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["python"])
            )
        keys = [r for r in output.relationships if r.type == "REFERENCES_TABLE"]
        self.assertEqual(
            [
                (
                    r.source_match["qualified_name"].rsplit("::", 1)[-1],
                    r.target_match["qualified_name"].rsplit("::", 1)[-1],
                    r.properties["rule_id"],
                    r.properties["columns"],
                    r.properties["line"],
                )
                for r in keys
            ],
            [
                (
                    "orders",
                    "users",
                    "data-contracts.sql-foreign-key",
                    ["user_id"],
                    2,
                )
            ],
        )
        self.assertEqual(
            output.metadata.custom_metrics["foreign_keys"],
            {
                "sql": 1,
                "prisma": 0,
                "code": 0,
                "sql_not_parsed": 1,
                "sql_dropped": 0,
                "sql_drops_naming_no_key": 0,
                "sql_rollback_files": 0,
                "drizzle_snapshot": 0,
                "drizzle_snapshot_unread": 0,
                "prisma_migration_files_superseded": 0,
            },
        )
        self.assertIn(
            "foreign_key_not_parsed: db/schema.sql:3: no sqlglot dialect parses "
            "this statement, so its foreign keys are not read",
            output.metadata.warnings,
        )

    def test_drizzle_snapshot_states_the_foreign_keys(self):
        snapshot = {
            "version": "7",
            "dialect": "postgresql",
            "tables": {
                "public.posts": {
                    "name": "posts",
                    "foreignKeys": {
                        "posts_author_id_users_id_fk": {
                            "name": "posts_author_id_users_id_fk",
                            "tableFrom": "posts",
                            "tableTo": "users",
                            "columnsFrom": ["author_id"],
                            "columnsTo": ["id"],
                            "onDelete": "cascade",
                        }
                    },
                },
                "public.users": {"name": "users", "foreignKeys": {}},
            },
        }
        files = {
            "package.json": '{"name": "app"}',
            "drizzle/meta/_journal.json": '{"entries": [{"idx": 0}, {"idx": 1}]}',
            # The first snapshot still has the key the second migration drops.
            "drizzle/meta/0000_snapshot.json": "{}",
            "drizzle/meta/0001_snapshot.json": json.dumps(snapshot, indent=2),
            "drizzle/0000_init.sql": "CREATE TABLE users (id int);\n"
            "CREATE TABLE posts (id int, author_id int);\n"
            "CREATE TABLE tags (id int, user_id int REFERENCES users (id));\n"
            "DO $$ BEGIN ALTER TABLE posts ADD CONSTRAINT posts_author_id_users_id_fk"
            " FOREIGN KEY (author_id) REFERENCES users (id); END $$;\n",
            "drizzle/0001_drop.sql": "DROP TABLE tags;\n",
            "broken/meta/_journal.json": '{"entries": []}',
            "broken/0000_init.sql": "CREATE TABLE a (b int REFERENCES c (id));\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["python"])
            )
        keys = [r for r in output.relationships if r.type == "REFERENCES_TABLE"]
        self.assertEqual(
            [
                (
                    r.source_match["qualified_name"].rsplit("::", 1)[-1],
                    r.target_match["qualified_name"].rsplit("::", 1)[-1],
                    r.properties["rule_id"],
                    r.properties["file_path"],
                    r.properties["line"],
                    r.properties.get("on_delete"),
                )
                for r in keys
            ],
            [
                (
                    "a",
                    "c",
                    "data-contracts.sql-foreign-key",
                    "broken/0000_init.sql",
                    1,
                    None,
                ),
                (
                    "posts",
                    "users",
                    "data-contracts.drizzle-foreign-key",
                    "drizzle/meta/0001_snapshot.json",
                    8,
                    "CASCADE",
                ),
            ],
        )
        metrics = output.metadata.custom_metrics["foreign_keys"]
        # The folder whose last snapshot is missing is read migration by
        # migration, and the warning says so.
        self.assertEqual(
            (metrics["sql"], metrics["drizzle_snapshot"]),
            (1, 1),
        )
        self.assertEqual(metrics["drizzle_snapshot_unread"], 1)
        self.assertTrue(
            any(
                w.startswith("drizzle_snapshot_unread: drizzle-kit snapshot of broken")
                for w in output.metadata.warnings
            ),
            output.metadata.warnings,
        )

    def test_foreign_key_drops(self):
        text = b"""ALTER TABLE "Signature" DROP CONSTRAINT "Signature_fieldId_fkey";
ALTER TABLE IF EXISTS accounts DROP CONSTRAINT IF EXISTS accounts_owner_fkey;
ALTER TABLE m DROP FOREIGN KEY m_ibfk_1;
DROP TABLE IF EXISTS "Share", tags CASCADE;
ALTER TABLE a DROP COLUMN b;
DROP INDEX i;
ALTER TABLE "posts_new" RENAME TO "Posts";
ALTER TABLE a RENAME COLUMN x TO y;
RENAME TABLE m TO n;
"""
        found, unparsed = extract_schema_changes("m.sql", text)
        self.assertEqual(
            [(d.line, d.table, getattr(d, "constraint", d)) for d in found[:5]],
            [
                (1, "signature", "signature_fieldid_fkey"),
                (2, "accounts", "accounts_owner_fkey"),
                (3, "m", "m_ibfk_1"),
                (4, "share", None),
                (4, "tags", None),
            ],
        )
        self.assertEqual(
            [(r.line, r.table, r.new_name) for r in found[5:]],
            [(7, "posts_new", "posts")],
        )
        # MySQL's RENAME TABLE has no sqlglot parse: its line is reported,
        # not read as no change.
        self.assertEqual(unparsed, [9])

    def test_migration_sets(self):
        self.assertEqual(
            [
                migration_set(p)
                for p in (
                    "prisma/migrations/20230404_initial_migration/migration.sql",
                    "db/migration/V2__users.sql",
                    "schema.sql",
                )
            ],
            ["prisma/migrations", "db/migration", "schema.sql"],
        )

    def test_migrations_replay_dropped_foreign_keys(self):
        files = {
            "package.json": '{"name": "app"}',
            "db/migrations/V1__init.sql": "CREATE TABLE users (id int);\n"
            "CREATE TABLE posts (id int, author_id int REFERENCES users (id));\n"
            "CREATE TABLE tags (id int, user_id int REFERENCES users (id));\n"
            "CREATE TABLE notes (id int, post_id int,\n"
            "  CONSTRAINT notes_post FOREIGN KEY (post_id) REFERENCES posts (id));\n",
            # V2 sorts before V10: the key is changed, then the table dropped.
            "db/migrations/V2__on_delete.sql": "ALTER TABLE notes DROP CONSTRAINT "
            "notes_post;\nALTER TABLE notes ADD CONSTRAINT notes_post FOREIGN KEY "
            "(post_id) REFERENCES posts (id) ON DELETE CASCADE;\n"
            "ALTER TABLE posts DROP CONSTRAINT posts_pkey;\n",
            "db/migrations/V10__drop.sql": "DROP TABLE tags;\n"
            "ALTER TABLE posts DROP CONSTRAINT posts_author_id_fkey;\n",
            # A rollback is not part of the schema the migrations build.
            "db/migrations/V10__drop.down.sql": "CREATE TABLE tags (id int, "
            "user_id int REFERENCES users (id));\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["python"])
            )
        keys = [r for r in output.relationships if r.type == "REFERENCES_TABLE"]
        self.assertEqual(
            [
                (
                    r.source_match["qualified_name"].rsplit("::", 1)[-1],
                    r.target_match["qualified_name"].rsplit("::", 1)[-1],
                    r.properties["file_path"],
                    r.properties["line"],
                    r.properties.get("on_delete"),
                )
                for r in keys
            ],
            [("notes", "posts", "db/migrations/V2__on_delete.sql", 2, "CASCADE")],
        )
        metrics = output.metadata.custom_metrics["foreign_keys"]
        self.assertEqual(
            (
                metrics["sql"],
                metrics["sql_dropped"],
                metrics["sql_drops_naming_no_key"],
                metrics["sql_rollback_files"],
            ),
            (1, 3, 1, 1),
        )

    def test_rollback_migrations(self):
        for path in (
            "db/migrations/0001_init.down.sql",
            "migrations/0001_init/down.sql",
            "database/migrations/down/2022.10.07.users.sql",
            "db/migrate/rollback/0001.sql",
        ):
            self.assertTrue(is_rollback_migration(path), path)
        for path in (
            "database/migrations/2022.10.07.users.sql",
            # A folder named down outside a migrations folder is not one.
            "scripts/down/reset.sql",
            "db/migrations/0002_countdown.sql",
        ):
            self.assertFalse(is_rollback_migration(path), path)

    def test_a_rollback_folder_drops_no_table(self):
        files = {
            "package.json": '{"name": "app"}',
            "database/migrations/2022.users.sql": "CREATE TABLE users (id int);\n",
            "database/migrations/down/2022.users.sql": "DROP TABLE users;\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["python"])
            )
        tables = [
            n.properties["qualified_name"].rsplit("::", 1)[-1]
            for n in output.nodes
            if "DbTable" in n.labels
        ]
        self.assertEqual(tables, ["users"])

    def test_an_undo_section_of_a_migration_file_is_not_schema(self):
        # Runners that keep a migration's undo in the same file mark where
        # it starts; the undo statements run only on rollback.
        files = {
            "package.json": '{"name": "app"}',
            "db/migrations/0001_init.sql": "-- +goose Up\n"
            "CREATE TABLE users (id int, token text);\n"
            "CREATE TABLE events (id int);\n"
            "-- +goose Down\n"
            "DROP TABLE events;\n"
            "DROP TABLE users;\n",
            "db/migrations/0002_rename.sql": "-- migrate:up\n"
            "ALTER TABLE users RENAME COLUMN token TO auth_key;\n"
            "ALTER TABLE users ADD COLUMN provider text;\n"
            "-- migrate:down\n"
            "ALTER TABLE users DROP COLUMN provider;\n"
            "ALTER TABLE users RENAME COLUMN auth_key TO token;\n",
            "db/migrations/0003_audit.sql": "CREATE TABLE audit (id int);\n"
            "---- create above / drop below ----\n"
            "DROP TABLE audit;\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["python"])
            )
        tables = sorted(
            n.properties["name"] for n in output.nodes if "DbTable" in n.labels
        )
        self.assertEqual(tables, ["audit", "events", "users"])
        columns = sorted(
            r.target_match["qualified_name"].split("::")[-1]
            for r in output.relationships
            if r.type == "DECLARES"
            and "DbColumn" in r.target_labels
            and r.target_match["qualified_name"].split("::")[-3] == "users"
        )
        self.assertEqual(columns, ["auth_key", "id", "provider"])

    def test_column_changes(self):
        text = b"""ALTER TABLE users ADD COLUMN email text, ADD age int;
ALTER TABLE users DROP COLUMN IF EXISTS age, DROP COLUMN nick;
ALTER TABLE "Users" RENAME COLUMN "Name" TO full_name;
ALTER TABLE `m` CHANGE `a` `b` int;
ALTER TABLE users ALTER COLUMN email TYPE varchar(80);
ALTER TABLE users ADD CONSTRAINT u UNIQUE (email);
"""
        found, unparsed = extract_column_changes("m.sql", text)
        self.assertEqual(
            [(c.line, c.table, c.action, c.column, c.new_name) for c in found],
            [
                (1, "users", "add", "email", None),
                (1, "users", "add", "age", None),
                (2, "users", "drop", "age", None),
                (2, "users", "drop", "nick", None),
                # A quoted name keeps its case, as Postgres keeps it.
                (3, "users", "rename", "Name", "full_name"),
                (4, "m", "rename", "a", "b"),
            ],
        )
        self.assertEqual(unparsed, [])

    def test_column_changes_inside_plpgsql(self):
        text = b"""DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM information_schema.columns) THEN
    ALTER TABLE channels ADD COLUMN lastrootpostat bigint;
  END IF;
  EXECUTE 'CREATE INDEX i ON channels (id)';
END $$;
DO $$ BEGIN EXECUTE 'ALTER TABLE ' || t || ' ADD c int'; END $$;
CREATE OR REPLACE FUNCTION f() RETURNS void AS $f$
BEGIN
  ALTER TABLE posts DROP COLUMN z;
END;
$f$ LANGUAGE plpgsql;
"""
        found, unparsed = extract_column_changes("m.sql", text)
        # A DO block runs with the migration: libpg_query reads its body.
        self.assertEqual(
            [(c.line, c.table, c.action, c.column) for c in found],
            [(4, "channels", "add", "lastrootpostat")],
        )
        # Dynamic SQL that may ALTER any table, and a function body that
        # runs only if called, leave columns unknown.
        self.assertEqual(unparsed, [(8, None), (11, "posts")])

    def test_columns_postgres_reads_when_sqlglot_does_not(self):
        text = b"""CREATE TABLE "roles" (
\t"id" integer PRIMARY KEY GENERATED BY DEFAULT AS IDENTITY (sequence name "roles_id_seq" INCREMENT BY 1 MINVALUE 1 MAXVALUE 2147483647 START WITH 1 CACHE 1),
\t"displayName" text NOT NULL
);
CREATE TABLE copy (LIKE roles);
CREATE TABLE snapshot AS SELECT * FROM roles;
"""
        tables = {t.name: t for t in extract_ddl("m.sql", text)}
        # sqlglot rejects the identity's sequence options; PostgreSQL's
        # parser reads them, keeping the quoted name's case.
        self.assertEqual(tables["roles"].reader, "postgres")
        self.assertTrue(tables["roles"].columns_read)
        self.assertEqual([c[0] for c in tables["roles"].columns], ["id", "displayName"])
        # Columns copied from elsewhere are not listed, so not complete.
        self.assertFalse(tables["copy"].columns_read)
        self.assertFalse(tables["snapshot"].columns_read)
        found, unparsed = extract_column_changes(
            "n.sql",
            b'ALTER TABLE "roles" ADD CONSTRAINT u UNIQUE USING INDEX u;\n'
            b"ALTER TABLE roles ALTER COLUMN id SET STATISTICS 50, ADD note text;\n",
        )
        self.assertEqual(
            [(c.line, c.table, c.action, c.column) for c in found],
            [(2, "roles", "add", "note")],
        )
        self.assertEqual(unparsed, [])

    def test_migrations_replay_columns(self):
        files = {
            "package.json": '{"name": "app"}',
            "db/migrations/0001_init.sql": "CREATE TABLE users (\n"
            "  id int PRIMARY KEY,\n"
            "  name text,\n"
            "  nick text\n"
            ");\n",
            "db/migrations/0002_change.sql": "ALTER TABLE users ADD COLUMN email text;\n"
            "ALTER TABLE users DROP COLUMN nick;\n"
            "ALTER TABLE users RENAME COLUMN name TO full_name;\n"
            "ALTER TABLE users RENAME TO accounts;\n",
            # Another set whose ALTER TABLE no dialect parses: its columns
            # are not known.
            "other/schema.sql": "CREATE TABLE logs (id int);\n"
            "ALTER TABLE logs ADD COLUMN ((( broken;\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["python"])
            )
        columns = sorted(
            (
                r.target_match["qualified_name"].split("::")[-3:],
                r.source_match["qualified_name"].split("::")[-2],
                r.properties["line"],
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type == "DECLARES" and "DbColumn" in r.target_labels
        )
        self.assertEqual(
            [(c[0][0], c[0][2], c[1], c[2]) for c in columns],
            [
                ("accounts", "email", "db/migrations/0002_change.sql", 1),
                ("accounts", "full_name", "db/migrations/0002_change.sql", 3),
                ("accounts", "id", "db/migrations/0001_init.sql", 2),
            ],
        )
        self.assertEqual({c[3] for c in columns}, {"data-contracts.sql-column"})
        tables = {
            n.properties["name"]: n.properties
            for n in output.nodes
            if "DbTable" in n.labels
        }
        self.assertTrue(tables["accounts"]["columns_read"])
        self.assertNotIn("columns_read", tables["logs"])
        self.assertEqual(sum(r.type == "HAS_COLUMN" for r in output.relationships), 3)
        metrics = output.metadata.custom_metrics
        self.assertEqual(
            (
                metrics["ddl_columns"],
                metrics["ddl_tables_columns_unknown"],
                metrics["ddl_alter_unparsed"],
            ),
            (3, 1, 1),
        )

    def test_cte_names_are_scoped(self):
        # A CTE is visible to the CTEs after it and to the statement it
        # belongs to; to itself only under RECURSIVE; not outside its
        # subquery.
        cases = {
            "WITH a AS (SELECT * FROM b) SELECT * FROM a": (("b",), ()),
            "WITH t AS (SELECT * FROM t) SELECT * FROM t": (("t",), ()),
            "WITH RECURSIVE r AS (SELECT 1 UNION ALL SELECT * FROM r) "
            "SELECT * FROM r": ((), ()),
            "WITH x AS (SELECT 1), y AS (SELECT * FROM x) "
            "SELECT * FROM y JOIN x ON true": ((), ()),
            "WITH c AS (SELECT 1) INSERT INTO t SELECT * FROM c": ((), ("t",)),
            "SELECT * FROM (WITH q AS (SELECT 1) SELECT * FROM q) s JOIN q ON true": (
                ("q",),
                (),
            ),
        }
        for text, expected in cases.items():
            read = statement_tables(text)
            self.assertEqual((read.reads, read.writes), expected, text)
        # Named parameters (sqlc @name, @p, @var) are bind markers; @@x and
        # an @ in a string stay.
        self.assertEqual(
            statement_tables("SELECT a FROM t WHERE b = @b AND c = '@x'").text,
            "SELECT a FROM t WHERE b = ?  AND c = '@x'",
        )
        self.assertEqual(statement_tables("SELECT @@version").text, "SELECT @@version")

    def test_statement_columns(self):
        schema = {
            "accounts": ("id", "owner", "balance"),
            "entries": ("id", "account_id", "amount"),
        }

        def columns(text):
            uses, complete = statement_columns(statement_tables(text), schema)
            return (
                sorted((u.table, u.column, u.writes) for u in uses),
                sorted(complete),
            )

        # A * expands to every column; an output alias is not a column.
        self.assertEqual(
            columns("SELECT *, owner AS o FROM accounts WHERE id = $1 ORDER BY o"),
            (
                [
                    ("accounts", "balance", False),
                    ("accounts", "id", False),
                    ("accounts", "owner", False),
                ],
                ["accounts"],
            ),
        )
        # SET writes, its value and WHERE read; a CTE is not a table.
        self.assertEqual(
            columns(
                "WITH t AS (SELECT id FROM accounts) UPDATE entries "
                "SET amount = amount + 1 WHERE account_id IN (SELECT id FROM t) "
                "RETURNING id"
            ),
            (
                [
                    ("accounts", "id", False),
                    ("entries", "account_id", False),
                    ("entries", "amount", False),
                    ("entries", "amount", True),
                    ("entries", "id", False),
                ],
                ["accounts", "entries"],
            ),
        )
        # A data-modifying CTE is read as a statement; the query around it
        # reads what it returns.
        self.assertEqual(
            columns(
                "WITH c AS (UPDATE accounts SET balance = 0 WHERE owner = $1 "
                "RETURNING id) SELECT id FROM c"
            ),
            (
                [
                    ("accounts", "balance", True),
                    ("accounts", "id", False),
                    ("accounts", "owner", False),
                ],
                ["accounts"],
            ),
        )
        # An INSERT without a column list writes every column; EXCLUDED is
        # the inserted row.
        self.assertEqual(
            columns(
                "INSERT INTO accounts VALUES (1, 'a', 0) ON CONFLICT (id) "
                "DO UPDATE SET owner = EXCLUDED.owner"
            ),
            (
                [
                    ("accounts", "balance", True),
                    ("accounts", "id", False),
                    ("accounts", "id", True),
                    ("accounts", "owner", True),
                ],
                ["accounts"],
            ),
        )
        # A name that is no column of either joined table leaves both
        # incomplete; count(*) names no column.
        self.assertEqual(
            columns(
                "SELECT a.owner FROM accounts a JOIN entries e "
                "ON e.account_id = a.id WHERE nope = 1"
            )[1],
            [],
        )
        self.assertEqual(columns("SELECT count(*) FROM accounts"), ([], ["accounts"]))

        def filtering(text):
            uses, _ = statement_columns(statement_tables(text), schema)
            return sorted((u.table, u.column) for u in uses if u.filters)

        # A read filters when the statement picks rows by the column: it is
        # compared, in a condition, with a value that names no column.
        self.assertEqual(
            filtering("SELECT amount FROM entries WHERE account_id = $1"),
            [("entries", "account_id")],
        )
        self.assertEqual(
            filtering(
                "SELECT * FROM entries WHERE account_id = ANY($1::INT[]) "
                "AND (amount > 0 OR $2 = 0)"
            ),
            [("entries", "account_id"), ("entries", "amount")],
        )
        # Listed, or joined on another table's column: no filter.
        self.assertEqual(
            filtering("SELECT account_id, amount FROM entries ORDER BY id"), []
        )
        self.assertEqual(
            filtering(
                "SELECT a.owner FROM accounts a JOIN entries e "
                "ON e.account_id = a.id WHERE a.owner = $1"
            ),
            [("accounts", "owner")],
        )
        # A CTE named like the table it updates: its own body names the
        # table, the query after it names the CTE (sqlc's struct trick).
        shadow = (
            "WITH entries AS (UPDATE entries SET amount = @amount::int "
            "WHERE id IN (SELECT e.id FROM entries e WHERE e.account_id = @id) "
            "RETURNING *) SELECT * FROM entries ORDER BY id"
        )
        read = statement_tables(shadow)
        self.assertEqual((read.reads, read.writes), (("entries",), ("entries",)))
        self.assertEqual(columns(shadow)[1], ["entries"])
        # Text sqlglot did not read (JPQL here) has no columns.
        self.assertIsNone(
            statement_columns(
                statement_tables("SELECT a FROM Account a", jpql=True), schema
            )
        )

    def test_code_reads_and_writes_columns(self):
        files = {
            "pyproject.toml": '[project]\nname = "p"\nversion = "0"\n',
            "db/migrations/0001_init.sql": "CREATE TABLE accounts (\n"
            "  id int PRIMARY KEY,\n"
            "  owner text,\n"
            "  email text\n"
            ");\n",
            "app/repo.py": "import sqlite3\n"
            "\n"
            "\n"
            "def find(conn, key):\n"
            '    return conn.execute("SELECT owner FROM accounts WHERE id = ?", (key,))\n'
            "\n"
            "\n"
            "def touch(conn):\n"
            '    conn.execute("UPDATE accounts SET email = ? WHERE missing = 1", ("x",))\n',
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["python"])
            )
        found = sorted(
            (
                r.source_match["qualified_name"].split("::")[-2],
                r.type,
                r.target_match["qualified_name"].rpartition("::")[2],
                r.properties["line"],
                r.properties.get("columns_resolved", False),
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES", "READS_COLUMN", "WRITES_COLUMN")
        )
        self.assertEqual(
            found,
            [
                ("find", "READS", "accounts", 5, True),
                ("find", "READS_COLUMN", "id", 5, False),
                ("find", "READS_COLUMN", "owner", 5, False),
                # missing is no column of accounts: the table edge does not
                # claim every column resolved.
                ("touch", "WRITES", "accounts", 9, False),
                ("touch", "WRITES_COLUMN", "email", 9, False),
            ],
        )
        self.assertEqual(
            output.metadata.custom_metrics["sql_columns"],
            {"statements": 2, "tables_resolved": 1, "tables_unresolved": 1, "uses": 3},
        )

    def test_migrations_replay_dropped_and_renamed_tables(self):
        files = {
            "package.json": '{"name": "app"}',
            "db/migrations/0001_init.sql": "CREATE TABLE users (id int);\n"
            "CREATE TABLE tags (id int);\n"
            "CREATE TABLE posts (id int, author_id int REFERENCES users (id));\n",
            "db/migrations/0002_swap.sql": "CREATE TABLE posts_new (id int,\n"
            "  author_id int REFERENCES users (id) ON DELETE CASCADE);\n"
            "DROP TABLE posts;\n"
            'ALTER TABLE "posts_new" RENAME TO "posts";\n'
            "DROP TABLE tags;\n",
            "db/migrations/0002_swap.down.sql": "CREATE TABLE tags (id int);\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["python"])
            )
        declared = sorted(
            (
                r.target_match["qualified_name"].rsplit("::", 1)[-1],
                r.source_match["qualified_name"].split("::")[-2],
                r.properties["line"],
            )
            for r in output.relationships
            if r.type == "DECLARES" and "DbTable" in r.target_labels
        )
        self.assertEqual(
            declared,
            [
                ("posts", "db/migrations/0002_swap.sql", 4),
                ("users", "db/migrations/0001_init.sql", 1),
            ],
        )
        keys = [
            (
                r.source_match["qualified_name"].rsplit("::", 1)[-1],
                r.target_match["qualified_name"].rsplit("::", 1)[-1],
                r.properties.get("on_delete"),
            )
            for r in output.relationships
            if r.type == "REFERENCES_TABLE"
        ]
        self.assertEqual(keys, [("posts", "users", "CASCADE")])
        metrics = output.metadata.custom_metrics
        self.assertEqual(
            (
                metrics["ddl_statements"],
                metrics["ddl_tables_dropped"],
                metrics["ddl_tables_renamed"],
            ),
            (5, 2, 1),
        )

    def test_migration_folders_for_several_databases(self):
        # Each database's folder restarts the version numbers, so the folders
        # are alternatives: every one declares the tables it creates, and a
        # later migration of one does not touch another's.
        files = {
            "go.mod": "module app\n",
            "db/migrations/mysql/0001_init.up.sql": "CREATE TABLE users (id int);\n",
            "db/migrations/mysql/0002_tags.up.sql": "CREATE TABLE tags (id int);\n",
            "db/migrations/sqlite/0001_init.up.sql": "CREATE TABLE users (id int);\n",
            "db/migrations/sqlite/0002_drop.up.sql": "DROP TABLE users;\n"
            "CREATE TABLE users (id int, name text);\n",
            # One sequence split across folders keeps one set.
            "sql/migration/v1/V1__a.sql": "CREATE TABLE notes (id int);\n",
            "sql/migration/v2/V2__b.sql": "CREATE TABLE notes (id int);\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["go"])
            )
        declared = sorted(
            (
                r.target_match["qualified_name"].rsplit("::", 1)[-1],
                r.source_match["qualified_name"].split("::")[-2],
                r.properties["line"],
            )
            for r in output.relationships
            if r.type == "DECLARES" and "DbTable" in r.target_labels
        )
        self.assertEqual(
            declared,
            [
                ("notes", "sql/migration/v1/V1__a.sql", 1),
                ("tags", "db/migrations/mysql/0002_tags.up.sql", 1),
                ("users", "db/migrations/mysql/0001_init.up.sql", 1),
                ("users", "db/migrations/sqlite/0002_drop.up.sql", 2),
            ],
        )

    def test_default_physical_names(self):
        self.assertEqual(
            [
                default_table_name(n)
                for n in ("LineItem", "Order", "HTTPRequestLog", "Pet2Owner")
            ],
            ["line_item", "order", "httprequest_log", "pet2_owner"],
        )


@unittest.skipUnless(JAVA, "Provision the java grammar")
class ToolTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        write(self.directory.name, WORKSPACE)

    def analyze(self, repo="r"):
        return asyncio.run(DataContractTool(self.directory.name).analyze(repo))

    def test_tables_mappings_and_accesses(self):
        output = self.analyze()
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2]
                if r.type != "DECLARES"
                else r.source_match["qualified_name"].split("::")[1],
                r.target_match["qualified_name"].split("::", 1)[1],
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type != "CONTAINS" and "DbColumn" not in r.target_labels
        )
        store = "store/pom.xml::db-table::"
        self.assertEqual(
            edges,
            [
                (
                    "DECLARES",
                    "report/src/main/resources/db/V1__init.sql",
                    "report/pom.xml::db-table::orders",
                    "data-contracts.sql-create-table",
                ),
                (
                    "DECLARES",
                    "store/src/main/resources/schema.sql",
                    store + "line_item",
                    "data-contracts.sql-create-table",
                ),
                (
                    "DECLARES",
                    "store/src/main/resources/schema.sql",
                    store + "orders",
                    "data-contracts.sql-create-table",
                ),
                (
                    "MAPS_TO",
                    "LineItem",
                    store + "line_item",
                    "data-contracts.jpa-default-table-name",
                ),
                (
                    "MAPS_TO",
                    "Order",
                    store + "order_tags",
                    "data-contracts.jpa-join-table",
                ),
                (
                    "MAPS_TO",
                    "Order",
                    store + "orders",
                    "data-contracts.jpa-table-annotation",
                ),
                (
                    "READS",
                    "LineItemReader",
                    store + "line_item",
                    "data-contracts.spring-data-repository",
                ),
                (
                    "READS",
                    "OrderRepository",
                    store + "orders",
                    "data-contracts.spring-data-repository",
                ),
                (
                    "WRITES",
                    "OrderRepository",
                    store + "orders",
                    "data-contracts.spring-data-repository",
                ),
                (
                    # The schema file's own INSERT.
                    "WRITES",
                    "store/src/main/resources/schema.sql",
                    store + "orders",
                    "data-contracts.sql-file-query",
                ),
            ],
        )
        for r in output.relationships:
            rule = get_rule(r.properties["rule_id"])
            self.assertEqual(r.properties["evidence_type"], rule.evidence_type)
        metrics = output.metadata.custom_metrics
        self.assertEqual(
            metrics["repository_resolution"], {"linked": 2, "not_an_entity": 1}
        )
        self.assertEqual(metrics["tables"], 4)
        self.assertEqual(metrics["association_tables"], 1)
        tables = [n for n in output.nodes if "DbTable" in n.labels]
        self.assertTrue(all("Contract" in n.labels for n in tables))
        # Same facts, same output.
        again = self.analyze()
        self.assertEqual(
            [n.properties for n in output.nodes], [n.properties for n in again.nodes]
        )
        self.assertEqual(
            metrics["snapshot_id"], again.metadata.custom_metrics["snapshot_id"]
        )

    def test_one_persistent_datasource_shares_its_tables(self):
        files = shared_datasource_files()
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            outputs = [
                asyncio.run(TreeSitterTool(directory).analyze("r", languages={"java"})),
                asyncio.run(ComponentsTool(directory).analyze("r")),
                asyncio.run(DataContractTool(directory).analyze("r")),
            ]
        tables = sorted(
            n.properties["qualified_name"]
            for n in outputs[2].nodes
            if "DbTable" in n.labels
        )
        self.assertEqual(
            tables,
            [
                "r::cache/pom.xml::db-table::orders",
                "r::datasource:jdbc:postgresql://db:5432/shop::db-table::orders",
            ],
        )
        merged, _ = _combine(outputs, "r", "rev", WriteCoordinatorConfig())
        self.assertEqual(
            [
                (
                    r.source_match["qualified_name"],
                    r.target_match["qualified_name"],
                    r.properties["rule_id"],
                )
                for r in merged.relationships
                if r.type == "USES_CONTRACT_OF"
            ],
            [
                (
                    "r::report/pom.xml::maven_module::component",
                    "r::billing/pom.xml::maven_module::component",
                    "components.contract-consumer",
                )
            ],
        )

    def test_combined_with_tree_sitter_and_components(self):
        repo = "r"
        outputs = [
            asyncio.run(
                TreeSitterTool(self.directory.name).analyze(repo, languages={"java"})
            ),
            asyncio.run(ComponentsTool(self.directory.name).analyze(repo)),
            self.analyze(repo),
        ]
        merged, _ = _combine(outputs, repo, "rev", WriteCoordinatorConfig())
        symbols = {
            n.properties["qualified_name"]
            for n in outputs[0].nodes
            if "Symbol" in n.labels
        }
        sources = {
            r.source_match["qualified_name"]
            for r in outputs[2].relationships
            if r.type in ("MAPS_TO", "READS", "WRITES")
        }
        # Code is a symbol; a SQL file's own statements belong to its File.
        files = {
            n.properties["qualified_name"]
            for n in outputs[2].nodes
            if "File" in n.labels
        }
        self.assertTrue(sources <= symbols | files)
        declared = [
            r
            for r in merged.relationships
            if r.type == "DECLARES" and "DbTable" in r.target_labels
        ]
        self.assertEqual(len(declared), 3)


@unittest.skipUnless(PYTHON, "Provision the python grammar")
class DjangoTests(unittest.TestCase):
    TABLES = [
        ("MAPS_TO", "Line", "sales_line", "django-default-table-name", None),
        ("MAPS_TO", "Order", "store_order", "django-default-table-name", None),
        ("MAPS_TO", "Order", "store_order_tags", "django-many-to-many-table", "tags"),
        ("MAPS_TO", "Tag", "shop_tags", "django-db-table", None),
    ]

    def analyze(self, with_index):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, DJANGO)
            indexes = (self.index(directory),) if with_index else ()
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["python"], scip_indexes=indexes
                )
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
                r.properties.get("member"),
            )
            for r in output.relationships
        )
        return edges, output.metadata

    def index(self, directory):
        """A scip-python index of DJANGO's model names, ingested. Urgent is
        not imported in views.py, so the index records no reference there."""
        import deepthought
        from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

        orders = "scip-python python site 0 `shop.models.orders`/"
        documents = {
            "shop/models/orders.py": [
                (3, "Tag", orders + "Tag#", True),
                (6, "Order", orders + "Order#", True),
                (8, "Line", orders + "Line#", True),
                (11, "Urgent", orders + "Urgent#", True),
                (11, "Order", orders + "Order#", False),
                (14, "Plain", orders + "Plain#", True),
            ],
            "shop/migrations/0002_close.py": [
                (1, "Order", "local 0", True),
                (2, "Order", "local 0", False),
            ],
            "shop/views.py": [
                (0, "Order", orders + "Order#", False),
                (0, "Tag", orders + "Tag#", False),
                (1, "Order", orders + "Order#", False),
                (3, "Order", orders + "Order#", False),
                (4, "Tag", orders + "Tag#", False),
                (8, "Plain", orders + "Plain#", False),
            ],
        }
        index = wire.Index()
        index.metadata.tool_info.name = "scip-python"
        index.metadata.tool_info.version = "0.6.8"
        for path, occurrences in documents.items():
            lines = DJANGO[path].split("\n")
            document = index.documents.add(relative_path=path)
            for line, text, symbol, definition in occurrences:
                column = lines[line].index(text)
                document.occurrences.add(
                    symbol=symbol,
                    range=[line, column, column + len(text)],
                    symbol_roles=wire.Definition if definition else 0,
                )
        path = Path(directory) / ".index.scip"
        path.write_bytes(index.SerializeToString())
        return deepthought.ingest_scip(path, repository_id="r"), "sha256:test"

    def test_models_and_tables_without_an_index(self):
        edges, metadata = self.analyze(False)
        self.assertEqual(edges, self.TABLES)
        metrics = metadata.custom_metrics
        self.assertEqual(metrics["django_models"], 4)
        # The indexer decides what a name is: no manager call is read, and
        # the run says so.
        self.assertEqual(
            metrics["django_access_resolution"],
            {
                "linked_scip": 0,
                "historical": 0,
                "not_a_model": 0,
                "scip_no_reference": 0,
                "no_scip_index": 6,
            },
        )
        self.assertEqual(metrics["analysis_status"], "partial")
        self.assertIn(
            "no_scip_index: 2 files calling Django managers have no scip-python "
            "index, so their queries are not read; run deepthought index-scip "
            "and pass the index",
            metadata.warnings,
        )

    def test_manager_calls_resolved_through_a_scip_index(self):
        edges, metadata = self.analyze(True)
        rule = "django-scip-manager-call"
        # The migration's Order is the store app's model, by get_model.
        historical = "django-historical-manager-call"
        self.assertEqual(
            edges,
            sorted(
                self.TABLES
                + [
                    ("READS", "close", "shop_tags", rule, None),
                    ("READS", "close", "store_order", rule, None),
                    ("READS", "close", "store_order", historical, None),
                    ("READS", "shop/views.py", "store_order", rule, None),
                    ("WRITES", "close", "shop_tags", rule, None),
                    ("WRITES", "close", "store_order", rule, None),
                    ("WRITES", "close", "store_order", historical, None),
                ]
            ),
        )
        self.assertEqual(
            metadata.custom_metrics["django_access_resolution"],
            {
                "linked_scip": 3,
                "historical": 1,
                "not_a_model": 1,
                "scip_no_reference": 1,
                "no_scip_index": 0,
            },
        )


SQLALCHEMY = {
    "pyproject.toml": '[project]\nname = "app"\n',
    "app/models.py": "import sqlalchemy as sa\n"
    "from sqlalchemy.orm import DeclarativeBase\n"
    "from mylib import Table\n"
    "class Base(DeclarativeBase):\n"
    "    pass\n"
    "class User(Base):\n"
    '    __tablename__ = "users"\n'
    "class Account(Base):\n"
    '    __tablename__: str = "Accounts"\n'
    'user_tags = sa.Table("user_tags", Base.metadata)\n'
    'report = Table("not_sqlalchemy")\n',
    "app/service.py": "from sqlalchemy import select, delete\n"
    "from .models import User\n"
    "def find(db):\n"
    "    return db.session.query(User).all()\n"
    "def ids():\n"
    "    return select(User.id)\n"
    "def purge():\n"
    "    return delete(User)\n"
    "def other(db):\n"
    "    return db.session.query(Unknown)\n",
    "app/plain.py": 'class Plain:\n    __tablename__ = "not_mapped"\n',
}


SQLALCHEMY_CORE = {
    "pyproject.toml": '[project]\nname = "app"\n',
    "app/tables.py": "import sqlalchemy as sa\n"
    "metadata = sa.MetaData()\n"
    'users = sa.Table("users", metadata)\n'
    'orders = sa.Table("Orders", metadata)\n',
    "app/queries.py": "from sqlalchemy import select, insert\n"
    "from .tables import users, orders\n"
    "def find():\n"
    "    return select(users.c.id)\n"
    "def add():\n"
    "    return insert(orders)\n"
    "def drop():\n"
    "    return users.delete()\n"
    "def other(cache):\n"
    "    return cache.update({})\n",
    "app/shadow.py": "def merge(users):\n    return users.update()\n",
}


SQLALCHEMY_RELATIONS = {
    "pyproject.toml": '[project]\nname = "app"\n',
    "app/models.py": "from typing import List\n"
    "from sqlalchemy import ForeignKey\n"
    "from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship\n"
    "class Base(DeclarativeBase):\n"
    "    pass\n"
    "class User(Base):\n"
    '    __tablename__ = "users"\n'
    "    id: Mapped[int] = mapped_column(primary_key=True)\n"
    '    addresses: Mapped[List["Address"]] = relationship(lazy="selectin")\n'
    "class Address(Base):\n"
    '    __tablename__ = "addresses"\n'
    "    id: Mapped[int] = mapped_column(primary_key=True)\n"
    '    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))\n'
    '    user = relationship("User")\n',
    "app/service.py": "from sqlalchemy import select\n"
    "from sqlalchemy.orm import joinedload, selectinload\n"
    "from .models import User, Address\n"
    "def users(session):\n"
    "    return session.query(User).all()\n"
    "def addresses():\n"
    "    return select(Address).options(joinedload(Address.user))\n"
    "def named(session):\n"
    '    return session.query(Address).options(selectinload("user")).all()\n'
    "def plain(session):\n"
    "    return session.query(Address).all()\n"
    "def counted(session):\n"
    "    return session.query(User).count()\n"
    "def ids():\n"
    "    return select(User.id)\n",
}


@unittest.skipUnless(PYTHON, "Provision the python grammar")
class SqlAlchemyTests(unittest.TestCase):
    def test_relationship_loads_read_the_related_table(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, SQLALCHEMY_RELATIONS)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["python"])
            )
        # A user's addresses load with every user (lazy="selectin"); an
        # option loads an address's user, and with it the user's addresses.
        # A count or a column select returns no users to load them for.
        self.assertEqual(
            sorted(
                (
                    r.source_match["qualified_name"].split("::")[-2],
                    r.target_match["qualified_name"].rsplit("::", 1)[1],
                    r.properties["relation"],
                    r.properties["eager"],
                )
                for r in output.relationships
                if r.properties.get("rule_id")
                == "data-contracts.sqlalchemy-relation-load"
            ),
            [
                ("addresses", "addresses", "user.addresses", True),
                ("addresses", "users", "user", False),
                ("named", "addresses", "user.addresses", True),
                ("named", "users", "user", False),
                ("users", "addresses", "addresses", True),
            ],
        )

    def core(self, with_index):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, SQLALCHEMY_CORE)
            indexes = (self.core_index(directory),) if with_index else ()
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["python"], scip_indexes=indexes
                )
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES")
        )
        return edges, output.metadata.custom_metrics["sqlalchemy_access_resolution"]

    def core_index(self, directory):
        """A scip-python index of SQLALCHEMY_CORE's table variables; the
        parameter users of shadow.py is a local of its own."""
        import deepthought
        from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

        tables = "scip-python python app 0 `app.tables`/"
        documents = {
            "app/tables.py": [
                (2, "users", tables + "users.", True),
                (3, "orders", tables + "orders.", True),
            ],
            "app/queries.py": [
                (1, "users", tables + "users.", False),
                (3, "users", tables + "users.", False),
                (5, "orders", tables + "orders.", False),
                (7, "users", tables + "users.", False),
            ],
            "app/shadow.py": [
                (0, "users", "local 0", True),
                (1, "users", "local 0", False),
            ],
        }
        index = wire.Index()
        index.metadata.tool_info.name = "scip-python"
        index.metadata.tool_info.version = "0.6.8"
        for path, occurrences in documents.items():
            lines = SQLALCHEMY_CORE[path].split("\n")
            document = index.documents.add(relative_path=path)
            for line, text, symbol, definition in occurrences:
                column = lines[line].index(text)
                document.occurrences.add(
                    symbol=symbol,
                    range=[line, column, column + len(text)],
                    symbol_roles=wire.Definition if definition else 0,
                )
        path = Path(directory) / ".index.scip"
        path.write_bytes(index.SerializeToString())
        return deepthought.ingest_scip(path, repository_id="r"), "sha256:test"

    def test_core_statements_on_table_variables(self):
        edges, counts = self.core(False)
        # By name: the parameter of shadow.py is no import, so its update
        # is not read; cache is no Table.
        self.assertEqual(
            edges,
            [
                ("READS", "find", "users", "sqlalchemy-core-table"),
                ("WRITES", "add", "orders", "sqlalchemy-core-table"),
                ("WRITES", "drop", "users", "sqlalchemy-core-table"),
            ],
        )
        self.assertEqual(
            (
                counts["core_table"],
                counts["core_table_scip"],
                counts["core_not_a_table"],
            ),
            (3, 0, 1),
        )

    def test_core_statements_through_a_scip_index(self):
        edges, counts = self.core(True)
        self.assertEqual(
            edges,
            [
                ("READS", "find", "users", "sqlalchemy-scip-core-table"),
                ("WRITES", "add", "orders", "sqlalchemy-scip-core-table"),
                ("WRITES", "drop", "users", "sqlalchemy-scip-core-table"),
            ],
        )
        self.assertEqual(
            (
                counts["core_table"],
                counts["core_table_scip"],
                counts["core_not_a_table"],
            ),
            (0, 3, 1),
        )

    def test_mapped_classes_tables_and_statements(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, SQLALCHEMY)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["python"])
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
        )
        self.assertEqual(
            edges,
            [
                ("DECLARES", "app/models.py", "user_tags", "sqlalchemy-table"),
                ("MAPS_TO", "Account", "accounts", "sqlalchemy-tablename"),
                ("MAPS_TO", "User", "users", "sqlalchemy-tablename"),
                ("READS", "find", "users", "sqlalchemy-session-query"),
                ("READS", "ids", "users", "sqlalchemy-statement"),
                ("WRITES", "purge", "users", "sqlalchemy-statement"),
            ],
        )
        self.assertEqual(
            output.metadata.custom_metrics["sqlalchemy_access_resolution"],
            {
                "linked": 3,
                "linked_scip": 0,
                "not_a_mapped_class": 1,
                "scip_not_a_mapped_class": 0,
                "instance_no_scip_index": 0,
                "instance_method_unresolved": 0,
                "instance_not_session": 0,
                "instance_type_unknown": 0,
                "core_table": 0,
                "core_table_scip": 0,
                "core_not_a_table": 0,
                "generic": {
                    "lookups": 0,
                    "lookups_unbound": 0,
                    "classes": 0,
                    "calls": 0,
                    "values": 0,
                    "row_writes": 0,
                },
            },
        )


SQLMODEL = {
    "pyproject.toml": '[project]\nname = "app"\n',
    "app/models.py": "from sqlmodel import SQLModel\n"
    "class ItemBase(SQLModel):\n"
    "    title: str\n"
    "class Item(ItemBase, table=True):\n"
    "    id: int\n"
    "class Hero(SQLModel, table=True):\n"
    '    __tablename__ = "heroes"\n'
    "class ItemPublic(ItemBase):\n"
    "    pass\n"
    "class Other(Unknown, table=True):\n"
    "    pass\n",
    # A migration's frozen copy of a model of the same name.
    "app/migrations/v1.py": "from sqlalchemy.orm import declarative_base\n"
    "Base = declarative_base()\n"
    "class Item(Base):\n"
    '    __tablename__ = "old_items"\n',
    "app/routes.py": "from sqlmodel import select\n"
    "from .models import Item, Hero\n"
    "def list_items(session):\n"
    "    return session.exec(select(Item)).all()\n"
    "def one(session, key):\n"
    "    return session.get(Item, key)\n"
    "def heroes():\n"
    "    return Hero.query.all()\n"
    "def missing(session):\n"
    "    return session.get(Missing, 1)\n"
    "def create(session):\n"
    "    hero = Hero()\n"
    "    session.add(hero)\n"
    "    session.refresh(hero)\n"
    "def other(cache):\n"
    "    item = Item()\n"
    "    cache.add(item)\n"
    "def untyped(session, x):\n"
    "    session.delete(x)\n"
    "Dep = Annotated[Hero, object()]\n"
    "def typed(session, hero: Dep):\n"
    "    session.add(hero)\n"
    "def fetched(session, key):\n"
    "    item = session.get(Item, key)\n"
    "    session.delete(item)\n"
    "def made() -> Hero | None:\n"
    "    return None\n"
    "def from_call(session):\n"
    "    hero = made()\n"
    "    session.refresh(hero)\n",
}


@unittest.skipUnless(PYTHON, "Provision the python grammar")
class SqlModelTests(unittest.TestCase):
    def analyze(self, with_index):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, SQLMODEL)
            indexes = (self.index(directory),) if with_index else ()
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["python"], scip_indexes=indexes
                )
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if "column" not in r.properties["rule_id"]
        )
        self.columns = sorted(
            r.target_match["qualified_name"].split("::db-table::")[-1]
            for r in output.relationships
            if r.type == "HAS_COLUMN"
        )
        return edges, output.metadata.custom_metrics

    def test_sqlmodel_table_fields_are_columns(self):
        # Item's own id and the title of the non-table SQLModel it extends;
        # ItemPublic is no table.
        self.analyze(False)
        self.assertEqual(self.columns, ["item::column::id", "item::column::title"])

    def index(self, directory):
        """A scip-python index of SQLMODEL's names, ingested."""
        import deepthought
        from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

        package = "scip-python python app 0 "
        models = package + "`app.models`/"
        routes = package + "`app.routes`/"
        session = (
            "scip-python python SQLAlchemy 2.0.0 `sqlalchemy.orm.session`/Session#"
        )
        documents = {
            "app/models.py": [
                (1, "ItemBase", models + "ItemBase#", True),
                (3, "Item", models + "Item#", True),
                (3, "ItemBase", models + "ItemBase#", False),
                (5, "Hero", models + "Hero#", True),
            ],
            "app/migrations/v1.py": [
                (2, "Item", package + "`app.migrations.v1`/Item#", True),
            ],
            "app/routes.py": [
                (3, "Item", models + "Item#", False),
                (5, "Item", models + "Item#", False),
                (7, "Hero", models + "Hero#", False),
                (11, "hero", "local 0", True),
                (11, "Hero", models + "Hero#", False),
                (12, "add", session + "add().", False),
                (12, "hero", "local 0", False),
                (13, "refresh", session + "refresh().", False),
                (13, "hero", "local 0", False),
                (15, "item", "local 1", True),
                (
                    16,
                    "add",
                    "scip-python python stdlib 3.11 `builtins`/set#add().",
                    False,
                ),
                (16, "item", "local 1", False),
                (18, "delete", session + "delete().", False),
                (18, "x", package + "`app.routes`/untyped().(x)", False),
                (19, "Dep", routes + "Dep.", True),
                (
                    19,
                    "Annotated",
                    "scip-python python stdlib 3.11 typing/Annotated.",
                    False,
                ),
                (19, "Hero", models + "Hero#", False),
                (20, "hero", routes + "typed().(hero)", True),
                (20, "Dep", routes + "Dep.", False),
                (21, "add", session + "add().", False),
                (21, "hero", routes + "typed().(hero)", False),
                (23, "item", "local 2", True),
                (23, "get", session + "get().", False),
                (23, "Item", models + "Item#", False),
                (24, "delete", session + "delete().", False),
                (24, "item", "local 2", False),
                (25, "made", routes + "made().", True),
                (25, "Hero", models + "Hero#", False),
                (28, "hero", "local 3", True),
                (28, "made", routes + "made().", False),
                (29, "refresh", session + "refresh().", False),
                (29, "hero", "local 3", False),
            ],
        }
        # scip-python documents locals with the type pyright infers.
        types = {"local 0": "app.models.Hero", "local 1": "app.models.Item"}
        index = wire.Index()
        index.metadata.tool_info.name = "scip-python"
        index.metadata.tool_info.version = "0.6.8"
        for path, occurrences in documents.items():
            lines = SQLMODEL[path].split("\n")
            document = index.documents.add(relative_path=path)
            if path == "app/routes.py":
                for local, qualified in types.items():
                    document.symbols.add(
                        symbol=local, documentation=[f"```python\n{qualified}\n```"]
                    )
            for line, text, symbol, definition in occurrences:
                column = lines[line].index(text)
                document.occurrences.add(
                    symbol=symbol,
                    range=[line, column, column + len(text)],
                    symbol_roles=wire.Definition if definition else 0,
                )
        path = Path(directory) / ".index.scip"
        path.write_bytes(index.SerializeToString())
        return deepthought.ingest_scip(path, repository_id="r"), "sha256:test"

    def test_names_without_an_index(self):
        edges, metrics = self.analyze(False)
        self.assertEqual(
            edges,
            [
                ("MAPS_TO", "Hero", "heroes", "sqlalchemy-tablename"),
                ("MAPS_TO", "Item", "item", "sqlmodel-default-table"),
                ("MAPS_TO", "Item", "old_items", "sqlalchemy-tablename"),
                ("READS", "heroes", "heroes", "flask-sqlalchemy-model-query"),
            ],
        )
        # select(Item) names two mapped classes; get() and instances passed
        # to a Session need an index.
        self.assertEqual(
            metrics["sqlalchemy_access_resolution"],
            {
                "linked": 1,
                "linked_scip": 0,
                "not_a_mapped_class": 4,
                "scip_not_a_mapped_class": 0,
                "instance_no_scip_index": 7,
                "instance_method_unresolved": 0,
                "instance_not_session": 0,
                "instance_type_unknown": 0,
                "core_table": 0,
                "core_table_scip": 0,
                "core_not_a_table": 0,
                "generic": {
                    "lookups": 0,
                    "lookups_unbound": 0,
                    "classes": 0,
                    "calls": 0,
                    "values": 0,
                    "row_writes": 0,
                },
            },
        )

    def test_names_resolved_through_a_scip_index(self):
        edges, metrics = self.analyze(True)
        self.assertEqual(
            edges,
            [
                ("MAPS_TO", "Hero", "heroes", "sqlalchemy-tablename"),
                ("MAPS_TO", "Item", "item", "sqlmodel-default-table"),
                ("MAPS_TO", "Item", "old_items", "sqlalchemy-tablename"),
                ("READS", "create", "heroes", "sqlalchemy-scip-instance"),
                ("READS", "fetched", "item", "sqlalchemy-scip-get"),
                ("READS", "from_call", "heroes", "sqlalchemy-scip-instance"),
                ("READS", "heroes", "heroes", "sqlalchemy-scip-model-query"),
                ("READS", "list_items", "item", "sqlalchemy-scip-statement"),
                ("READS", "one", "item", "sqlalchemy-scip-get"),
                ("WRITES", "create", "heroes", "sqlalchemy-scip-instance"),
                ("WRITES", "fetched", "item", "sqlalchemy-scip-instance"),
                ("WRITES", "typed", "heroes", "sqlalchemy-scip-instance"),
            ],
        )
        # Missing has no occurrence in the index and no mapped class;
        # cache.add is not a Session's, and untyped's x has no inferred or
        # declared type. typed's hero is declared through an Annotated
        # alias, fetched's item by Session.get and from_call's hero by
        # made()'s return annotation.
        self.assertEqual(
            metrics["sqlalchemy_access_resolution"],
            {
                "linked": 0,
                "linked_scip": 9,
                "not_a_mapped_class": 1,
                "scip_not_a_mapped_class": 0,
                "instance_no_scip_index": 0,
                "instance_method_unresolved": 0,
                "instance_not_session": 1,
                "instance_type_unknown": 1,
                "core_table": 0,
                "core_table_scip": 0,
                "core_not_a_table": 0,
                "generic": {
                    "lookups": 0,
                    "lookups_unbound": 0,
                    "classes": 0,
                    "calls": 0,
                    "values": 0,
                    "row_writes": 0,
                },
            },
        )


SQLALCHEMY_GENERIC = {
    "pyproject.toml": '[project]\nname = "app"\n',
    "app/__init__.py": "",
    "app/models.py": "from sqlalchemy.orm import DeclarativeBase\n"
    "class Base(DeclarativeBase):\n"
    "    pass\n"
    "class User(Base):\n"
    '    __tablename__ = "users"\n'
    "class Note(Base):\n"
    '    __tablename__ = "notes"\n'
    "class Tag(Base):\n"
    '    __tablename__ = "tags"\n'
    "class Label(Base):\n"
    '    __tablename__ = "labels"\n',
    # Repositories that take their model as a value and query it.
    "app/repo.py": "from typing import Generic, Type, TypeVar\n"
    "from sqlalchemy import delete, select\n"
    "from .models import Label, Note, Tag, User\n"
    "class Repo[M]:\n"
    "    def __init__(self, session, model: type[M]):\n"
    "        self.session = session\n"
    "        self.model = model\n"
    "    def all(self):\n"
    "        return self.session.scalars(select(self.model))\n"
    "    def purge(self):\n"
    "        self.session.execute(delete(self.model))\n"
    "class Scoped[M](Repo[M]):\n"
    "    pass\n"
    "class Users(Scoped[User]):\n"
    "    pass\n"
    "def notes(session):\n"
    "    return Repo(session, model=Note)\n"
    "T = TypeVar('T')\n"
    "class Store(Generic[T]):\n"
    "    def __init__(self, session, model: Type[T]):\n"
    "        self.session = session\n"
    "        self.model = model\n"
    "    def first(self):\n"
    "        return self.session.query(self.model).first()\n"
    "class Tags(Store[Tag]):\n"
    "    pass\n"
    # The model held in a class attribute.
    "class Holder[M]:\n"
    "    model: type[M]\n"
    "    def first(self, session):\n"
    "        return session.scalars(select(self.model)).first()\n"
    "class Labels(Holder[Label]):\n"
    "    model = Label\n",
}


@unittest.skipUnless(
    PYTHON
    and indexers.locate(indexers.INDEXERS["scip-python"])
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-python, the python grammar and the scip extra",
)
class SqlAlchemyGenericTests(unittest.TestCase):
    def test_lookups_through_a_model_parameter(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            write(root, SQLALCHEMY_GENERIC)
            report = indexers.index_workspace(
                root, Path(scratch) / "out", languages=("python",)
            )
            ingested = indexers.ingest_indexed(report, "r", root)
            output = asyncio.run(
                DataContractTool(str(root)).analyze(
                    "r", languages=["python"], scip_indexes=ingested
                )
            )
        names = {
            n.properties["qualified_name"]: n.properties.get("name")
            for n in output.nodes
        }
        edges = sorted(
            (
                r.type,
                names.get(r.source_match["qualified_name"]),
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["generic"],
                r.properties["bound_by"],
            )
            for r in output.relationships
            if r.properties["rule_id"] == "data-contracts.sqlalchemy-generic-binding"
        )
        # Scoped passes its parameter on and binds nothing; Repo and Store
        # name no model of their own.
        self.assertEqual(
            edges,
            [
                ("READS", "Labels", "labels", "Holder", "class"),
                ("READS", "Tags", "tags", "Store", "class"),
                ("READS", "Users", "users", "Repo", "class"),
                ("READS", "notes", "notes", "Repo", "call"),
                ("WRITES", "Users", "users", "Repo", "class"),
                ("WRITES", "notes", "notes", "Repo", "call"),
            ],
        )
        self.assertEqual(
            output.metadata.custom_metrics["sqlalchemy_access_resolution"]["generic"],
            {
                "lookups": 4,
                "lookups_unbound": 0,
                "classes": 4,
                "calls": 2,
                "values": 0,
                "row_writes": 0,
            },
        )


SQLALCHEMY_GENERIC_VALUES = {
    "pyproject.toml": '[project]\nname = "app"\n',
    "app/__init__.py": "",
    "app/models.py": "from sqlalchemy.orm import DeclarativeBase\n"
    "class Base(DeclarativeBase):\n"
    "    pass\n"
    "class User(Base):\n"
    '    __tablename__ = "users"\n'
    "class Note(Base):\n"
    '    __tablename__ = "notes"\n',
    "app/repo.py": "from sqlalchemy import delete, select\n"
    "from .models import User\n"
    "class Repo[M]:\n"
    "    def __init__(self, session, model: type[M]):\n"
    "        self.session = session\n"
    "        self.model = model\n"
    "    def all(self):\n"
    "        return self.session.scalars(select(self.model))\n"
    "    def purge(self):\n"
    "        self.session.execute(delete(self.model))\n"
    "    def count(self):\n"
    "        return len(list(self.all()))\n"
    "    def add(self, data):\n"
    "        row = self.model(**data)\n"
    "        self.session.add(row)\n"
    "        return row\n"
    "class Users(Repo[User]):\n"
    "    pass\n",
    # Properties returning bound repositories.
    "app/factory.py": "from .models import Note, User\n"
    "from .repo import Repo, Users\n"
    "class Repos:\n"
    "    def __init__(self, session):\n"
    "        self.session = session\n"
    "    @property\n"
    "    def notes(self):\n"
    "        return Repo(self.session, Note)\n"
    "    @property\n"
    "    def users(self):\n"
    "        return Users(self.session, User)\n",
    # An object handed a repository, calling it through a field.
    "app/crud.py": "class Crud[C]:\n"
    "    def __init__(self, repo, logger):\n"
    "        self.repo = repo\n"
    "        self.logger = logger\n"
    "    def remove(self):\n"
    "        return self.repo.purge()\n"
    "    def create(self, data):\n"
    "        return self.repo.add(data)\n",
    "app/handlers.py": "from .crud import Crud\n"
    "from .factory import Repos\n"
    "class NoteHandler:\n"
    "    def __init__(self, session):\n"
    "        self.repos = Repos(session)\n"
    "    @property\n"
    "    def repo(self):\n"
    "        return self.repos.notes\n"
    "    @property\n"
    "    def mixins(self):\n"
    "        return Crud[int](self.repo, None)\n"
    "    def list_notes(self):\n"
    "        return self.repo.all()\n"
    "    def count_notes(self):\n"
    "        return self.repo.count()\n"
    "    def delete_note(self):\n"
    "        return self.mixins.remove()\n"
    "    def create_note(self, data):\n"
    "        return self.mixins.create(data)\n"
    "def users_listing(session):\n"
    "    return Repos(session).users.all()\n"
    "def unbound(repo):\n"
    "    return repo.all()\n",
}


SQLALCHEMY_GENERIC_ROWS = {
    "pyproject.toml": '[project]\nname = "app"\n',
    "app/__init__.py": "",
    "app/models.py": "from sqlalchemy.orm import DeclarativeBase\n"
    "class Base(DeclarativeBase):\n"
    "    def apply(self, **values):\n"
    "        for key, value in values.items():\n"
    "            setattr(self, key, value)\n"
    "    def describe(self):\n"
    "        return repr(self)\n"
    "class Note(Base):\n"
    '    __tablename__ = "notes"\n',
    # Rows fetched by one method and changed or deleted by another.
    "app/repo.py": "from sqlalchemy import select\n"
    "from .models import Base\n"
    "class Repo[M: Base]:\n"
    "    def __init__(self, session, model: type[M]):\n"
    "        self.session = session\n"
    "        self.model = model\n"
    "    def _query(self):\n"
    "        return select(self.model)\n"
    "    def _one(self, key) -> M:\n"
    "        return self.session.execute(self._query()).scalars().one()\n"
    "    def rename(self, key, name):\n"
    "        row = self._one(key)\n"
    "        row.name = name\n"
    "    def remove(self, key):\n"
    "        row = self._one(key)\n"
    "        self.session.delete(row)\n"
    "    def change(self, key, values):\n"
    "        row = self._one(key)\n"
    "        row.apply(**values)\n"
    "    def describe(self, key):\n"
    "        row = self._one(key)\n"
    "        return row.describe()\n"
    "    def save(self, row: M):\n"
    '        setattr(row, "seen", True)\n'
    "    def touch_all(self):\n"
    "        for row in self.session.scalars(self._query()):\n"
    "            row.seen = True\n",
    "app/handlers.py": "from .models import Note\n"
    "from .repo import Repo\n"
    "def do_rename(session):\n"
    '    Repo(session, Note).rename(1, "a")\n'
    "def do_remove(session):\n"
    "    Repo(session, Note).remove(1)\n"
    "def do_change(session):\n"
    "    Repo(session, Note).change(1, {})\n"
    "def do_describe(session):\n"
    "    Repo(session, Note).describe(1)\n"
    "def do_save(session, row):\n"
    "    Repo(session, Note).save(row)\n"
    "def do_touch(session):\n"
    "    Repo(session, Note).touch_all()\n",
}


@unittest.skipUnless(
    PYTHON
    and indexers.locate(indexers.INDEXERS["scip-python"])
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-python, the python grammar and the scip extra",
)
class SqlAlchemyGenericValueTests(unittest.TestCase):
    def test_bound_repositories_followed_to_the_calls_using_them(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            write(root, SQLALCHEMY_GENERIC_VALUES)
            report = indexers.index_workspace(
                root, Path(scratch) / "out", languages=("python",)
            )
            ingested = indexers.ingest_indexed(report, "r", root)
            output = asyncio.run(
                DataContractTool(str(root)).analyze(
                    "r", languages=["python"], scip_indexes=ingested
                )
            )
        names = {
            n.properties["qualified_name"]: n.properties.get("name")
            for n in output.nodes
        }
        edges = sorted(
            (
                r.type,
                names.get(r.source_match["qualified_name"]),
                r.target_match["qualified_name"].rsplit("::", 1)[1],
            )
            for r in output.relationships
            if r.properties["rule_id"] == "data-contracts.sqlalchemy-generic-binding"
            and r.properties["bound_by"] == "value"
        )
        # unbound() is handed a repository nobody binds here: no link.
        self.assertEqual(
            edges,
            [
                ("READS", "NoteHandler.count_notes", "notes"),
                ("READS", "NoteHandler.list_notes", "notes"),
                ("READS", "users_listing", "users"),
                ("WRITES", "NoteHandler.create_note", "notes"),
                ("WRITES", "NoteHandler.delete_note", "notes"),
            ],
        )


@unittest.skipUnless(
    PYTHON
    and indexers.locate(indexers.INDEXERS["scip-python"])
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-python, the python grammar and the scip extra",
)
class SqlAlchemyGenericRowTests(unittest.TestCase):
    def test_rows_fetched_elsewhere_written_where_changed(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            write(root, SQLALCHEMY_GENERIC_ROWS)
            report = indexers.index_workspace(
                root, Path(scratch) / "out", languages=("python",)
            )
            ingested = indexers.ingest_indexed(report, "r", root)
            output = asyncio.run(
                DataContractTool(str(root)).analyze(
                    "r", languages=["python"], scip_indexes=ingested
                )
            )
        names = {
            n.properties["qualified_name"]: n.properties.get("name")
            for n in output.nodes
        }
        edges = {
            (
                r.type,
                names.get(r.source_match["qualified_name"]),
                r.target_match["qualified_name"].rsplit("::", 1)[1],
            )
            for r in output.relationships
            if r.properties["rule_id"] == "data-contracts.sqlalchemy-generic-binding"
            and r.properties["bound_by"] == "value"
        }
        # describe() only reads the row it fetches: no write.
        self.assertEqual(
            sorted(e for e in edges if e[0] == "WRITES"),
            [
                ("WRITES", "do_change", "notes"),
                ("WRITES", "do_remove", "notes"),
                ("WRITES", "do_rename", "notes"),
                ("WRITES", "do_save", "notes"),
                ("WRITES", "do_touch", "notes"),
            ],
        )
        self.assertIn(("READS", "do_describe", "notes"), edges)


TYPEORM_SCIP = {
    "package.json": '{"name": "app", "dependencies": {"typeorm": "0.3.28"}}',
    # TypeORM's declarations as the TypeScript checker reads them.
    "node_modules/typeorm/package.json": '{"name": "typeorm", "types": "index.d.ts"}',
    "node_modules/typeorm/index.d.ts": "export declare function Entity(name?: string): ClassDecorator;\n"
    "export declare class SelectQueryBuilder<E> { where(w: any): this; getMany(): Promise<E[]>; }\n"
    "export declare class Repository<E> {\n"
    "  find(): Promise<E[]>; findBy(w: any): Promise<E[]>; count(): Promise<number>;\n"
    "  save(e: any): Promise<any>; delete(c: any): Promise<any>; create(e: any): E;\n"
    "  createQueryBuilder(alias?: string): SelectQueryBuilder<E>; query(sql: string): Promise<any>;\n"
    "}\n"
    "export declare class DataSource {\n"
    "  getRepository<E>(target: new () => E): Repository<E>;\n"
    "  createQueryBuilder(): any;\n"
    "}\n"
    "export declare class EntityManager { findOneBy<E>(target: new () => E, w: any): Promise<E>; }\n",
    "src/user.entity.ts": "import { Entity } from 'typeorm';\n"
    "@Entity('users')\n"
    "export class User {}\n",
    "src/user.service.ts": "import { Repository, DataSource, EntityManager } from 'typeorm';\n"
    "import { InjectRepository } from '@nestjs/typeorm';\n"
    "import { User } from './user.entity';\n"
    "export class UserService {\n"
    "  constructor(@InjectRepository(User) private repo: Repository<User>, private ds: DataSource, private em: EntityManager) {}\n"
    "  list() { return this.repo.find(); }\n"
    "  add(u: User) { return this.repo.save(u); }\n"
    "  build() { return this.repo.create({}); }\n"
    "  count() { return this.ds.getRepository(User).count(); }\n"
    "  held() { const r = this.ds.getRepository(User); return r.delete(1); }\n"
    "  managed() { return this.em.findOneBy(User, {}); }\n"
    "  other(c: any) { return c.find(); }\n"
    "}\n"
    "export class UserRepo extends Repository<User> {\n"
    "  mine() { return this.findBy({}); }\n"
    "}\n",
    "src/builder.ts": "import { Repository, DataSource } from 'typeorm';\n"
    "import { User } from './user.entity';\n"
    "export class Builders {\n"
    "  constructor(private repo: Repository<User>, private ds: DataSource) {}\n"
    "  rows() { return this.repo.createQueryBuilder('u').where('1').getMany(); }\n"
    "  purge() { return this.ds.createQueryBuilder().delete().from(User).execute(); }\n"
    "  links() { return this.ds.createQueryBuilder().insert().into('user_links').execute(); }\n"
    "  cte(q: any) { return this.ds.createQueryBuilder().addCommonTableExpression(q, '_u').from('_u', 'x').getRawMany(); }\n"
    "  raw() { return this.repo.query('DELETE FROM sessions'); }\n"
    "  rel(u: User) { return this.repo.createQueryBuilder().relation('tags').of(u).add(1); }\n"
    "}\n",
    # A generic store's lookups are typed by its parameter; the class
    # binding it, through a generic base, names the entity.
    "src/store.ts": "import { Repository } from 'typeorm';\n"
    "import { User } from './user.entity';\n"
    "export class Store<T> {\n"
    "  constructor(protected repo: Repository<T>) {}\n"
    "  all() { return this.repo.find(); }\n"
    "  put(e: T) { return this.repo.save(e); }\n"
    "}\n"
    "export class Scoped<T> extends Store<T> {}\n"
    "export class UserStore extends Scoped<User> {}\n",
}


TYPEORM_COLUMNS = {
    "package.json": '{"name": "app", "dependencies": {"typeorm": "0.3.28"}}',
    # TypeORM's declarations as the TypeScript checker reads them.
    "node_modules/typeorm/package.json": '{"name": "typeorm", "types": "index.d.ts"}',
    "node_modules/typeorm/index.d.ts": "export declare function Entity(name?: string): ClassDecorator;\n"
    "export declare function Column(o?: any): PropertyDecorator;\n"
    "export declare function PrimaryGeneratedColumn(): PropertyDecorator;\n"
    "export declare function CreateDateColumn(): PropertyDecorator;\n"
    "export declare function ManyToOne(t: () => any, o?: any): PropertyDecorator;\n"
    "export type FindOptionsWhere<E> = { [P in keyof E]?: any };\n"
    "export declare class UpdateQueryBuilder<E> {\n"
    "  set(v: any): this; where(w: any): this; execute(): Promise<any>;\n"
    "}\n"
    "export declare class SelectQueryBuilder<E> { update(): UpdateQueryBuilder<E>; }\n"
    "export declare class Repository<E> {\n"
    "  findOne(o: any): Promise<E | null>; find(o?: any): Promise<E[]>;\n"
    "  findBy(w: any): Promise<E[]>; save(e: any): Promise<any>;\n"
    "  update(c: any, v: any): Promise<any>;\n"
    "  createQueryBuilder(alias?: string): SelectQueryBuilder<E>;\n"
    "}\n"
    "export declare class EntityManager { delete<E>(t: new () => E, c: any): Promise<any>; }\n",
    "src/base.entity.ts": "import { CreateDateColumn } from 'typeorm';\n"
    "export abstract class Base {\n"
    "  @CreateDateColumn() createdAt: Date;\n"
    "}\n",
    "src/role.entity.ts": "import { Entity, PrimaryGeneratedColumn, Column } from 'typeorm';\n"
    "@Entity('roles')\n"
    "export class Role {\n"
    "  @PrimaryGeneratedColumn() id: number;\n"
    "  @Column() name: string;\n"
    "}\n",
    "src/user.entity.ts": "import { Entity, PrimaryGeneratedColumn, Column, ManyToOne } from 'typeorm';\n"
    "import { Base } from './base.entity';\n"
    "import { Role } from './role.entity';\n"
    "@Entity('users')\n"
    "export class User extends Base {\n"
    "  @PrimaryGeneratedColumn() id: number;\n"
    "  @Column({ name: 'email_address' }) email: string;\n"
    "  @Column() firstName: string;\n"
    "  @ManyToOne(() => Role, { eager: true }) role: Role;\n"
    "}\n",
    "src/user.service.ts": "import { Repository } from 'typeorm';\n"
    "import { User } from './user.entity';\n"
    "export class UserService {\n"
    "  constructor(private repo: Repository<User>) {}\n"
    "  byEmail(email: string) { return this.repo.findOne({ where: { email, role: { name: 'a' } }, select: { id: true, firstName: true } }); }\n"
    "  rename(u: User) { u.firstName = 'x'; return u.email; }\n"
    "  add() { return this.repo.save({ email: 'a', role: { id: 1 } }); }\n"
    "  change(id: number) { return this.repo.update({ id }, { firstName: 'b' }); }\n"
    "  dynamic(where: any) { return this.repo.find({ where, relations: ['role'], loadEagerRelations: false }); }\n"
    "  keep(u: User) { return this.repo.save(u); }\n"
    "}\n",
    "src/more.ts": "import { Repository, EntityManager, FindOptionsWhere } from 'typeorm';\n"
    "import { User } from './user.entity';\n"
    "export class UserRepository extends Repository<User> {}\n"
    "export class More {\n"
    "  constructor(private users: UserRepository, private repo: Repository<User>) {}\n"
    "  named() { return this.users.findBy({ firstName: 'c' }); }\n"
    "  managed(m: EntityManager) { return m.delete(User, { firstName: 'c', ...(1 && { id: 2 }) }); }\n"
    "  built() { return this.repo.createQueryBuilder().update().set({ firstName: 'd' }).where({ id: 1 }).execute(); }\n"
    "  typed(u: User): typeof u.email { return ''; }\n"
    "  own(r: Own) { return r.update({ firstName: 'e' }); }\n"
    "  rel() { const r: FindOptionsWhere<User> = { firstName: 'f' }; return r; }\n"
    "  byIds(o: FindOptionsWhere<User>) { return o; }\n"
    "  call() { return this.byIds({ firstName: 'g' }); }\n"
    "}\n"
    "export interface Own { update(u: Partial<User>): void; }\n"
    "export class Scoped<T extends object> extends Repository<T> {}\n"
    "export function scoped(s: Scoped<User>) { return s.findBy({ firstName: 'h' }); }\n",
    "db/migrations/0001_init.sql": "CREATE TABLE users (id int, email_address text, "
    '"firstName" text, "createdAt" timestamp, "roleId" int);\n',
}


DRIZZLE_SCIP = {
    "src/schema.ts": """import { pgTable, text } from "drizzle-orm/pg-core";
export const users = pgTable("users", { id: text("id") });
export const orders = pgTable("orders", { id: text("id") });
""",
    "src/repo.ts": """import { db } from "./db";
import { users, orders as o } from "@app/schema";
import * as schema from "./schema";
import { cache } from "./cache";
export async function list() {
  return db.select().from(users);
}
export async function add() {
  await db.insert(o).values({});
}
export async function joined() {
  return db.query.users.findMany();
}
export async function other() {
  return cache.from(users);
}
export async function member() {
  return db.delete(schema.orders);
}
""",
}


DRIZZLE_COLUMNS = {
    "src/helpers.ts": """import { timestamp } from "drizzle-orm/pg-core";
export const createdAt = () => timestamp("created_at").notNull();
export const timestamps = { updatedAt: timestamp("updated_at") };
""",
    "src/schema.ts": """import { pgTable, text } from "drizzle-orm/pg-core";
import { createdAt, timestamps } from "./helpers";
export const users = pgTable("users", { id: text("id"), email: text("email_address"), createdAt: createdAt(), ...timestamps });
export const posts = pgTable("posts", { id: text("id"), ...timestamps });
""",
    "src/repo.ts": """import { users, posts } from "./schema";
export async function find() {
  return db.select({ e: users.email }).from(users);
}
export async function add() {
  await db.insert(users).values({ id: "1", email: "a", nope: 1 });
}
export async function touch(row: any) {
  return [posts.updatedAt, row.updatedAt];
}
export function owned(key: string) {
  const conditions = [eq(users.email, key), eq(users.$inferSelect, key)];
  return conditions;
}
""",
    "db/migrations/0001_init.sql": "CREATE TABLE users (id text, "
    "email_address text, created_at timestamp, updated_at timestamp);\n"
    "CREATE TABLE posts (id text, updated_at timestamp);\n",
}


@unittest.skipUnless(
    importlib.util.find_spec("tree_sitter")
    and importlib.util.find_spec("tree_sitter_typescript"),
    "Provision the typescript grammar",
)
class DrizzleColumnTests(unittest.TestCase):
    """Drizzle column properties: read through the index, written by key."""

    def index(self, directory):
        import re

        import deepthought
        from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

        drizzle = "scip-typescript npm drizzle-orm 0.45.3 pg-core/"
        database = drizzle + "`db.d.ts`/PgDatabase#"
        select = drizzle + "query-builders/`select.d.ts`/PgSelectBuilder#from()."
        helpers = "scip-typescript npm app 1 src/`helpers.ts`/"
        schema = "scip-typescript npm app 1 src/`schema.ts`/"
        documents = {
            "src/helpers.ts": [
                (1, "createdAt", helpers + "createdAt.", True, 0),
                (2, "timestamps", helpers + "timestamps.", True, 0),
                (2, "updatedAt", helpers + "updatedAt0:", True, 0),
            ],
            "src/schema.ts": [
                (2, "users", schema + "users.", True, 0),
                (2, "id", schema + "id0:", True, 0),
                (2, "email", schema + "email0:", True, 0),
                (2, "createdAt", schema + "createdAt0:", True, 0),
                (2, "createdAt", helpers + "createdAt.", False, 1),
                (2, "timestamps", helpers + "timestamps.", False, 0),
                (3, "posts", schema + "posts.", True, 0),
                (3, "id", schema + "id1:", True, 0),
                (3, "timestamps", helpers + "timestamps.", False, 0),
            ],
            "src/repo.ts": [
                (2, "select", database + "select().", False, 0),
                (2, "users", schema + "users.", False, 0),
                (2, "email", schema + "email0:", False, 0),
                (2, "from", select, False, 0),
                (2, "users", schema + "users.", False, 1),
                (5, "insert", database + "insert().", False, 0),
                (5, "users", schema + "users.", False, 0),
                (8, "posts", schema + "posts.", False, 0),
                (8, "updatedAt", helpers + "updatedAt0:", False, 0),
                (8, "updatedAt", helpers + "updatedAt0:", False, 1),
                # A table typed any: its variable resolves, its properties
                # do not.
                (11, "users", schema + "users.", False, 0),
                (11, "users", schema + "users.", False, 1),
            ],
        }
        index = wire.Index()
        index.metadata.tool_info.name = "scip-typescript"
        index.metadata.tool_info.version = "0.6.2"
        for path, occurrences in documents.items():
            lines = DRIZZLE_COLUMNS[path].split("\n")
            document = index.documents.add(relative_path=path)
            for line, text, symbol, definition, nth in occurrences:
                match = list(re.finditer(rf"\b{text}\b", lines[line]))[nth]
                document.occurrences.add(
                    symbol=symbol,
                    range=[line, match.start(), match.end()],
                    symbol_roles=wire.Definition if definition else 0,
                )
        path = Path(directory) / ".index.scip"
        path.write_bytes(index.SerializeToString())
        return deepthought.ingest_scip(path, repository_id="r"), "sha256:test"

    def test_columns_read_and_written(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, DRIZZLE_COLUMNS)
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r",
                    languages=["typescript"],
                    scip_indexes=(self.index(directory),),
                )
            )
        edges = sorted(
            (
                r.source_match["qualified_name"].split("::")[-2],
                r.type,
                r.target_match["qualified_name"].split("::db-table::")[1],
                r.properties["line"],
                r.properties.get("columns_resolved", False),
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES", "READS_COLUMN", "WRITES_COLUMN")
        )
        self.assertEqual(
            edges,
            [
                # nope is no column of users: the insert's columns are not
                # all known.
                ("add", "WRITES", "users", 6, False),
                ("add", "WRITES_COLUMN", "users::column::email_address", 6, False),
                ("add", "WRITES_COLUMN", "users::column::id", 6, False),
                ("find", "READS", "users", 3, True),
                ("find", "READS_COLUMN", "users::column::email_address", 3, False),
                # An untyped table's property is the column of its key.
                ("owned", "READS_COLUMN", "users::column::email_address", 12, False),
                # The shared property's table is the receiver's.
                ("touch", "READS_COLUMN", "posts::column::updated_at", 9, False),
            ],
        )
        # A row's shared property names no one table: whose reads they are
        # is not known.
        unattributed = sorted(
            n.properties["name"]
            for n in output.nodes
            if n.properties.get("reads_unattributed")
        )
        self.assertEqual(unattributed, ["posts.updated_at", "users.updated_at"])
        self.assertEqual(
            output.metadata.custom_metrics["drizzle_columns"],
            {
                "columns": 6,
                "helper_names": 1,
                "spread_columns": 2,
                "keys": 2,
                "key_not_a_column": 1,
                "reads": 2,
                "reads_unattributed": 1,
                "untyped_table_reads": 1,
            },
        )


@unittest.skipUnless(
    importlib.util.find_spec("tree_sitter")
    and importlib.util.find_spec("tree_sitter_typescript"),
    "Provision the typescript grammar",
)
class DrizzleScipTests(unittest.TestCase):
    def analyze(self, with_index, unresolved=()):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, DRIZZLE_SCIP)
            indexes = (self.index(directory, unresolved),) if with_index else ()
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["typescript"], scip_indexes=indexes
                )
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES")
        )
        metrics = output.metadata.custom_metrics
        return edges, metrics["drizzle_scip"], metrics["drizzle_access_resolution"]

    def index(self, directory, unresolved=()):
        """A scip-typescript index of DRIZZLE_SCIP's names: drizzle-orm's
        query builder methods, except other()'s from, and the table
        variables through the package import and the namespace. The names
        in ``unresolved`` get no symbol."""
        import re

        import deepthought
        from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

        drizzle = "scip-typescript npm drizzle-orm 0.45.3 pg-core/"
        database = drizzle + "`db.d.ts`/PgDatabase#"
        select = drizzle + "query-builders/`select.d.ts`/PgSelectBuilder#from()."
        query = drizzle + "query-builders/`query.d.ts`/RelationalQueryBuilder#"
        schema = "scip-typescript npm app 1 src/`schema.ts`/"
        documents = {
            "src/schema.ts": [
                (1, "users", schema + "users.", True, 0),
                (2, "orders", schema + "orders.", True, 0),
            ],
            "src/repo.ts": [
                (5, "select", database + "select().", False, 0),
                (5, "from", select, False, 0),
                (5, "users", schema + "users.", False, 0),
                (8, "insert", database + "insert().", False, 0),
                (8, "o", schema + "orders.", False, 0),
                (11, "query", database + "query.", False, 0),
                (11, "users", schema + "users.", False, 0),
                (11, "findMany", query + "findMany().", False, 0),
                (
                    14,
                    "from",
                    "scip-typescript npm other 1 `c.d.ts`/C#from().",
                    False,
                    0,
                ),
                (14, "users", schema + "users.", False, 0),
                (17, "delete", database + "delete().", False, 0),
                (17, "orders", schema + "orders.", False, 0),
            ],
        }
        index = wire.Index()
        index.metadata.tool_info.name = "scip-typescript"
        index.metadata.tool_info.version = "0.6.2"
        for path, occurrences in documents.items():
            lines = DRIZZLE_SCIP[path].split("\n")
            document = index.documents.add(relative_path=path)
            for line, text, symbol, definition, nth in occurrences:
                if text in unresolved:
                    continue
                match = list(re.finditer(rf"\b{text}\b", lines[line]))[nth]
                document.occurrences.add(
                    symbol=symbol,
                    range=[line, match.start(), match.end()],
                    symbol_roles=wire.Definition if definition else 0,
                )
        path = Path(directory) / ".index.scip"
        path.write_bytes(index.SerializeToString())
        return deepthought.ingest_scip(path, repository_id="r"), "sha256:test"

    def test_uses_resolved_through_a_scip_index(self):
        edges, counts, by_name = self.analyze(True)
        # other()'s from is not drizzle-orm's: the index drops it.
        self.assertEqual(
            edges,
            [
                ("READS", "joined", "users", "drizzle-scip"),
                ("READS", "list", "users", "drizzle-scip"),
                ("WRITES", "add", "orders", "drizzle-scip"),
                ("WRITES", "member", "orders", "drizzle-scip"),
            ],
        )
        self.assertEqual(
            counts,
            {
                "linked": 4,
                "no_scip_index": 0,
                "index_unresolved": 0,
                "not_drizzle": 1,
                "not_a_table": 0,
            },
        )
        self.assertEqual(by_name, {"linked": 0, "not_a_table": 0})

    def test_uses_the_index_could_not_type_are_counted(self):
        # No symbol at findMany: the index read nothing there, and the name
        # rule reads that use.
        edges, counts, by_name = self.analyze(True, unresolved=("findMany",))
        self.assertEqual(counts["index_unresolved"], 1)
        self.assertIn(("READS", "joined", "users", "drizzle-query"), edges)
        self.assertEqual(by_name["linked"], 1)

    def test_without_an_index_the_name_rule_reads_uses(self):
        edges, counts, by_name = self.analyze(False)
        # The name rule does not check the receiver: other() reads users.
        self.assertIn(("READS", "other", "users", "drizzle-query"), edges)
        self.assertEqual(counts["no_scip_index"], 5)
        self.assertEqual(by_name, {"linked": 5, "not_a_table": 0})


@unittest.skipUnless(
    importlib.util.find_spec("tree_sitter")
    and importlib.util.find_spec("tree_sitter_typescript")
    and os.environ.get("DEEPTHOUGHT_SCIP_TYPESCRIPT"),
    "Provision the typescript grammar and the pinned scip-typescript",
)
class TypeormScipTests(unittest.TestCase):
    def analyze(self, with_index, unresolved=()):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, TYPEORM_SCIP)
            indexes = (self.index(directory, unresolved),) if with_index else ()
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["typescript"], scip_indexes=indexes
                )
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES")
        )
        metrics = output.metadata.custom_metrics
        return edges, metrics["typeorm_scip"], metrics["orm_access_resolution"]

    def index(self, directory, unresolved=()):
        """A scip-typescript index of TYPEORM_SCIP's names: TypeORM's
        repository, data source and entity manager methods, except
        other()'s find. The names in ``unresolved`` get no symbol, as in a
        file whose imports the indexer could not follow."""
        import re

        import deepthought
        from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

        typeorm = "scip-typescript npm typeorm 0.3.28 "
        repository = typeorm + "repository/`Repository.d.ts`/Repository#"
        source = typeorm + "data-source/`DataSource.d.ts`/DataSource#getRepository()."
        manager = typeorm + "entity-manager/`EntityManager.d.ts`/EntityManager#"
        nest = (
            "scip-typescript npm @nestjs/typeorm 11.0.1 "
            "dist/common/`typeorm.decorators.d.ts`/InjectRepository."
        )
        app = "scip-typescript npm app 1 src/"
        user = app + "`user.entity.ts`/User#"
        service = app + "`user.service.ts`/UserService#"
        builders = app + "`builder.ts`/Builders#"
        source_builder = (
            typeorm + "data-source/`DataSource.d.ts`/DataSource#createQueryBuilder()."
        )

        def qb(method):
            return (
                typeorm
                + "query-builder/`SelectQueryBuilder.d.ts`/SelectQueryBuilder#"
                + method
                + "()."
            )

        documents = {
            "src/builder.ts": [
                (1, "User", user, False, 0),
                (3, "repo", builders + "repo.", True, 0),
                (3, "Repository", repository, False, 0),
                (3, "User", user, False, 0),
                (3, "ds", builders + "ds.", True, 0),
                (4, "repo", builders + "repo.", False, 0),
                (
                    4,
                    "createQueryBuilder",
                    repository + "createQueryBuilder().",
                    False,
                    0,
                ),
                (4, "where", qb("where"), False, 0),
                (4, "getMany", qb("getMany"), False, 0),
                (5, "ds", builders + "ds.", False, 0),
                (5, "createQueryBuilder", source_builder, False, 0),
                (5, "delete", qb("delete"), False, 0),
                (5, "from", qb("from"), False, 0),
                (5, "User", user, False, 0),
                (6, "ds", builders + "ds.", False, 0),
                (6, "createQueryBuilder", source_builder, False, 0),
                (6, "insert", qb("insert"), False, 0),
                (6, "into", qb("into"), False, 0),
                (7, "ds", builders + "ds.", False, 0),
                (7, "createQueryBuilder", source_builder, False, 0),
                (
                    7,
                    "addCommonTableExpression",
                    qb("addCommonTableExpression"),
                    False,
                    0,
                ),
                (7, "from", qb("from"), False, 0),
                (8, "repo", builders + "repo.", False, 0),
                (8, "query", repository + "query().", False, 0),
                (9, "repo", builders + "repo.", False, 0),
                (
                    9,
                    "createQueryBuilder",
                    repository + "createQueryBuilder().",
                    False,
                    0,
                ),
                (9, "relation", qb("relation"), False, 0),
            ],
            "src/user.entity.ts": [(2, "User", user, True, 0)],
            "src/store.ts": [
                (4, "find", repository + "find().", False, 0),
                (5, "save", repository + "save().", False, 0),
            ],
            "src/user.service.ts": [
                (2, "User", user, False, 0),
                (4, "InjectRepository", nest, False, 0),
                (4, "User", user, False, 0),
                (4, "repo", service + "repo.", True, 0),
                (4, "Repository", repository, False, 0),
                (4, "User", user, False, 1),
                (4, "ds", service + "ds.", True, 0),
                (4, "em", service + "em.", True, 0),
                (5, "repo", service + "repo.", False, 0),
                (5, "find", repository + "find().", False, 0),
                (6, "repo", service + "repo.", False, 0),
                (6, "save", repository + "save().", False, 0),
                (8, "ds", service + "ds.", False, 0),
                (8, "getRepository", source, False, 0),
                (8, "User", user, False, 0),
                (8, "count", repository + "count().", False, 1),
                (9, "r", "local 1", True, 0),
                (9, "ds", service + "ds.", False, 0),
                (9, "getRepository", source, False, 0),
                (9, "User", user, False, 0),
                (9, "r", "local 1", False, 1),
                (9, "delete", repository + "delete().", False, 0),
                (10, "em", service + "em.", False, 0),
                (10, "findOneBy", manager + "findOneBy().", False, 0),
                (10, "User", user, False, 0),
                (
                    11,
                    "find",
                    "scip-typescript npm other 1 `c.d.ts`/C#find().",
                    False,
                    0,
                ),
                (13, "Repository", repository, False, 0),
                (13, "User", user, False, 0),
                (14, "findBy", repository + "findBy().", False, 0),
            ],
        }
        index = wire.Index()
        index.metadata.tool_info.name = "scip-typescript"
        index.metadata.tool_info.version = "0.6.2"
        for path, occurrences in documents.items():
            lines = TYPEORM_SCIP[path].split("\n")
            document = index.documents.add(relative_path=path)
            for line, text, symbol, definition, nth in occurrences:
                if text in unresolved:
                    continue
                match = list(re.finditer(rf"\b{text}\b", lines[line]))[nth]
                document.occurrences.add(
                    symbol=symbol,
                    range=[line, match.start(), match.end()],
                    symbol_roles=wire.Definition if definition else 0,
                )
        path = Path(directory) / ".index.scip"
        path.write_bytes(index.SerializeToString())
        return deepthought.ingest_scip(path, repository_id="r"), "sha256:test"

    def test_calls_resolved_through_a_scip_index(self):
        edges, counts, orm = self.analyze(True)
        # Each call is read where its method is written; create() touches
        # no table and other()'s find is not TypeORM's. A query builder
        # reads or writes its root table: the repository's entity, or what
        # its from/into names (a literal too), never a CTE's name; the
        # builders' own delete and insert are not repository calls.
        # A relation builder writes the related side, not its root: no edge.
        # Raw SQL given to TypeORM's query is read as SQL.
        self.assertEqual(
            edges,
            [
                ("READS", "Builders.rows", "users", "typeorm-scip"),
                ("READS", "UserRepo.mine", "users", "typeorm-scip"),
                ("READS", "UserService.count", "users", "typeorm-scip"),
                ("READS", "UserService.list", "users", "typeorm-scip"),
                ("READS", "UserService.managed", "users", "typeorm-scip"),
                ("READS", "UserStore", "users", "typeorm-generic-binding"),
                ("WRITES", "Builders.links", "user_links", "typeorm-scip"),
                ("WRITES", "Builders.purge", "users", "typeorm-scip"),
                ("WRITES", "Builders.raw", "sessions", "typeorm-sql"),
                ("WRITES", "UserService.add", "users", "typeorm-scip"),
                ("WRITES", "UserService.held", "users", "typeorm-scip"),
                ("WRITES", "UserStore", "users", "typeorm-generic-binding"),
            ],
        )
        self.assertEqual(
            counts,
            {
                "linked": 9,
                "no_scip_index": 0,
                "not_typeorm": 3,
                # Store's two lookups: its parameter types them.
                "entity_unknown": 3,
                "not_an_entity": 0,
                "builders": 3,
                "relation_builders": 1,
                "generic_bindings": 1,
                "receiver_packages": "present",
            },
        )
        # The decorator and getRepository name rule gives way in the file.
        self.assertEqual(orm["typeorm_name_rule_replaced"], 3)
        self.assertEqual(orm["typeorm_linked"], 0)

    def test_the_name_rule_stays_where_the_checker_typed_no_receiver(self):
        # The index names TypeORM's methods but the checker types no
        # Repository<E> receiver (no TypeORM declarations to type it with):
        # nothing is linked through the index from the repositories, so the
        # name rule's links stay; the query builders still link.
        with mock.patch(
            "deepthought.analysis.tools.data_contracts.tool._receiver_facts",
            return_value=([], "failed"),
        ):
            edges, counts, orm = self.analyze(True)
        self.assertEqual(counts["receiver_packages"], "failed")
        self.assertEqual(orm["typeorm_name_rule_kept"], 3)
        self.assertEqual(orm["typeorm_name_rule_replaced"], 0)
        self.assertIn(
            ("READS", "UserService.constructor", "users", "typeorm-repository"),
            edges,
        )

    def test_calls_the_index_could_not_type_are_counted(self):
        # Without symbols at the repository's names, the index read nothing
        # there: those uses are counted, and the name rule reads them.
        edges, counts, orm = self.analyze(
            True, unresolved=("InjectRepository", "getRepository")
        )
        self.assertEqual(orm["typeorm_index_unresolved"], 3)
        self.assertEqual(orm["typeorm_name_rule_replaced"], 0)
        self.assertIn(
            ("READS", "UserService.constructor", "users", "typeorm-repository"),
            edges,
        )

    def test_without_an_index_the_name_rule_reads_repositories(self):
        edges, counts, orm = self.analyze(False)
        self.assertEqual(
            edges,
            [
                ("READS", "UserService.constructor", "users", "typeorm-repository"),
                ("READS", "UserService.count", "users", "typeorm-repository"),
                ("READS", "UserService.held", "users", "typeorm-repository"),
                ("WRITES", "UserService.constructor", "users", "typeorm-repository"),
                ("WRITES", "UserService.held", "users", "typeorm-repository"),
            ],
        )
        self.assertEqual(counts["no_scip_index"], 16)
        self.assertEqual(orm["typeorm_linked"], 3)
        self.assertEqual(orm["typeorm_name_rule_replaced"], 0)


KYSELY = {
    "package.json": '{"name": "app", "dependencies": {"kysely": "0.29.8"}}',
    "src/repo.ts": "import { Kysely } from 'kysely';\n"
    "export class Repo {\n"
    "  constructor(private db: Kysely<any>) {}\n"
    "  list() { return this.db.selectFrom('asset as a').innerJoin('user', 'user.id', 'a.ownerId').execute(); }\n"
    "  add(v: any) { return this.db.insertInto('album').values(v).execute(); }\n"
    "  cte() { return this.db.with('asset', (qb) => qb.selectFrom('asset')).selectFrom('asset').execute(); }\n"
    "  rec() { return this.db.withRecursive('tree', (qb) => qb.selectFrom('tag').union(qb.selectFrom('tree'))).selectFrom('tree').execute(); }\n"
    "  shadow() { return this.db.with('album', (d) => d.insertInto('album').values({})).selectFrom('album').execute(); }\n"
    "  many() { return this.db.selectFrom(['person', 'pet']).execute(); }\n"
    "}\n",
    # Not kysely: no import, and in the index another library's method.
    "src/other.ts": "export const other = (client: any) => client.selectFrom('nope');\n",
    # tree-sitter cannot parse the tagged template's object type argument.
    "src/partial.ts": "import { sql } from 'kysely';\n"
    "export function f(db: any) {\n"
    "  return db.selectFrom('face').select(sql<{ a: string }>`x`.as('a'));\n"
    "}\n",
}


@unittest.skipUnless(
    importlib.util.find_spec("tree_sitter")
    and importlib.util.find_spec("tree_sitter_typescript"),
    "Provision the typescript grammar",
)
class KyselyTests(unittest.TestCase):
    def analyze(self, with_index, metrics=False):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, KYSELY)
            indexes = (self.index(directory),) if with_index else ()
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["typescript"], scip_indexes=indexes
                )
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES")
        )
        found = output.metadata.custom_metrics
        if metrics:
            return edges, found["kysely"], found
        return edges, found["kysely"]

    def index(self, directory):
        """A scip-typescript index whose method references are Kysely's,
        except add()'s insertInto and other.ts's selectFrom."""
        import deepthought
        from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

        kysely = "scip-typescript npm kysely 0.29.8 dist/`query-creator.d.ts`/"
        builder = (
            "scip-typescript npm kysely 0.29.8 "
            "dist/query-builder/`select-query-builder.d.ts`/SelectQueryBuilder#"
        )
        documents = {
            "src/repo.ts": [
                (3, "selectFrom", kysely + "QueryCreator#selectFrom().", 0),
                (3, "innerJoin", builder + "innerJoin().", 0),
                (
                    4,
                    "insertInto",
                    "scip-typescript npm app 1 src/`fake.ts`/Fake#insertInto().",
                    0,
                ),
                (5, "with", kysely + "QueryCreator#with().", 0),
                (5, "selectFrom", kysely + "QueryCreator#selectFrom().", 0),
                (5, "selectFrom", kysely + "QueryCreator#selectFrom().", 1),
                (6, "withRecursive", kysely + "QueryCreator#withRecursive().", 0),
                (6, "selectFrom", kysely + "QueryCreator#selectFrom().", 0),
                (6, "selectFrom", kysely + "QueryCreator#selectFrom().", 1),
                (6, "selectFrom", kysely + "QueryCreator#selectFrom().", 2),
                (7, "with", kysely + "QueryCreator#with().", 0),
                (7, "insertInto", kysely + "QueryCreator#insertInto().", 0),
                (7, "selectFrom", kysely + "QueryCreator#selectFrom().", 0),
                (8, "selectFrom", kysely + "QueryCreator#selectFrom().", 0),
            ],
            "src/other.ts": [
                (
                    0,
                    "selectFrom",
                    "scip-typescript npm other 2 Client#selectFrom().",
                    0,
                ),
            ],
            "src/partial.ts": [
                (2, "selectFrom", kysely + "QueryCreator#selectFrom().", 0),
            ],
        }
        index = wire.Index()
        index.metadata.tool_info.name = "scip-typescript"
        index.metadata.tool_info.version = "0.6.2"
        for path, occurrences in documents.items():
            lines = KYSELY[path].split("\n")
            document = index.documents.add(relative_path=path)
            for line, text, symbol, nth in occurrences:
                column = -1
                for _ in range(nth + 1):
                    column = lines[line].index("." + text + "(", column + 1)
                document.occurrences.add(
                    symbol=symbol, range=[line, column + 1, column + 1 + len(text)]
                )
        path = Path(directory) / ".index.scip"
        path.write_bytes(index.SerializeToString())
        return deepthought.ingest_scip(path, repository_id="r"), "sha256:test"

    def test_without_an_index_kysely_is_not_read_and_the_run_says_so(self):
        edges, counts, metrics = self.analyze(False, metrics=True)
        self.assertEqual(edges, [])
        # repo.ts and partial.ts (repaired); other.ts does not import kysely.
        self.assertEqual(counts, {"calls_scip": 0, "not_kysely": 0, "no_scip_index": 8, "columns_read": 0})
        self.assertEqual(metrics["analysis_status"], "partial")

    def test_methods_resolved_through_a_scip_index(self):
        edges, counts = self.analyze(True)
        self.assertEqual(
            edges,
            [
                # A common table expression's function is the function
                # literal its name names (syntax.function_literal); the
                # method holds it as a value.
                ("READS", 'Repo.cte.db.with("asset")', "asset", "kysely-scip"),
                ("READS", "Repo.list", "asset", "kysely-scip"),
                ("READS", "Repo.list", "user", "kysely-scip"),
                ("READS", "Repo.many", "person", "kysely-scip"),
                ("READS", "Repo.many", "pet", "kysely-scip"),
                ("READS", 'Repo.rec.db.withRecursive("tree")', "tag", "kysely-scip"),
                ("READS", "f", "face", "kysely-scip"),
                ("WRITES", 'Repo.shadow.db.with("album")', "album", "kysely-scip"),
            ],
        )
        self.assertEqual(counts, {"calls_scip": 7, "not_kysely": 2, "no_scip_index": 0, "columns_read": 0})


class StatementTests(unittest.TestCase):
    def test_readers(self):
        # sqlglot reads SQL; the token reader only what no parser accepts.
        read = statement_tables("SELECT * FROM pets p JOIN visits v ON p.id = v.pet")
        self.assertEqual(
            (read.reads, read.writes, read.reader), (("pets", "visits"), (), "sqlglot")
        )
        held = statement_tables("SELECT * FROM \x00 JOIN visits v ON true")
        self.assertEqual((held.reads, held.reader), (("visits",), "tokens"))
        jpql = statement_tables("SELECT o FROM Owner o", jpql=True)
        self.assertEqual((jpql.reads, jpql.reader), (("Owner",), "tokens"))
        # SQL no dialect accepts is read by tokens, and says so.
        bad = statement_tables("UPDATE owners SET city = 1 WHERE id = ? FOR UPDATE")
        self.assertEqual(
            (bad.reads, bad.writes, bad.reader), ((), ("owners",), "tokens_not_parsed")
        )
        locked = statement_tables(
            "SELECT e.* FROM events e JOIN handled he ON true FOR UPDATE OF he"
        )
        self.assertEqual(locked.reads, ("events", "handled"))
        # Positional parameters, and a multi-table DELETE's aliases.
        positional = statement_tables("DELETE FROM visits WHERE pet_id = ?1")
        self.assertEqual(positional.writes, ("visits",))
        aliased = statement_tables(
            "DELETE i, c FROM items i JOIN cache c ON c.id = i.id WHERE c.t < 1"
        )
        self.assertEqual(sorted(aliased.writes), ["cache", "items"])

    def test_tables_read_and_written(self):
        cases = {
            "SELECT p.id FROM pets p LEFT OUTER JOIN visits v ON p.id = v.pet": (
                ("pets", "visits"),
                (),
            ),
            "INSERT INTO visits (a, b) SELECT a, b FROM staged.Visits": (
                ("visits",),
                ("visits",),
            ),
            "UPDATE owners SET city = 'FROM x' WHERE id = ?": (
                (),
                ("owners",),
            ),
            "DELETE FROM pets WHERE id IN (SELECT pet FROM visits)": (
                ("visits",),
                ("pets",),
            ),
            # System catalogs are not the application's tables.
            "SELECT table_name FROM INFORMATION_SCHEMA.TABLES t "
            "JOIN pg_catalog.pg_class c ON true JOIN pg_attribute a ON true "
            "JOIN users u ON true": (("users",), ()),
            "SELECT name FROM sqlite_master UNION SELECT name FROM sys.databases "
            "UNION SELECT table_name FROM all_tables UNION SELECT mview_name FROM user_mviews "
            "UNION SELECT name FROM user_settings": (("user_settings",), ()),
            "WITH recent (id) AS (SELECT id FROM visits) SELECT * FROM recent": (
                ("visits",),
                (),
            ),
            "SELECT EXTRACT(YEAR FROM born) FROM pets, owners o -- FROM vets": (
                ("pets", "owners"),
                (),
            ),
            "MERGE INTO stock s USING deliveries d ON s.id = d.id "
            "WHEN MATCHED THEN UPDATE SET qty = d.qty": (
                ("deliveries",),
                ("stock",),
            ),
            "SELECT * FROM generate_series(1, 3), dual": ((), ()),
            "SELECT * FROM audit_\x00": ((), ()),
            "TRUNCATE TABLE audit_log": ((), ("audit_log",)),
        }
        for text, (reads, writes) in cases.items():
            with self.subTest(text=text):
                statement = statement_tables(text)
                self.assertEqual((statement.reads, statement.writes), (reads, writes))

    def test_system_catalogs_are_listed_apart(self):
        # Read by sqlglot, and by the token reader (text the code does not fix).
        for text, catalogs in {
            "SELECT table_name FROM INFORMATION_SCHEMA.TABLES t "
            "JOIN pg_catalog.pg_class c ON true JOIN pg_attribute a ON true "
            "JOIN users u ON true": (
                "information_schema.tables",
                "pg_catalog.pg_class",
                "pg_catalog.pg_attribute",
            ),
            "SELECT name FROM sqlite_master UNION SELECT name FROM sys.databases": (
                "sqlite_master",
                "sys.databases",
            ),
            "SELECT reltuples FROM pg_class WHERE relname = '\x00'": (
                "pg_catalog.pg_class",
            ),
            "SELECT * FROM users": (),
        }.items():
            with self.subTest(text=text):
                self.assertEqual(statement_tables(text).catalogs, catalogs)

    def test_jpql_names_entities_not_paths(self):
        statement = statement_tables(
            "FROM Owner o LEFT JOIN FETCH o.pets JOIN Vet v ON v.city = o.city",
            jpql=True,
        )
        self.assertEqual(statement.reads, ("Owner", "Vet"))
        self.assertEqual(
            statement_tables("UPDATE Owner o SET o.city = :c", jpql=True).writes,
            ("Owner",),
        )

    def test_java_text_blocks(self):
        self.assertEqual(
            _text_block('"""\n    SELECT a\n      FROM b  \n    """'),
            "SELECT a\n  FROM b\n",
        )
        self.assertEqual(_text_block('"""\n  a \\\n  b\\s"""'), "a b ")


JAVA_SQL = {
    "pom.xml": "<project><artifactId>shop</artifactId></project>",
    "src/main/java/shop/Owner.java": """package shop;
import jakarta.persistence.*;
@Entity
@Table(name = "owners")
public class Owner { @Id Integer id; }
""",
    "src/main/java/shop/PetType.java": """package shop;
import jakarta.persistence.Entity;
@Entity(name = "Kind")
public class PetType { Integer id; }
""",
    "src/main/java/shop/OwnerRepository.java": """package shop;
import java.util.List;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.Repository;
public interface OwnerRepository extends Repository<Owner, Integer> {
    @Query("SELECT o FROM Owner o WHERE o.city = :city")
    List<Owner> inCity(String city);
    @Query("FROM Kind k ORDER BY k.name")
    List<PetType> kinds();
    @Query(value = "DELETE FROM visits WHERE pet_id = ?1", nativeQuery = true)
    void forget(int pet);
    @Query("SELECT u FROM Unknown u")
    List<Object> unknown();
}
""",
    "src/main/java/shop/JdbcStore.java": """package shop;
import jakarta.persistence.EntityManager;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.jdbc.core.simple.SimpleJdbcInsert;
public class JdbcStore {
    private static final String VISITS = "visits";
    private final JdbcTemplate jdbcTemplate;
    private final JdbcClient client;
    private final SimpleJdbcInsert insert;
    private EntityManager em;
    JdbcStore(JdbcTemplate jdbcTemplate, JdbcClient client) {
        this.jdbcTemplate = jdbcTemplate;
        this.client = client;
        this.insert = new SimpleJdbcInsert(jdbcTemplate).withTableName("pets");
    }
    int count() {
        return jdbcTemplate.queryForObject("SELECT count(*) FROM " + VISITS, Integer.class);
    }
    void rename(String table) {
        jdbcTemplate.update("UPDATE " + table + " SET name = ?", "x");
    }
    Object owners() {
        return client.sql(\"\"\"
            SELECT o.id
            FROM owners o
            JOIN pets p ON p.owner_id = o.id
            \"\"\").query(Object.class).list();
    }
    Object owner() {
        return em.createQuery("SELECT o FROM Owner o").getResultList();
    }
}
""",
}


@unittest.skipUnless(JAVA, "Install the java grammar")
class JavaSqlTests(unittest.TestCase):
    def test_queries_jdbc_and_entity_manager(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, JAVA_SQL)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["java"])
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES")
        )
        self.assertEqual(
            edges,
            [
                ("READS", "JdbcStore.count", "visits", "jdbc-sql"),
                ("READS", "JdbcStore.owner", "owners", "jpa-query"),
                ("READS", "JdbcStore.owners", "owners", "jdbc-sql"),
                ("READS", "JdbcStore.owners", "pets", "jdbc-sql"),
                ("READS", "OwnerRepository.inCity", "owners", "spring-data-query"),
                ("READS", "OwnerRepository.kinds", "kind", "spring-data-query"),
                ("WRITES", "JdbcStore.JdbcStore", "pets", "jdbc-insert-table"),
                ("WRITES", "OwnerRepository.forget", "visits", "spring-data-query"),
            ],
        )
        self.assertEqual(
            output.metadata.custom_metrics["sql_text"],
            {
                "statements": 9,
                "not_fixed": 1,
                "unknown_entity": 1,
                "sqlglot": 4,
                "tokens": 4,
                "tokens_not_parsed": 0,
                "builder": 0,
            },
        )
        for relationship in output.relationships:
            self.assertIsNotNone(get_rule(relationship.properties["rule_id"]))


ENTITY_MANAGER = {
    "pom.xml": "<project><artifactId>shop</artifactId></project>",
    "src/main/java/shop/Owner.java": JAVA_SQL["src/main/java/shop/Owner.java"],
    "src/main/java/shop/OwnerStore.java": """package shop;
import java.util.List;
import jakarta.persistence.EntityManager;
public class OwnerStore {
    private EntityManager em;
    private Owner current;
    private List<Owner> recent;
    void save(Owner owner) {
        if (owner.id == null) { em.persist(owner); } else { this.em.merge(owner); }
    }
    Owner load(int id) { return em.find(Owner.class, id); }
    void forgetCurrent() { em.remove(this.current); }
    void forgetRecent(Owner owner) { recent.remove(owner); }
    void unknown(Object thing) { em.remove(thing); }
}
""",
}


@unittest.skipUnless(JAVA, "Install the java grammar")
class EntityManagerTests(unittest.TestCase):
    def test_calls_on_declared_entities(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, ENTITY_MANAGER)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["java"])
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.properties["line"],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
            )
            for r in output.relationships
            if r.properties["rule_id"] == "data-contracts.jpa-entity-manager"
        )
        self.assertEqual(
            edges,
            [
                ("READS", "OwnerStore.load", 11, "owners"),
                ("WRITES", "OwnerStore.forgetCurrent", 12, "owners"),
                ("WRITES", "OwnerStore.save", 9, "owners"),
                ("WRITES", "OwnerStore.save", 9, "owners"),
            ],
        )
        self.assertEqual(
            output.metadata.custom_metrics["entity_manager_resolution"],
            {"linked": 4, "not_an_entity": 1},
        )


PYTHON_SQL = {
    "pyproject.toml": '[project]\nname = "jobs"\n',
    "jobs/store.py": """import sqlite3
import sqlalchemy as sa
from sqlalchemy import text

def pending(conn):
    return conn.execute(
        "SELECT j.id FROM jobs j "
        "JOIN workers w ON w.id = j.worker WHERE w.name = %s", ["a"]
    )

def finish(session, job):
    session.execute(sa.text("UPDATE jobs SET done = 1 WHERE id = :id"), {"id": job})

def archive(conn, day):
    conn.execute(text(f"INSERT INTO archive SELECT * FROM jobs WHERE day = {day}"))

def drop(conn, table):
    conn.execute("DELETE FROM %s" % table)

def ping(conn):
    conn.execute("SELECT 1")

conn = sqlite3.connect("jobs.db")
conn.executescript("DELETE FROM workers")
""",
    "jobs/other.py": """def run(client):
    client.execute("SELECT * FROM unrelated")
""",
}


@unittest.skipUnless(PYTHON, "Install the python grammar")
class PythonSqlTests(unittest.TestCase):
    def test_execute_calls_in_database_modules(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, PYTHON_SQL)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["python"])
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
            )
            for r in output.relationships
            if r.properties["rule_id"] == "data-contracts.python-sql"
        )
        self.assertEqual(
            edges,
            [
                ("READS", "archive", "jobs"),
                ("READS", "pending", "jobs"),
                ("READS", "pending", "workers"),
                ("WRITES", "archive", "archive"),
                ("WRITES", "finish", "jobs"),
                ("WRITES", "jobs/store.py", "workers"),
            ],
        )
        self.assertEqual(
            output.metadata.custom_metrics["sql_text"],
            {
                "statements": 6,
                "not_fixed": 1,
                "unknown_entity": 0,
                "sqlglot": 4,
                "tokens": 1,
                "tokens_not_parsed": 0,
                "builder": 0,
            },
        )


TYPESCRIPT = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)
SCRIPT_ORMS = {
    "package.json": '{"name": "shop", "devDependencies": {"prisma": "6.19.0"}, '
    '"dependencies": {"typeorm": "0.3.28"}}',
    "prisma/schema.prisma": """// The shop's tables.
datasource db {
  provider = "postgresql"
  url      = env("DATABASE_URL")
}

model User {
  id      Int     @id @default(autoincrement())
  profile UserProfile?
  @@map("users")
}

/// model Ghost {} is only a comment.
model UserProfile {
  id     Int  @id
  userId Int  @unique
  user   User @relation(fields: [userId], references: [id])
}
""",
    "src/users.ts": """import { PrismaClient } from "@prisma/client";
const prisma = new PrismaClient();

export async function listUsers() {
  return prisma.user.findMany({ include: { profile: true } });
}

export async function rename(id: number, name: string) {
  await prisma.userProfile.upsert({ where: { id }, create: {}, update: {} });
  return prisma.user.update({ where: { id }, data: { name } });
}

export function other(cache: any) {
  return cache.user.get(1);
}
""",
    "src/entities.ts": """import { Entity as Table, PrimaryGeneratedColumn } from "typeorm";

@Table({ name: "audit_events" })
export class AuditEvent {
  @PrimaryGeneratedColumn() id: number;
}

export @Table() class HTTPRequestLog {}

@Table(tableName) class Dynamic {}
""",
    "src/audit.ts": """import { Injectable } from "@nestjs/common";
import { InjectRepository } from "@nestjs/typeorm";
import { DataSource, Repository } from "typeorm";
import { AuditEvent, HTTPRequestLog } from "./entities";

@Injectable()
export class AuditService {
  constructor(
    @InjectRepository(AuditEvent) private events: Repository<AuditEvent>,
    private source: DataSource,
  ) {}

  logs() {
    return this.source.getRepository(HTTPRequestLog).find();
  }

  unknown() {
    return this.source.getRepository(Missing);
  }
}
""",
}


def _npm_registry():
    """node and npm, and the npm registry reachable: the engine fetches the
    prisma-schema-wasm build a schema's Prisma pins. The acceptance sandbox
    has no network; the database job, which has, runs these tests."""
    npm = shutil.which("npm")
    if not (shutil.which("node") and npm):
        return False
    try:
        return (
            subprocess.run(
                [npm, "view", "prisma@6.19.0", "version"],
                capture_output=True,
                timeout=60,
            ).returncode
            == 0
        )
    except (OSError, subprocess.SubprocessError):
        return False


NODE = _npm_registry()


def _go_proxy():
    """go, and the module proxy reachable: the engine builds GORM's own
    NamingStrategy against the gorm release a module pins. The acceptance
    sandbox has no network; the graph-port job, which has, runs these
    tests."""
    go = shutil.which("go")
    if not go:
        return False
    try:
        return (
            subprocess.run(
                [go, "mod", "download", "gorm.io/gorm@v1.25.12"],
                capture_output=True,
                timeout=120,
            ).returncode
            == 0
        )
    except (OSError, subprocess.SubprocessError):
        return False


GORM_RELEASES = _go_proxy()


PRISMA_COLUMNS = {
    "package.json": '{"name": "shop", "devDependencies": {"prisma": "6.19.0"}}',
    "prisma/schema.prisma": """datasource db {
  provider = "postgresql"
  url      = env("DATABASE_URL")
}

model User {
  id     Int    @id
  email  String @map("email_address")
  tenant Int
  name   String
  posts  Post[]
  @@unique([email, tenant])
  @@map("users")
}

model Post {
  id       Int    @id
  title    String
  authorId Int    @map("author_id")
  author   User   @relation(fields: [authorId], references: [id])
}
""",
    "prisma/migrations/0_init/migration.sql": 'CREATE TABLE "Post" '
    '("id" INTEGER, "title" TEXT, "author_id" INTEGER);\n',
    "prisma/migrations/migration_lock.toml": 'provider = "postgresql"\n',
    "src/repo.ts": """import { Prisma, PrismaClient } from "@prisma/client";
const prisma = new PrismaClient();

export async function find(email: string, tenant: number) {
  return prisma.user.findUnique({ where: { email_tenant: { email, tenant } }, select: { name: true } });
}

export async function list() {
  const rows = await prisma.user.findMany({ where: { posts: { some: { title: "x" } } } });
  return rows.map((r) => r.name);
}

export async function publish(authorId: number) {
  await prisma.post.create({ data: { title: "t", author: { connect: { id: authorId } } } });
}

export async function odd(input: any) {
  return prisma.user.count({ where: input });
}

export function named(name: string): Prisma.UserWhereInput {
  return { name };
}

export async function seed(names: string[]) {
  await prisma.user.createMany({ data: names.map((name, id) => ({ id, name, tenant: 1, email: name })) });
  await prisma.user.update({
    where: { id: 1 },
    data: { posts: { create: { id: 2, title: "t" } }, ...(names.length ? { name: "x" } : {}) },
  });
  const groups = await prisma.user.groupBy({ by: ["tenant"], _count: true });
  return groups.map((g) => g.tenant);
}

export async function short(where: Prisma.UserWhereInput) {
  return prisma.user.count({ where });
}

export async function byAuthor(email: string) {
  return prisma.post.findMany({ where: { author: { email } }, select: { title: true } });
}
""",
}


@unittest.skipUnless(TYPESCRIPT, "Install the typescript grammar")
class ScriptOrmTests(unittest.TestCase):
    def prisma_index(self, directory, per_model=False):
        """A scip-typescript index of src/repo.ts, with the client symbols
        of the prisma-client-js generator (namespace Prisma in index.d.ts),
        or of the prisma-client generator (a file per model)."""
        import deepthought
        from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

        client = (
            "scip-typescript npm app 1.0.0 src/generated/prisma/models/`User.ts`/"
            if per_model
            else "scip-typescript npm prisma-client-0 6.19.0 `index.d.ts`/Prisma/"
        )
        payload = (
            client + "$UserPayload#typeLiteral10:scalars."
            "`$Extensions.GetPayloadResult`:typeLiteral11:name."
        )
        index = wire.Index()
        index.metadata.tool_info.name = "scip-typescript"
        index.metadata.tool_info.version = "0.6.2"
        document = index.documents.add(relative_path="src/repo.ts")
        lines = PRISMA_COLUMNS["src/repo.ts"].split("\n")
        for line, text, symbol in (
            (9, "r.name", payload),
            (20, "UserWhereInput", client + "UserWhereInput#"),
            (31, "g.tenant", client + "UserGroupByOutputType#typeLiteral10:tenant."),
        ):
            start = lines[line].index(text) + (
                2 if text.startswith(("r.", "g.")) else 0
            )
            end = start + len(text) - (2 if text.startswith(("r.", "g.")) else 0)
            document.occurrences.add(symbol=symbol, range=[line, start, end])
        path = Path(directory) / ".index.scip"
        path.write_bytes(index.SerializeToString())
        return deepthought.ingest_scip(path, repository_id="r"), "sha256:test"

    @unittest.skipUnless(
        NODE, "Prisma schemas are read with node, npm and npm's registry"
    )
    def test_prisma_columns(self):
        self.prisma_columns(per_model=False)

    @unittest.skipUnless(
        NODE, "Prisma schemas are read with node, npm and npm's registry"
    )
    def test_prisma_columns_of_the_prisma_client_generator(self):
        # Prisma 7's prisma-client generator declares its types per model.
        self.prisma_columns(per_model=True)

    def prisma_columns(self, per_model):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, PRISMA_COLUMNS)
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r",
                    languages=["typescript"],
                    scip_indexes=(self.prisma_index(directory, per_model),),
                )
            )
        edges = sorted(
            (
                r.source_match["qualified_name"].split("::")[-2],
                r.type,
                r.target_match["qualified_name"].split("::db-table::")[1],
                r.properties["line"],
                r.properties["rule_id"].split(".", 1)[1],
                r.properties.get("columns_resolved", False),
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES", "READS_COLUMN", "WRITES_COLUMN")
        )
        key, row = "prisma-column-key", "prisma-scip-column-read"
        # A read picks rows when it is a WhereInput's: a relation filter
        # picks them by the foreign key the model holds.
        self.assertEqual(
            sorted(
                (
                    r.source_match["qualified_name"].split("::")[-2],
                    r.target_match["qualified_name"].split("::db-table::")[1],
                )
                for r in output.relationships
                if r.type == "READS_COLUMN" and r.properties.get("filters")
            ),
            [
                ("byAuthor", "post::column::author_id"),
                ("byAuthor", "users::column::email_address"),
                ("find", "users::column::email_address"),
                ("find", "users::column::tenant"),
                ("list", "post::column::title"),
                ("seed", "users::column::id"),
            ],
        )
        self.assertEqual(
            edges,
            [
                # A relation filter reads the foreign key the model holds.
                ("byAuthor", "READS", "post", 40, "prisma-client", True),
                ("byAuthor", "READS_COLUMN", "post::column::author_id", 40, key, False),
                ("byAuthor", "READS_COLUMN", "post::column::title", 40, key, False),
                (
                    "byAuthor",
                    "READS_COLUMN",
                    "users::column::email_address",
                    40,
                    key,
                    False,
                ),
                # A compound unique key reads its fields' columns; the select
                # names every column the rows hold.
                ("find", "READS", "users", 5, "prisma-client", True),
                ("find", "READS_COLUMN", "users::column::email_address", 5, key, False),
                ("find", "READS_COLUMN", "users::column::name", 5, key, False),
                ("find", "READS_COLUMN", "users::column::tenant", 5, key, False),
                # Whole rows come back: their readers are the row reads.
                ("list", "READS", "users", 9, "prisma-client", False),
                # A relation filter names the related model's fields.
                ("list", "READS_COLUMN", "post::column::title", 9, key, False),
                ("list", "READS_COLUMN", "users::column::name", 10, row, False),
                # What a function declared to return a WhereInput returns.
                ("named", "READS_COLUMN", "users::column::name", 22, key, False),
                # The where is not an object literal: unknown columns.
                ("odd", "READS", "users", 18, "prisma-client", False),
                # connect sets the foreign key the post holds, found by the
                # user's id.
                ("publish", "READS_COLUMN", "users::column::id", 14, key, False),
                ("publish", "WRITES", "post", 14, "prisma-client", True),
                ("publish", "WRITES_COLUMN", "post::column::author_id", 14, key, False),
                ("publish", "WRITES_COLUMN", "post::column::title", 14, key, False),
                # groupBy returns only its by fields; its rows' fields are
                # read through the index.
                ("seed", "READS", "users", 31, "prisma-client", True),
                ("seed", "READS_COLUMN", "users::column::id", 28, key, False),
                ("seed", "READS_COLUMN", "users::column::tenant", 31, key, False),
                ("seed", "READS_COLUMN", "users::column::tenant", 32, row, False),
                # createMany's data from a map callback; update's nested
                # create writes the related model, and a conditional spread
                # is read on both branches.
                ("seed", "WRITES", "users", 26, "prisma-client", True),
                ("seed", "WRITES", "users", 27, "prisma-client", True),
                ("seed", "WRITES_COLUMN", "post::column::id", 29, key, False),
                ("seed", "WRITES_COLUMN", "post::column::title", 29, key, False),
                (
                    "seed",
                    "WRITES_COLUMN",
                    "users::column::email_address",
                    26,
                    key,
                    False,
                ),
                ("seed", "WRITES_COLUMN", "users::column::id", 26, key, False),
                ("seed", "WRITES_COLUMN", "users::column::name", 26, key, False),
                ("seed", "WRITES_COLUMN", "users::column::name", 29, key, False),
                ("seed", "WRITES_COLUMN", "users::column::tenant", 26, key, False),
                # The where is a variable: its columns are not known here.
                ("short", "READS", "users", 36, "prisma-client", False),
            ],
        )
        # users has no migration: its columns are the DMMF's; Post's are its
        # migration's.
        declared = sorted(
            r.target_match["qualified_name"].split("::db-table::")[1]
            for r in output.relationships
            if r.type == "HAS_COLUMN"
            and r.properties["rule_id"] == "data-contracts.prisma-column"
        )
        self.assertEqual(
            declared,
            [
                "users::column::email_address",
                "users::column::id",
                "users::column::name",
                "users::column::tenant",
            ],
        )
        self.assertEqual(
            output.metadata.custom_metrics["prisma_columns"],
            {
                "columns_declared": 4,
                "keys": 19,
                "typed_inputs": 1,
                "typed_input_keys": 1,
                "row_reads": 2,
            },
        )

    @unittest.skipUnless(
        NODE, "Prisma schemas are read with node, npm and npm's registry"
    )
    def test_prisma_and_typeorm(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, SCRIPT_ORMS)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["typescript"])
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type not in ("CONTAINS", "HAS_COLUMN", "READS_COLUMN", "WRITES_COLUMN")
            and "::column::" not in r.target_match["qualified_name"]
        )
        self.assertEqual(
            edges,
            [
                ("DECLARES", "prisma/schema.prisma", "userprofile", "prisma-model"),
                ("DECLARES", "prisma/schema.prisma", "users", "prisma-model"),
                (
                    "MAPS_TO",
                    "AuditEvent",
                    "audit_events",
                    "typeorm-entity-name",
                ),
                (
                    "MAPS_TO",
                    "HTTPRequestLog",
                    "http_request_log",
                    "typeorm-default-table-name",
                ),
                (
                    "READS",
                    "AuditService.constructor",
                    "audit_events",
                    "typeorm-repository",
                ),
                (
                    "READS",
                    "AuditService.logs",
                    "http_request_log",
                    "typeorm-repository",
                ),
                # Its include returns the users' profiles too.
                ("READS", "listUsers", "userprofile", "prisma-relation-load"),
                ("READS", "listUsers", "users", "prisma-client"),
                # The profile's relation holds the foreign key to users.
                ("REFERENCES_TABLE", "db-table", "users", "prisma-foreign-key"),
                (
                    "WRITES",
                    "AuditService.constructor",
                    "audit_events",
                    "typeorm-repository",
                ),
                ("WRITES", "rename", "userprofile", "prisma-client"),
                ("WRITES", "rename", "users", "prisma-client"),
            ],
        )
        metrics = output.metadata.custom_metrics
        self.assertEqual(
            (metrics["prisma_models"], metrics["typeorm_entities"]), (2, 2)
        )
        self.assertEqual(
            metrics["prisma_schema"],
            {
                "engines": {
                    "prisma/schema.prisma": (
                        "6.19.0-26.2ba551f319ab1df4bc874a89965d8b3641056773"
                    )
                },
                "unread": 0,
            },
        )
        self.assertEqual(
            metrics["orm_access_resolution"],
            {
                "prisma_linked": 3,
                "prisma_ambiguous": 0,
                "typeorm_linked": 2,
                "typeorm_not_an_entity": 1,
                "typeorm_name_rule_replaced": 0,
                "typeorm_name_rule_kept": 0,
                "typeorm_index_unresolved": 0,
            },
        )
        for relationship in output.relationships:
            self.assertIsNotNone(get_rule(relationship.properties["rule_id"]))

    def test_typeorm_entity_schema(self):
        # An entity in a schema maps to the schema's table. SQL keys a table
        # by its name alone, as every SQL reader does, so the raw SQL here
        # (read as whole SQL text) names its own table.
        files = {
            "src/workflow-version.entity.ts": (
                "import { Entity, PrimaryColumn } from 'typeorm';\n\n"
                "@Entity({ name: 'workflowVersion', schema: 'core' })\n"
                "export class WorkflowVersionEntity {\n"
                "  @PrimaryColumn()\n  id: string;\n}\n"
            ),
            "src/prefill.ts": (
                "export async function prefill(db: { query(sql: string): void }) {\n"
                "  await db.query('INSERT INTO core.\"workflowVersion\" (id) VALUES (1)');\n"
                "}\n"
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["typescript"])
            )
        maps = sorted(
            r.target_match["qualified_name"].rsplit("::", 1)[1]
            for r in output.relationships
            if r.type == "MAPS_TO"
        )
        self.assertEqual(maps, ["core.workflowversion"])
        tables = sorted(
            n.properties["name"] for n in output.nodes if "DbTable" in n.labels
        )
        self.assertEqual(tables, ["core.workflowversion", "workflowversion"])

    def test_typeorm_release_of_an_entity(self):
        from deepthought.analysis.adapters.frameworks.typeorm.naming import (
            project_release,
        )

        with tempfile.TemporaryDirectory() as directory:
            write(
                directory,
                {
                    "package.json": '{"dependencies": {"typeorm": "^0.3.0"}}',
                    "api/package.json": '{"dependencies": {"typeorm": "^0.2.0"}}',
                    "api/src/a.ts": "",
                    "web/src/b.ts": "",
                    "web/yarn.lock": 'typeorm@^0.3.0:\n  version "0.3.17"\n',
                    # NestJS projects lock @nestjs/typeorm next to typeorm.
                    "pnpm/src/d.ts": "",
                    "pnpm/package.json": '{"dependencies": {"typeorm": "^0.3.17"}}',
                    "pnpm/pnpm-lock.yaml": "lockfileVersion: '9.0'\npackages:\n"
                    "  '@nestjs/typeorm@10.0.2':\n    resolution: {}\n"
                    "  typeorm@0.3.20:\n    resolution: {}\nsnapshots:\n"
                    "  '@nestjs/typeorm@10.0.2(typeorm@0.3.20(pg@8.11.3))':\n"
                    "    dependencies: {}\n",
                    "pnpm8/src/e.ts": "",
                    "pnpm8/pnpm-lock.yaml": "packages:\n"
                    "  /@nestjs/typeorm@10.0.2:\n    resolution: {}\n"
                    "  /typeorm@0.3.19:\n    resolution: {}\n",
                    "bun/src/f.ts": "",
                    "bun/bun.lock": '{"packages": {"@nestjs/typeorm": '
                    '["@nestjs/typeorm@10.0.2", ""], "typeorm": ["typeorm@0.3.18", ""]}}',
                    "cli/src/c.ts": "",
                    "cli/node_modules/typeorm/package.json": '{"version": "0.3.20"}',
                    "cli/package-lock.json": '{"packages": {"node_modules/typeorm": '
                    '{"version": "0.3.1"}}}',
                },
            )
            # The nearest declared range, when nothing is locked or installed.
            self.assertEqual(
                project_release(directory, "api/src/a.ts"), ("range", "^0.2.0")
            )
            self.assertEqual(
                project_release(directory, "web/src/b.ts"), ("release", "0.3.17")
            )
            for file, release in (
                ("pnpm/src/d.ts", "0.3.20"),
                ("pnpm8/src/e.ts", "0.3.19"),
                ("bun/src/f.ts", "0.3.18"),
            ):
                self.assertEqual(
                    project_release(directory, file), ("release", release), file
                )
            # Installed before locked, in the same directory.
            self.assertEqual(
                project_release(directory, "cli/src/c.ts"), ("release", "0.3.20")
            )

    def test_typeorm_project_strategy_is_a_typeorm_class(self):
        from deepthought.analysis.adapters.frameworks.typeorm.naming import (
            project_strategy,
        )

        asset = (
            "import { AssetNaming } from './asset-naming';\n"
            "export class FileNaming implements AssetNaming {\n"
            "  name(f: string) { return f; }\n}\n"
        )
        storage = (
            "/**\n * @example\n"
            " * plugin.init({ namingStrategy: new FileNaming() });\n */\n"
            "export const url = 'http://example.test'; // namingStrategy: new Gone()\n"
        )
        spec = (
            "import { DefaultNamingStrategy } from 'typeorm';\n"
            "class SpecNaming extends DefaultNamingStrategy {}\n"
            "const ds = { namingStrategy: new SpecNaming() };\n"
        )
        base = (
            "import * as orm from 'typeorm';\n"
            "export class BaseNaming extends orm.DefaultNamingStrategy {}\n"
        )
        own = (
            "const { DefaultNamingStrategy: D } = require('typeorm');\n"
            "import { BaseNaming } from './base';\n"
            "export class OwnNaming extends BaseNaming {}\n"
        )
        options = "export const options = { namingStrategy: new OwnNaming() };\n"
        scripts = [
            ("src/asset-naming.ts", asset.encode()),
            ("src/storage.ts", storage.encode()),
            ("src/migrate.spec.ts", spec.encode()),
            ("src/base.ts", base.encode()),
        ]
        # A comment example, a test file's options, and another library's
        # namingStrategy option: TypeORM's default names, nothing unread.
        self.assertEqual(project_strategy("/r", scripts), (None, None))
        scripts.append(("src/other.ts", b"x = { namingStrategy: new FileNaming() };"))
        self.assertEqual(project_strategy("/r", scripts), (None, None))
        # A class reaching typeorm's strategy through a local base class.
        scripts += [("src/own.ts", own.encode()), ("src/ds.js", options.encode())]
        strategy, reason = project_strategy("/r", scripts)
        self.assertIsNone(reason)
        self.assertEqual(
            (strategy["name"], strategy["file"]), ("OwnNaming", "/r/src/own.ts")
        )
        # A strategy class from a package (declared nowhere here) still counts.
        scripts.append(("src/pkg.ts", b"y = { namingStrategy: new SnakeNaming() };"))
        self.assertEqual(
            project_strategy("/r", scripts),
            (None, "several naming strategy classes: OwnNaming, SnakeNaming"),
        )

    @unittest.skipUnless(
        NODE, "TypeORM's naming strategy is installed with npm from its registry"
    )
    def test_typeorm_project_naming_strategy(self):
        from deepthought.analysis.adapters.frameworks.typeorm.naming import (
            _indexer_typescript,
            column_names,
            project_strategy,
            table_names,
        )

        if _indexer_typescript() is None:
            self.skipTest("scip-typescript's typescript compiles the strategy")
        files = {
            "package.json": '{"dependencies": {"typeorm": "0.3.28"}}',
            "src/naming.ts": (
                "import { DefaultNamingStrategy } from "
                '"typeorm/naming-strategy/DefaultNamingStrategy";\n'
                'import { Table } from "typeorm";\n'
                'import { log } from "./log";\n'
                "export class SnakeNaming extends DefaultNamingStrategy {\n"
                "  tableName(target: string, given: string | undefined): string {\n"
                '    return given || "t_" + target.toLowerCase();\n'
                "  }\n"
                "  columnName(p: string, custom: string, prefixes: string[]): string {\n"
                '    return custom || p.replace(/[A-Z]/g, (m) => "_" + m.toLowerCase());\n'
                "  }\n"
                "}\n"
            ),
            "src/ds.ts": (
                'import { SnakeNaming } from "./naming";\n'
                "export const options = { namingStrategy: new SnakeNaming() };\n"
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            scripts = [(f, c.encode()) for f, c in files.items() if f.endswith(".ts")]
            strategy, reason = project_strategy(directory, scripts)
            self.assertIsNone(reason)
            self.assertEqual(strategy["name"], "SnakeNaming")
            entity = "src/user.ts"
            names, unread = column_names(
                directory,
                [
                    (entity, ("column", "firstName", None, ())),
                    (entity, ("column", "lastName", "surname", ())),
                    # Inherited from TypeORM's own strategy.
                    (entity, ("join", "role", "id")),
                ],
                strategy=strategy,
            )
            self.assertEqual(unread, {})
            self.assertEqual(
                sorted(names.values()), ["first_name", "roleId", "surname"]
            )
            tables, unread = table_names(
                directory, [(entity, "User")], strategy=strategy
            )
            self.assertEqual((tables, unread), ({(entity, "User"): "t_user"}, {}))
            # Two strategy classes: none is run.
            scripts.append(("src/other.ts", b"x = { namingStrategy: new Other() }"))
            self.assertEqual(
                project_strategy(directory, scripts),
                (None, "several naming strategy classes: Other, SnakeNaming"),
            )

    @unittest.skipUnless(
        NODE, "TypeORM's naming strategy is installed with npm from its registry"
    )
    def test_typeorm_child_entities_and_project_get_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, TYPEORM_WRAPPERS)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["typescript"])
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type != "CONTAINS"
        )
        # A project's own getRepository(ctx, Entity) is not TypeORM's API:
        # without a TypeScript index nothing reads it by its name.
        self.assertEqual(
            edges,
            [
                ("MAPS_TO", "Allocation", "stock_movement", "typeorm-child-entity"),
                ("MAPS_TO", "Order", "order", "typeorm-default-table-name"),
                ("MAPS_TO", "Sale", "stock_movement", "typeorm-child-entity"),
                (
                    "MAPS_TO",
                    "StockMovement",
                    "stock_movement",
                    "typeorm-default-table-name",
                ),
                ("READS", "OrderService.count", "order", "typeorm-repository"),
            ],
        )
        metrics = output.metadata.custom_metrics
        self.assertEqual(
            metrics["typeorm_child_entities"], {"linked": 2, "base_not_an_entity": 0}
        )
        self.assertEqual(
            metrics["orm_access_resolution"],
            {
                "prisma_linked": 0,
                "prisma_ambiguous": 0,
                "typeorm_linked": 1,
                "typeorm_not_an_entity": 0,
                "typeorm_name_rule_replaced": 0,
                "typeorm_name_rule_kept": 0,
                "typeorm_index_unresolved": 0,
            },
        )
        for relationship in output.relationships:
            self.assertIsNotNone(get_rule(relationship.properties["rule_id"]))


PRISMA_FOLDER = {
    "apps/package-lock.json": """{"packages": {
  "node_modules/@prisma/engines-version": {
    "version": "6.19.0-26.2ba551f319ab1df4bc874a89965d8b3641056773"
  }
}}""",
    "apps/api/package.json": '{"dependencies": {"@prisma/client": "^5.0.0"}}',
    # A multi-file schema: the datasource file's folder holds the models.
    "apps/api/prisma/schema/main.prisma": """datasource db {
  provider = "postgresql"
  url      = env("DATABASE_URL")
}
""",
    "apps/api/prisma/schema/models/post.prisma": """model Post {
  id       Int    @id
  authorId Int    @map("author_id")
  author   Author @relation(fields: [authorId], references: [id], onDelete: Cascade)
  @@map(name: "posts")
}
""",
    "apps/api/prisma/schema/author.prisma": """
// model Author is declared below.
model Author {
  id    Int    @id
  posts Post[]
}
""",
    # The engine rejects this schema (a relation with no opposite field).
    "tools/broken/package.json": '{"devDependencies": {"prisma": "6.19.0"}}',
    "tools/broken/schema.prisma": """datasource db {
  provider = "sqlite"
  url      = "file:dev.db"
}

model Orphan {
  id   Int  @id
  peer Peer?
}

model Peer {
  id Int @id
}
""",
    # No Prisma version anywhere up the tree.
    "scratch/loose.prisma": """model Loose {
  id Int @id
}
""",
}


class PrismaVersionTests(unittest.TestCase):
    def test_installed_and_locked_versions_win_over_declared_ranges(self):
        from deepthought.analysis.adapters.frameworks.prisma.schema import (
            project_version,
        )

        with tempfile.TemporaryDirectory() as directory:
            write(directory, PRISMA_FOLDER)
            file = "apps/api/prisma/schema/main.prisma"
            self.assertEqual(
                project_version(directory, file),
                ("engines", "6.19.0-26.2ba551f319ab1df4bc874a89965d8b3641056773"),
            )
            os.remove(Path(directory) / "apps" / "package-lock.json")
            self.assertEqual(project_version(directory, file), ("prisma", "^5.0.0"))
            write(
                directory,
                {"apps/api/node_modules/prisma/package.json": '{"version": "5.22.0"}'},
            )
            self.assertEqual(project_version(directory, file), ("prisma", "5.22.0"))
            self.assertIsNone(project_version(directory, "scratch/loose.prisma"))
            write(
                directory,
                {"scratch/deno.json": '{"imports": {"prisma": "npm:prisma@7.10.0"}}'},
            )
            self.assertEqual(
                project_version(directory, "scratch/loose.prisma"), ("prisma", "7.10.0")
            )
            os.remove(Path(directory) / "scratch" / "deno.json")
            write(
                directory,
                {
                    "pnpm-lock.yaml": "packages:\n  '@prisma/engines-version@7.1.1-3.abc':\n"
                },
            )
            self.assertEqual(
                project_version(directory, "scratch/loose.prisma"),
                ("engines", "7.1.1-3.abc"),
            )


@unittest.skipUnless(
    NODE, "Prisma schemas are read with node, npm and the npm registry"
)
class PrismaSchemaTests(unittest.TestCase):
    def test_schema_stands_for_its_migrations(self):
        files = {
            **PRISMA_FOLDER,
            "apps/api/prisma/migrations/migration_lock.toml": 'provider = "postgresql"\n',
            # An old table, dropped since: its key is not in the schema.
            "apps/api/prisma/migrations/0_init/migration.sql": "CREATE TABLE "
            '"Draft" (id int, "authorId" int REFERENCES "Author" (id));\n',
            # Not Prisma Migrate's: no lock file beside it.
            "db/migrations/0_init/migration.sql": "CREATE TABLE notes "
            "(id int, author int REFERENCES writers (id));\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["python"])
            )
        self.assertEqual(
            sorted(
                (
                    r.source_match["qualified_name"].rsplit("::", 1)[-1],
                    r.target_match["qualified_name"].rsplit("::", 1)[-1],
                    r.properties["rule_id"],
                )
                for r in output.relationships
                if r.type == "REFERENCES_TABLE"
            ),
            [
                ("notes", "writers", "data-contracts.sql-foreign-key"),
                ("posts", "author", "data-contracts.prisma-foreign-key"),
            ],
        )
        self.assertEqual(
            output.metadata.custom_metrics["foreign_keys"][
                "prisma_migration_files_superseded"
            ],
            1,
        )

    def test_folders_rejections_and_missing_versions(self):
        from deepthought.analysis.adapters.frameworks.prisma.schema import read_schemas

        with tempfile.TemporaryDirectory() as directory:
            files = {k: v for k, v in PRISMA_FOLDER.items() if k.endswith(".prisma")}
            write(directory, PRISMA_FOLDER)
            read = read_schemas(directory, files)
        self.assertEqual(
            [
                (m.file, m.model, m.table, m.explicit, m.line, m.foreign_keys)
                for m in read.models
            ],
            [
                (
                    "apps/api/prisma/schema/author.prisma",
                    "Author",
                    "Author",
                    False,
                    3,
                    (),
                ),
                (
                    "apps/api/prisma/schema/models/post.prisma",
                    "Post",
                    "posts",
                    True,
                    1,
                    # Post holds the foreign key; @map names its column.
                    (("Author", ("author_id",), ("id",), "Cascade"),),
                ),
            ],
        )
        self.assertEqual(
            sorted(read.unread), ["scratch/loose.prisma", "tools/broken/schema.prisma"]
        )
        self.assertIn("no Prisma version", read.unread["scratch/loose.prisma"])
        self.assertIn(
            "opposite relation field", read.unread["tools/broken/schema.prisma"]
        )
        self.assertEqual(
            sorted(read.engines),
            [
                "apps/api/prisma/schema/author.prisma",
                "apps/api/prisma/schema/main.prisma",
                "apps/api/prisma/schema/models/post.prisma",
            ],
        )

    @unittest.skipUnless(TYPESCRIPT, "Install the typescript grammar")
    def test_unread_schema_makes_the_run_partial(self):
        call = 'import { PrismaClient } from "@prisma/client";\n'
        call += "export const posts = () => new PrismaClient().post.findMany();\n"
        with tempfile.TemporaryDirectory() as directory:
            write(
                directory,
                {
                    "scratch/package.json": '{"name": "scratch"}',
                    "scratch/loose.prisma": "model Post {\n  id Int @id\n}\n",
                    "scratch/app.ts": call,
                    "shop/package.json": '{"dependencies": {"prisma": "6.19.0"}}',
                    "shop/schema.prisma": "model Post {\n  id Int @id\n}\n",
                    "shop/app.ts": call,
                },
            )
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["typescript"])
            )
        metrics = output.metadata.custom_metrics
        self.assertEqual(metrics["prisma_models"], 1)
        self.assertEqual(metrics["analysis_status"], "partial")
        self.assertEqual(
            metrics["orm_access_resolution"],
            {
                "prisma_linked": 1,
                "prisma_ambiguous": 0,
                "prisma_schema_unread": 1,
                "typeorm_index_unresolved": 0,
                "typeorm_linked": 0,
                "typeorm_name_rule_replaced": 0,
                "typeorm_name_rule_kept": 0,
                "typeorm_not_an_entity": 0,
            },
        )
        # The scratch caller is not linked to the shop's Post.
        self.assertEqual(
            sorted(
                r.source_match["qualified_name"].split("::")[1]
                for r in output.relationships
                if r.type == "READS"
            ),
            ["shop/app.ts"],
        )
        self.assertTrue(
            any(
                w.startswith(
                    "prisma_schema_unread: scratch/loose.prisma: no Prisma version"
                )
                for w in output.metadata.warnings
            ),
            output.metadata.warnings,
        )


TYPEORM_WRAPPERS = {
    "package.json": '{"name": "stock", "dependencies": {"typeorm": "0.3.28"}}',
    "src/entity.ts": """import { ChildEntity, Entity, TableInheritance } from "typeorm";

@Entity()
export class Order {}

@Entity()
@TableInheritance({ column: { name: "type" } })
export abstract class StockMovement {}

@ChildEntity()
export class Allocation extends StockMovement {}

@ChildEntity()
export class Sale extends Allocation {}
""",
    "src/order.service.ts": """import { In } from "typeorm";
import { Order, Sale } from "./entity";
import { Connection } from "./connection";

export class OrderService {
    constructor(private connection: Connection) {}

    async find(ctx, ids) {
        return this.connection.getRepository(ctx, Order).find({ where: { id: In(ids) } });
    }

    async save(ctx, order) {
        return this.connection.getRepository(ctx, Order).save(order);
    }

    count() {
        return this.connection.raw.getRepository(Order).count();
    }

    query(ctx) {
        return this.connection.getRepository(ctx, Order).createQueryBuilder("o");
    }

    sales(ctx) {
        return this.connection.getRepository(ctx, Sale).findOneBy({});
    }

    dynamic(ctx, entity) {
        // A parameter names no entity.
        return this.connection.getRepository(ctx, entity).find();
    }

    unknown(ctx) {
        // An imported class that is not an entity.
        return this.connection.getRepository(ctx, Connection).find();
    }
}
""",
    "src/connection.ts": """export class Connection {
    raw: any;
    getRepository(ctx, target?) {
        return this.raw.getRepository(target ?? ctx);
    }
}
""",
}


GO = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_go"
)
GO_SQL = {
    "go.mod": "module example.com/shop\n",
    "store/user.go": """package store

import (
\t"context"
\t"database/sql"
)

type User struct{ ID int }

func (User) TableName() string { return "accounts" }

type Session struct{}

func (*Session) TableName() string { return name() }

type Store struct{ db *sql.DB }

func (s *Store) Find(ctx context.Context, id int) {
\ts.db.QueryRowContext(ctx, "SELECT id FROM accounts WHERE id = $1", id)
}

func (s *Store) Purge(table string) {
\ts.db.Exec(`DELETE FROM sessions` + " WHERE expired")
\ts.db.Exec("TRUNCATE " + table)
\ts.db.Exec("VACUUM")
}
""",
    "other/cache.go": """package other

func Get(c Cache) { c.Get("SELECT * FROM nothing") }
""",
}


SCRIPT_SQL = {
    "result/package.json": "{}",
    "result/server.js": """const { Pool } = require('pg');
const pool = new Pool({ connectionString: 'postgres://postgres@db/postgres' });

function getVotes(client) {
  client.query('SELECT vote, COUNT(id) AS count FROM votes GROUP BY vote', [], () => {});
}

async function record(id, vote) {
  await pool.query({ text: 'INSERT INTO votes (id, vote) VALUES ($1, $2)', values: [id, vote] });
  await pool.query(`UPDATE votes SET vote = $1 WHERE id = ${id}`);
  await pool.query('DELETE FROM ' + 'audit' + ' WHERE id = $1', [id]);
}

function dynamic(table) {
  return pool.query(`SELECT * FROM ${table}`);
}

function notSql(cache) {
  return cache.get('select the cached value');
}
""",
    # Tagged templates: the template is the statement, whatever the tag.
    "users/package.json": "{}",
    "users/repo.ts": """import { sql } from 'slonik';

export class Users {
  async byEmail(email: string) {
    return this.pool.one(sql.type(schema)`SELECT * FROM "users" WHERE email = ${email}`);
  }
  async remove(id: string) {
    return this.pool.query(sql`DELETE FROM wallets WHERE id = ${id}`);
  }
  fragment() {
    return sql`, `;
  }
  columns(table: string) {
    return this.pool.any(sql`SELECT attname FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid WHERE c.relname = ${table}`);
  }
}
""",
    "other/package.json": "{}",
    "other/map.js": """// No SQL driver: the query call is not read, its whole SQL text is.
export const run = (db) => db.query('SELECT * FROM votes');
""",
}


@unittest.skipUnless(TYPESCRIPT, "Install the typescript grammar")
class ScriptSqlTests(unittest.TestCase):
    def test_query_calls_in_files_importing_a_driver(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, SCRIPT_SQL)
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["javascript", "typescript"]
                )
            )
        rows = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type not in ("CONTAINS", "POSSIBLY_SHARED")
        )
        rule = "data-contracts.script-sql"
        self.assertEqual(
            rows,
            [
                ("READS", "Users.byEmail", "users", rule),
                # Catalogs read with text the code does not fix are kept.
                ("READS", "Users.columns", "pg_catalog.pg_attribute", rule),
                ("READS", "Users.columns", "pg_catalog.pg_class", rule),
                ("READS", "getVotes", "votes", rule),
                ("READS", "run", "votes", "data-contracts.sql-text"),
                ("WRITES", "Users.remove", "wallets", rule),
                ("WRITES", "record", "audit", rule),
                ("WRITES", "record", "votes", rule),
                ("WRITES", "record", "votes", rule),
            ],
        )
        self.assertEqual(output.metadata.custom_metrics["sql_text"]["not_fixed"], 1)


def go_edges(output):
    return sorted(
        (
            r.type,
            r.source_match["qualified_name"].split("::")[-2],
            r.target_match["qualified_name"].rsplit("::", 1)[1],
            r.properties["rule_id"].split(".", 1)[1],
        )
        for r in output.relationships
        # GORM columns have their own test.
        if r.type != "CONTAINS" and "gorm-column" not in r.properties["rule_id"]
    )


@unittest.skipUnless(GO, "Install the go grammar")
class GoSqlTests(unittest.TestCase):
    """The tree-sitter rules, as they read Go files the type checker did
    not check."""

    def test_missing_go_fails_loudly(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch(
                "deepthought.analysis.adapters.languages.go.facts.toolchain",
                return_value=None,
            ),
        ):
            write(directory, GO_SQL)
            with self.assertRaises(GoMissing):
                asyncio.run(DataContractTool(directory).analyze("r", languages=["go"]))

    def test_sqlc_models_map_to_the_tables_whose_columns_they_hold(self):
        def unchecked(root, files, modules):
            return GoFacts(uncovered=dict.fromkeys(files, "not_checked"))

        files = {
            "go.mod": "module example.com/app\n\ngo 1.22\n",
            "store/sqlc.yaml": "version: '2'\n"
            "sql:\n"
            "  - engine: postgresql\n"
            "    schema: migrations\n"
            "    queries: queries.sql\n"
            "    gen:\n"
            "      go:\n"
            "        package: db\n"
            "        out: db\n"
            "        rename:\n"
            "          url: Link\n",
            "store/migrations/0001_init.sql": "-- +goose Up\n"
            "CREATE TABLE accounts (id bigint, full_name text, url text);\n"
            "CREATE TABLE events (id bigint, account_id bigint, kind text);\n"
            "CREATE TABLE audit (id bigint, account_id bigint, kind text);\n"
            "CREATE TABLE tokens (token text, owner_id bigint);\n"
            "-- +goose Down\n"
            "DROP TABLE tokens;\n",
            "store/queries.sql": "-- name: GetAccount :one\n"
            "SELECT * FROM accounts WHERE id = $1;\n",
            "store/db/models.go": "// Code generated by sqlc. DO NOT EDIT.\n"
            "package db\n\n"
            "type Account struct {\n\tID int64\n\tFullName string\n"
            "\tLink string\n}\n\n"
            # Two tables hold these columns: no link.
            "type Event struct {\n\tID int64\n\tAccountID int64\n"
            "\tKind string\n}\n\n"
            'type Credential struct {\n\tKey string `db:"token"`\n'
            '\tOwner int64 `db:"owner_id"`\n}\n\n'
            # Not a table of the schema (a view, or sqlc's Null enum type).
            "type NullKind struct {\n\tKind string\n\tValid bool\n}\n",
            # A struct outside the configured models file is not a model.
            "store/other.go": "package store\n\n"
            "type Account struct {\n\tID int64\n\tFullName string\n"
            "\tURL string\n}\n",
        }
        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch(
                "deepthought.analysis.adapters.languages.go.facts.collect",
                side_effect=unchecked,
            ),
        ):
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["go"])
            )
        edges = sorted(
            (
                r.source_match["qualified_name"].split("::")[1],
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
            )
            for r in output.relationships
            if r.properties.get("rule_id") == "data-contracts.sqlc-model"
        )
        self.assertEqual(
            edges,
            [
                ("store/db/models.go", "Account", "accounts"),
                ("store/db/models.go", "Credential", "tokens"),
            ],
        )
        self.assertEqual(
            output.metadata.custom_metrics["sqlc_models"],
            {"configs": 1, "linked": 2, "no_table": 1, "ambiguous": 1},
        )

    def test_sql_text_and_gorm_table_names(self):
        def unchecked(root, files, modules):
            return GoFacts(uncovered=dict.fromkeys(files, "not_checked"))

        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch(
                "deepthought.analysis.adapters.languages.go.facts.collect",
                side_effect=unchecked,
            ),
        ):
            write(directory, GO_SQL)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["go"])
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type != "CONTAINS"
        )
        self.assertEqual(
            edges,
            [
                ("MAPS_TO", "User", "accounts", "gorm-table-name"),
                # Not run by a SQL package, but whole SQL text all the same.
                ("READS", "Get", "nothing", "sql-text"),
                ("READS", "Store.Find", "accounts", "go-sql"),
                ("WRITES", "Store.Purge", "sessions", "go-sql"),
            ],
        )
        metrics = output.metadata.custom_metrics
        self.assertEqual(
            metrics["gorm_table_names"], {"linked": 1, "type_not_found": 0}
        )
        self.assertEqual(
            metrics["sql_text"],
            {
                "statements": 3,
                "not_fixed": 1,
                "unknown_entity": 0,
                "sqlglot": 2,
                "tokens": 0,
                "tokens_not_parsed": 0,
                "builder": 0,
            },
        )
        self.assertEqual(
            metrics["go_type_facts"]["files_not_checked"], {"not_checked": 2}
        )

    def test_a_nested_package_resolves_undeclared_tables_upwards(self):
        # A Go module inside a package whose schema creates the tables uses
        # them without declaring them: they resolve to the declaring
        # package, so code writing a table in one language reaches code
        # reading it in the other. A nested package that creates its own
        # table of that name keeps it.
        def unchecked(root, files, modules):
            return GoFacts(uncovered=dict.fromkeys(files, "not_checked"))

        files = {f"db/go/{path}": text for path, text in GO_SQL.items()}
        files["db/package.json"] = '{"name": "db"}\n'
        files["db/schema.sql"] = (
            "CREATE TABLE accounts (id int);\nCREATE TABLE sessions (id int);\n"
        )
        files["db/tools/package.json"] = '{"name": "tools"}\n'
        files["db/tools/schema.sql"] = "CREATE TABLE accounts (id int);\n"
        files["other/package.json"] = '{"name": "other"}\n'
        files["other/schema.sql"] = "CREATE TABLE accounts (id int);\n"
        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch(
                "deepthought.analysis.adapters.languages.go.facts.collect",
                side_effect=unchecked,
            ),
        ):
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["go"])
            )
        tables = sorted(
            (n.properties["scope"], n.properties["name"])
            for n in output.nodes
            if "DbTable" in n.labels
        )
        # The sibling package's table stays its own.
        self.assertEqual(
            tables,
            [
                # The SQL text of a file running no SQL package.
                ("db/go/go.mod", "nothing"),
                ("db/package.json", "accounts"),
                ("db/package.json", "sessions"),
                ("db/tools/package.json", "accounts"),
                ("other/package.json", "accounts"),
            ],
        )
        edges = sorted(
            (r.type, r.target_match["qualified_name"])
            for r in output.relationships
            if r.type in ("MAPS_TO", "READS", "WRITES")
        )
        self.assertEqual(
            edges,
            [
                ("MAPS_TO", "r::db/package.json::db-table::accounts"),
                ("READS", "r::db/go/go.mod::db-table::nothing"),
                ("READS", "r::db/package.json::db-table::accounts"),
                ("WRITES", "r::db/package.json::db-table::sessions"),
            ],
        )
        self.assertEqual(
            output.metadata.custom_metrics["tables_resolved_to_enclosing_declaration"],
            2,
        )

    def test_nested_users_of_an_undeclared_table_share_it(self):
        # No package declares the table (its migrations live elsewhere):
        # the nested user shares the enclosing user's table, marked as
        # having no known creator; a sibling keeps its own table, linked
        # to it as possibly the same table.
        files = {
            "svc/pyproject.toml": '[project]\nname = "svc"\n',
            "svc/api.py": (
                "import sqlite3\n\n"
                "def main():\n"
                '    running(sqlite3.connect("x"))\n\n'
                "def running(conn):\n"
                '    return conn.execute("SELECT id FROM jobs")\n'
            ),
            "svc/worker/pyproject.toml": '[project]\nname = "worker"\n',
            "svc/worker/run.py": (
                "import sqlite3\n\n"
                "def main():\n"
                '    finish(sqlite3.connect("x"))\n\n'
                "def finish(conn):\n"
                '    conn.execute("UPDATE jobs SET done = 1")\n'
            ),
            "other/pyproject.toml": '[project]\nname = "other"\n',
            "other/run.py": (
                "import sqlite3\n\n"
                "def main():\n"
                '    finish(sqlite3.connect("x"))\n\n'
                "def finish(conn):\n"
                '    conn.execute("UPDATE jobs SET done = 1")\n'
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["python"])
            )
        tables = sorted(
            (
                n.properties["scope"],
                n.properties["name"],
                n.properties.get("creator_unresolved", False),
            )
            for n in output.nodes
            if "DbTable" in n.labels
        )
        self.assertEqual(
            tables,
            [
                ("?", "jobs", True),
                ("other/pyproject.toml", "jobs", False),
                ("svc/pyproject.toml", "jobs", True),
            ],
        )
        # Nothing tells the two databases apart: each table may be the
        # shared one, with name_matched evidence.
        self.assertEqual(
            sorted(
                (
                    r.source_match["qualified_name"],
                    r.target_match["qualified_name"],
                    r.properties["evidence_type"],
                )
                for r in output.relationships
                if r.type == "POSSIBLY_SHARED"
            ),
            [
                (
                    "r::?::db-table::jobs",
                    "r::other/pyproject.toml::db-table::jobs",
                    "name_matched",
                ),
                (
                    "r::?::db-table::jobs",
                    "r::svc/pyproject.toml::db-table::jobs",
                    "name_matched",
                ),
                (
                    "r::other/pyproject.toml::db-table::jobs",
                    "r::?::db-table::jobs",
                    "name_matched",
                ),
                (
                    "r::svc/pyproject.toml::db-table::jobs",
                    "r::?::db-table::jobs",
                    "name_matched",
                ),
            ],
        )
        metrics = output.metadata.custom_metrics
        self.assertEqual(
            (
                metrics["tables_resolved_to_enclosing_declaration"],
                metrics["tables_merged_without_declaration"],
                metrics["tables_possibly_shared"],
            ),
            (0, 1, 1),
        )

    def test_users_beside_the_one_declaring_package_may_share_its_table(self):
        # A schema package beside the services creates the table. Nothing
        # proves the services connect to its database, so each keeps its
        # own table, linked to the creator's as possibly the same table.
        use = (
            "import sqlite3\n\n"
            "def main():\n"
            '    run(sqlite3.connect("x"))\n\n'
            "def run(conn):\n"
            '    conn.execute("UPDATE orders SET paid = 1")\n'
        )
        files = {
            "schema/pyproject.toml": '[project]\nname = "schema"\n',
            "schema/orders.sql": "CREATE TABLE orders (id int, paid int);\n",
            "api/pyproject.toml": '[project]\nname = "api"\n',
            "api/run.py": use,
            "billing/pyproject.toml": '[project]\nname = "billing"\n',
            "billing/run.py": use,
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["python"])
            )
        shared = sorted(
            r.target_match["qualified_name"]
            for r in output.relationships
            if r.type == "POSSIBLY_SHARED"
            and r.source_match["qualified_name"] == "r::?::db-table::orders"
        )
        self.assertEqual(
            shared,
            [
                "r::api/pyproject.toml::db-table::orders",
                "r::billing/pyproject.toml::db-table::orders",
                "r::schema/pyproject.toml::db-table::orders",
            ],
        )
        (node,) = [
            n
            for n in output.nodes
            if n.properties.get("qualified_name") == "r::?::db-table::orders"
        ]
        self.assertFalse(node.properties["creator_unresolved"])


GO_TYPED = {
    "go.mod": "module example.com/shop\n\ngo 1.22\n\nrequire gorm.io/gorm v1.25.12\n",
    "store/db.go": """package store

import (
\t"context"
\t"database/sql"
)

// DBTX is the interface sqlc writes: its methods return database/sql types.
type DBTX interface {
\tExecContext(context.Context, string, ...interface{}) (sql.Result, error)
\tQueryRowContext(context.Context, string, ...interface{}) *sql.Row
}

type Queries struct{ db DBTX }

// DB embeds *sql.DB: its Exec is database/sql's.
type DB struct{ *sql.DB }
""",
    "store/queries.go": """package store

import "context"

const getAccount = `-- name: GetAccount :one
SELECT id FROM accounts WHERE id = $1`

func (q *Queries) GetAccount(ctx context.Context, id int) {
\tq.db.QueryRowContext(ctx, getAccount, id)
}

func (q *Queries) Archive(ctx context.Context, table string) {
\tquery := "INSERT INTO archive SELECT * FROM " + table
\tq.db.ExecContext(ctx, query)
}

func (q *Queries) Twice(ctx context.Context, late bool) {
\tquery := "DELETE FROM sessions"
\tif late {
\t\tquery = "DELETE FROM audit"
\t}
\tq.db.ExecContext(ctx, query)
}

func Purge(db *DB) { db.Exec("DELETE FROM tokens") }
""",
    "store/models.go": """package store

const usersTable = "users"

type User struct{ ID int }

func (User) TableName() string { return usersTable }
""",
    "store/built.go": """package store

import "strings"

// Queries built in steps: reassigned, appended to, joined over branches.
func (q *Queries) Steps(where []string, limit bool) {
\tquery := "SELECT count(*) FROM categories"
\tq.db.QueryRowContext(nil, query)
\tquery = "UPDATE feeds SET category_id = 1"
\tq.db.ExecContext(nil, query)
\tjobs := `SELECT id FROM jobs`
\tif len(where) > 0 {
\t\tjobs += " WHERE " + strings.Join(where, " AND ")
\t}
\tjobs += " ORDER BY id"
\tif limit {
\t\tjobs += " LIMIT 10"
\t}
\tq.db.QueryRowContext(nil, jobs)
\tvar loop string
\tfor _, w := range where {
\t\tloop = "DELETE FROM " + w
\t}
\tq.db.ExecContext(nil, loop)
}
""",
    "store/migrations.go": """package store

import "database/sql"

// Calls in func literals of a package variable are read too.
var migrations = []func(tx *sql.Tx) error{
\tfunc(tx *sql.Tx) error {
\t\tquery := "INSERT INTO schema_version VALUES (1)"
\t\t_, err := tx.Exec(query)
\t\treturn err
\t},
}
""",
    "web/search.go": """package web

import "net/url"

// Not SQL: url.Values.Get and a Get of the code's own type.
type Cache struct{}

func (Cache) Get(key string) string { return key }

func Lookup(values url.Values, c Cache) {
\tvalues.Get("select from the list")
\tc.Get("SELECT * FROM cached")
}
""",
}


@unittest.skipUnless(GO and shutil.which("go"), "Install the go grammar and Go")
class GoTypeFactsTests(unittest.TestCase):
    """What the Go type checker (go/types) adds to the tree-sitter rules."""

    def analyze(self, files):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            return asyncio.run(
                DataContractTool(directory).analyze("r", languages=["go"])
            )

    def test_typed_calls_constants_and_table_names(self):
        output = self.analyze(GO_TYPED)
        self.assertEqual(
            go_edges(output),
            [
                ("MAPS_TO", "User", "users", "gorm-table-name-types"),
                # Whole SQL text whoever runs it: a method of the code's own
                # type, and a package constant (no declaration here, so its
                # file) that a typed call also runs.
                ("READS", "Lookup", "cached", "sql-text"),
                ("READS", "Queries.GetAccount", "accounts", "go-sql-types"),
                ("READS", "Queries.Steps", "categories", "go-sql-types"),
                ("READS", "Queries.Steps", "jobs", "go-sql-types"),
                ("READS", "store/queries.go", "accounts", "sql-text"),
                ("WRITES", "Purge", "tokens", "go-sql-types"),
                ("WRITES", "Queries.Archive", "archive", "go-sql-types"),
                ("WRITES", "Queries.Steps", "feeds", "go-sql-types"),
                # Either table, by the path taken.
                ("WRITES", "Queries.Twice", "audit", "go-sql-types"),
                ("WRITES", "Queries.Twice", "sessions", "go-sql-types"),
                ("WRITES", "store/migrations.go", "schema_version", "go-sql-types"),
            ],
        )
        metrics = output.metadata.custom_metrics
        self.assertEqual(
            metrics["sql_text_anywhere"], {"linked": 2, "linked_already": 8}
        )
        # The loop's query is assigned in the loop: not known. Two calls
        # may run text the code does not fix (on one path or all), which
        # the token reader reads.
        self.assertEqual(
            metrics["sql_text"],
            {
                "statements": 8,
                "not_fixed": 0,
                "unknown_entity": 0,
                "sqlglot": 6,
                "tokens": 2,
                "tokens_not_parsed": 0,
                "builder": 0,
            },
        )
        self.assertEqual(metrics["go_type_facts"]["modules"], {"checked": 1})
        self.assertEqual(metrics["go_type_facts"]["files_checked"], 6)

    def test_query_builder_calls_name_their_tables(self):
        files = {
            **go_stub_files(),
            "app/go.mod": go_mod(
                "example.com/app",
                "github.com/Masterminds/squirrel",
                "github.com/doug-martin/goqu/v9",
            ),
            "app/store/store.go": """package store

import (
\tsq "github.com/Masterminds/squirrel"
\t"github.com/doug-martin/goqu/v9"
)

const postsTable = "public.posts"

func Posts() {
\tsq.Select("id").From(postsTable + " p").
\t\tJoin("users u ON u.id = p.user_id").
\t\tLeftJoin(`"tags" t ON t.post_id = p.id`)
}

func Save(table string) {
\tsq.Insert("audit").Columns("id")
\tsq.StatementBuilder.Insert("events")
\tsq.Update("posts").Set("title", "x")
\tsq.Delete("drafts")
\tsq.Delete("").From("sessions")
\tsq.Insert(table)
}

func Datasets(db *goqu.Database) {
\tgoqu.From("orders").Where()
\tdb.From("invoices")
\tdb.Insert("payments")
\tgoqu.Delete("carts")
}
""",
            # Not a query builder: the code's own From.
            "app/store/own.go": """package store

type Q struct{}

func (Q) From(table string) Q { return Q{} }

func Own() { Q{}.From("ignored") }
""",
        }
        output = self.analyze(files)
        self.assertEqual(
            go_edges(output),
            [
                ("READS", "Datasets", "invoices", "go-query-builder"),
                ("READS", "Datasets", "orders", "go-query-builder"),
                ("READS", "Posts", "posts", "go-query-builder"),
                ("READS", "Posts", "tags", "go-query-builder"),
                ("READS", "Posts", "users", "go-query-builder"),
                ("WRITES", "Datasets", "carts", "go-query-builder"),
                ("WRITES", "Datasets", "payments", "go-query-builder"),
                ("WRITES", "Save", "audit", "go-query-builder"),
                ("WRITES", "Save", "drafts", "go-query-builder"),
                ("WRITES", "Save", "events", "go-query-builder"),
                ("WRITES", "Save", "posts", "go-query-builder"),
                ("WRITES", "Save", "sessions", "go-query-builder"),
            ],
        )

    def test_a_fork_of_a_query_builder_names_its_tables(self):
        # A package with a query builder's API, under another path and
        # name, is one; a package named like a builder without its API is
        # not. A constant holding U+0085 (a line break to str.splitlines) on
        # the way.
        files = {
            **go_stub_files(),
            "app/go.mod": go_mod(
                "example.com/app",
                "github.com/acme/sqlbuild",
                "github.com/other/squirrel",
            ),
            "app/store/store.go": """package store

import (
\tsq "github.com/acme/sqlbuild"
\t"github.com/other/squirrel"
)

const marker = "id\\u0085"

func Posts() {
\tsq.Select(marker).From("posts p")
\tsq.Insert("audit").Columns("id")
\tsq.StatementBuilder.Select("id").From("tags")
}

func Birds() {
\tsquirrel.Select("oak").From("nests")
}
""",
        }
        output = self.analyze(files)
        self.assertEqual(
            go_edges(output),
            [
                ("READS", "Posts", "posts", "go-query-builder"),
                ("READS", "Posts", "tags", "go-query-builder"),
                ("WRITES", "Posts", "audit", "go-query-builder"),
            ],
        )

    def test_a_statement_builder_names_its_tables(self):
        # A library type whose Build gives the SQL text and its bind
        # arguments is a statement builder whatever its path: its clause
        # methods name tables (a join's option before the table is skipped).
        # A type with a From but no bind arguments is not one.
        files = {
            **go_stub_files(),
            "app/go.mod": go_mod(
                "example.com/app", "github.com/acme/stmt", "github.com/acme/textfmt"
            ),
            "app/store/store.go": """package store

import (
\t"github.com/acme/stmt"
\t"github.com/acme/textfmt"
)

func Posts() {
\tsb := stmt.NewSelectBuilder()
\tsb.Select("p.id").From("posts p")
\tsb.JoinWithOption(stmt.InnerJoin, "tags t", "t.post_id = p.id")
\tsb.Build()
}

func Save() {
\tstmt.NewInsertBuilder().InsertInto("audit")
\tstmt.NewUpdateBuilder().Update("posts")
\tstmt.DeleteFrom("drafts")
}

func Mail() {
\ttextfmt.New().From("alice")
}
""",
        }
        output = self.analyze(files)
        self.assertEqual(
            go_edges(output),
            [
                ("READS", "Posts", "posts", "go-query-builder"),
                ("READS", "Posts", "tags", "go-query-builder"),
                ("WRITES", "Save", "audit", "go-query-builder"),
                ("WRITES", "Save", "drafts", "go-query-builder"),
                ("WRITES", "Save", "posts", "go-query-builder"),
            ],
        )

    def test_a_statement_builder_names_its_columns(self):
        # A builder's calls on one builder are one statement, written out as
        # SQL for its columns. Where the built text runs through sqlx's
        # GetContext, the columns are read there and fill the destination's
        # fields by db tag (an embedded struct's too); where a module helper
        # runs it, the columns are linked at the builder. sqlx's package
        # function Get fills its destination the same way: the struct
        # argument nearest before the SQL, not the module's store first.
        files = {
            **go_stub_files(),
            "app/go.mod": go_mod(
                "example.com/app", "github.com/acme/stmt", "github.com/jmoiron/sqlx"
            ),
            "app/migrations/001_init.sql": (
                "CREATE TABLE posts (id int, title text, body text, draft bool);\n"
                "CREATE TABLE tags (post_id int, tag text);\n"
            ),
            "app/store/store.go": """package store

import (
\t"context"

\t"github.com/acme/stmt"
\t"github.com/jmoiron/sqlx"
)

type Base struct {
\tID int `db:"id"`
}

type Post struct {
\tBase
\tTitle  string `db:"title"`
\tBody   string
\tHidden string `db:"-"`
}

func Load(ctx context.Context, db *sqlx.DB) (Post, error) {
\tcolumns := []string{"p.id", "p.title", "p.body"}
\tsb := stmt.NewSelectBuilder()
\tsb.Select(columns...)
\tsb.From("posts p")
\tsb.Where("p.draft = false")
\tquery, args := sb.Build()
\tvar post Post
\terr := db.GetContext(ctx, &post, query, args...)
\treturn post, err
}

func Rename(db *sqlx.DB, title string) {
\tub := stmt.NewUpdateBuilder()
\tub.Update("posts")
\tub.Set(ub.Assign("title", title))
\tquery, args := ub.Build()
\trun(db, query, args)
}

func Tag(db *sqlx.DB, id int) {
\tib := stmt.NewInsertBuilder()
\tib.InsertInto("tags").Cols("post_id", "tag").Values(id, "new")
\tquery, args := ib.Build()
\trun(db, query, args)
}

func run(db *sqlx.DB, query string, args []interface{}) {
\tdb.Exec(query, args...)
}

type Store struct {
\t*sqlx.DB
}

type Summary struct {
\tID   int
\tBody string
}

func (s *Store) Find() (Summary, error) {
\tvar summary Summary
\terr := sqlx.Get(s, &summary, "SELECT id, body FROM posts LIMIT 1")
\treturn summary, err
}
""",
        }
        output = self.analyze(files)
        self.maxDiff = None
        self.assertEqual(
            sorted(
                (
                    r.type,
                    r.source_match["qualified_name"].split("::")[-2],
                    r.target_match["qualified_name"].split("::db-table::")[-1],
                    r.properties["rule_id"].split(".", 1)[1],
                )
                for r in output.relationships
                if r.type in ("READS_COLUMN", "WRITES_COLUMN", "MAPS_COLUMN")
            ),
            [
                ("MAPS_COLUMN", "Base", "posts::column::id", "go-named-row"),
                ("MAPS_COLUMN", "Post", "posts::column::body", "go-named-row"),
                ("MAPS_COLUMN", "Post", "posts::column::title", "go-named-row"),
                ("MAPS_COLUMN", "Summary", "posts::column::body", "go-named-row"),
                ("MAPS_COLUMN", "Summary", "posts::column::id", "go-named-row"),
                ("READS_COLUMN", "Load", "posts::column::body", "go-sql-types"),
                ("READS_COLUMN", "Load", "posts::column::draft", "go-sql-types"),
                ("READS_COLUMN", "Load", "posts::column::id", "go-sql-types"),
                ("READS_COLUMN", "Load", "posts::column::title", "go-sql-types"),
                ("READS_COLUMN", "Store.Find", "posts::column::body", "go-sql-types"),
                ("READS_COLUMN", "Store.Find", "posts::column::id", "go-sql-types"),
                ("WRITES_COLUMN", "Rename", "posts::column::title", "go-query-builder"),
                ("WRITES_COLUMN", "Tag", "tags::column::post_id", "go-query-builder"),
                ("WRITES_COLUMN", "Tag", "tags::column::tag", "go-query-builder"),
            ],
        )

    def test_a_builder_chain_names_its_columns_in_maps(self):
        # One chain is one statement: a map literal's constant keys are the
        # columns it compares or sets, and the text ToSql builds is the SQL
        # the call running it reads.
        files = {
            **go_stub_files(),
            "app/go.mod": go_mod("example.com/app", "github.com/Masterminds/squirrel"),
            "app/schema.sql": "CREATE TABLE accounts (id int, name text, tenant int);\n",
            "app/store/store.go": """package store

import (
\t"database/sql"

\tsq "github.com/Masterminds/squirrel"
)

func Accounts(db *sql.DB) {
\tq, args, _ := sq.Select("name").From("accounts").Where(sq.Eq{"tenant": 1}).ToSql()
\tdb.Query(q, args...)
}

func Rename(db *sql.DB) {
\tq, args, _ := sq.Update("accounts").
\t\tSetMap(map[string]interface{}{"name": "x"}).
\t\tWhere("id = ?", 1).
\t\tToSql()
\tdb.Exec(q, args...)
}
""",
        }
        output = self.analyze(files)
        self.assertEqual(
            sorted(
                (
                    r.type,
                    r.source_match["qualified_name"].split("::")[-2],
                    r.target_match["qualified_name"].split("::db-table::")[-1],
                    r.properties["rule_id"].split(".", 1)[1],
                )
                for r in output.relationships
                if r.type in ("READS_COLUMN", "WRITES_COLUMN")
            ),
            [
                ("READS_COLUMN", "Accounts", "accounts::column::name", "go-sql-types"),
                ("READS_COLUMN", "Accounts", "accounts::column::tenant", "go-sql-types"),
                ("READS_COLUMN", "Rename", "accounts::column::id", "go-sql-types"),
                ("WRITES_COLUMN", "Rename", "accounts::column::name", "go-sql-types"),
            ],
        )

    def test_a_prefixed_table_and_a_helper_column_list_name_columns(self):
        # A table named after a configured prefix reads its declared
        # columns once the table resolves, and a column list kept in a
        # helper (a function or method returning a []string literal) is
        # the statement's columns.
        files = {
            **go_stub_files(),
            "app/go.mod": go_mod("example.com/app", "github.com/Masterminds/squirrel"),
            "app/schema.sql": "CREATE TABLE accounts (id int, name text, tenant int);\n",
            "app/store/store.go": """package store

import (
\t"database/sql"

\tsq "github.com/Masterminds/squirrel"
)

type Store struct{ prefix string }

func (s *Store) columns() []string {
\treturn []string{"id", "name"}
}

func (s *Store) Accounts(db *sql.DB) {
\tq, args, _ := sq.Select(s.columns()...).From(s.prefix + "accounts").Where(sq.Eq{"tenant": 1}).ToSql()
\tdb.Query(q, args...)
}
""",
        }
        output = self.analyze(files)
        self.assertEqual(
            sorted(
                (r.type, r.target_match["qualified_name"].split("::db-table::")[-1])
                for r in output.relationships
                if r.type in ("READS_COLUMN", "WRITES_COLUMN")
            ),
            [
                ("READS_COLUMN", "accounts::column::id"),
                ("READS_COLUMN", "accounts::column::name"),
                ("READS_COLUMN", "accounts::column::tenant"),
            ],
        )

    def test_a_wrapper_passing_a_builder_its_table_names_it_at_each_call(
        self,
    ):
        # The module's wrapper of a builder method takes the table; each
        # call giving a constant names it there. A wrapper's own builder
        # call names nothing, nor does a call passing a value not fixed.
        files = {
            **go_stub_files(),
            "app/go.mod": go_mod("example.com/app", "github.com/Masterminds/squirrel"),
            "app/sqlb/sqlb.go": """package sqlb

import sq "github.com/Masterminds/squirrel"

func Insert(into string) sq.InsertBuilder {
\treturn sq.StatementBuilder.Insert(into)
}

func Delete(from string) sq.DeleteBuilder { return sq.Delete(from) }
""",
            "app/store/store.go": """package store

import "example.com/app/sqlb"

const notes = "notes"

func Save(other string) {
\tsqlb.Insert("audit").Columns("id")
\tsqlb.Delete(notes)
\tsqlb.Insert(other)
}
""",
        }
        output = self.analyze(files)
        self.assertEqual(
            go_edges(output),
            [
                ("WRITES", "Save", "audit", "go-query-builder"),
                ("WRITES", "Save", "notes", "go-query-builder"),
            ],
        )

    def test_tables_and_builders_held_elsewhere_name_their_tables(self):
        # A builder kept in a field and built in a constructor, a table
        # kept as goqu.T(name) in a variable or a field of a store's one
        # table literal, reached through a method's one result. A field
        # two literals give different tables names none.
        files = {
            **go_stub_files(),
            "app/go.mod": go_mod(
                "example.com/app",
                "github.com/Masterminds/squirrel",
                "github.com/doug-martin/goqu/v9",
            ),
            "app/store/posts.go": """package store

import sq "github.com/Masterminds/squirrel"

type PostStore struct {
\tpostsQuery sq.SelectBuilder
}

func NewPostStore() *PostStore {
\ts := &PostStore{}
\ts.postsQuery = sq.Select("id").From("posts")
\treturn s
}

func (s *PostStore) Get(id string) {
\tq := s.postsQuery.Where("id = ?", id)
\t_ = q
}
""",
            "app/store/media.go": """package store

import "github.com/doug-martin/goqu/v9"

var db = &goqu.Database{}

var tagsJoin = goqu.T("scenes_tags")

type table struct {
\ttable goqu.IdentifierExpression
}

var (
\tsceneTable = &table{table: goqu.T("scenes")}
\ttagTable   = &table{table: goqu.T("tags")}
)

type SceneStore struct{ mgr *table }

func NewSceneStore() *SceneStore { return &SceneStore{mgr: sceneTable} }

func (s *SceneStore) tbl() goqu.IdentifierExpression { return s.mgr.table }

func (s *SceneStore) Find() {
\tt := s.tbl()
\tdb.From(t.As("s")).LeftJoin(tagsJoin, nil)
}

func (t *table) find() {
\tdb.From(t.table)
}

func use() { _ = tagTable }
""",
        }
        output = self.analyze(files)
        self.assertEqual(
            go_edges(output),
            [
                ("READS", "NewPostStore", "posts", "go-query-builder"),
                ("READS", "PostStore.Get", "posts", "go-query-builder"),
                ("READS", "SceneStore.Find", "scenes", "go-query-builder"),
                ("READS", "SceneStore.Find", "scenes_tags", "go-query-builder"),
            ],
        )

    def test_same_calls_unchecked(self):
        # In files go/types did not check no SQL call is read (the files
        # that run SQL do not import a SQL package, and the TableName is a
        # constant), but each whole SQL text is, from its declaration.
        def unchecked(root, files, modules):
            return GoFacts(uncovered=dict.fromkeys(files, "not_checked"))

        with mock.patch(
            "deepthought.analysis.adapters.languages.go.facts.collect",
            side_effect=unchecked,
        ):
            output = self.analyze(GO_TYPED)
        self.assertEqual(
            go_edges(output),
            [
                ("READS", "Lookup", "cached", "sql-text"),
                ("READS", "Queries.Steps", "categories", "sql-text"),
                ("READS", "Queries.Steps", "jobs", "sql-text"),
                ("READS", "store/queries.go", "accounts", "sql-text"),
                ("WRITES", "Purge", "tokens", "sql-text"),
                ("WRITES", "Queries.Archive", "archive", "sql-text"),
                ("WRITES", "Queries.Steps", "feeds", "sql-text"),
                ("WRITES", "Queries.Twice", "audit", "sql-text"),
                ("WRITES", "Queries.Twice", "sessions", "sql-text"),
                ("WRITES", "store/migrations.go", "schema_version", "sql-text"),
            ],
        )

    def test_untyped_calls_fall_back_to_tree_sitter(self):
        files = {
            "go.mod": "module example.com/shop\n\ngo 1.22\n",
            "store/store.go": """package store

import (
\t"database/sql"

\t"example.com/missing/dep"
)

func Load(db *sql.DB, other dep.Conn) {
\tdb.Query("SELECT id FROM accounts")
\tother.Query("SELECT id FROM orders")
}
""",
        }
        output = self.analyze(files)
        self.assertEqual(
            go_edges(output),
            [
                ("READS", "Load", "accounts", "go-sql-types"),
                ("READS", "Load", "orders", "go-sql"),
            ],
        )
        self.assertEqual(
            output.metadata.custom_metrics["go_type_facts"]["files_partly_checked"], 1
        )

    def test_schema_statements_go_code_runs_build_tables(self):
        # A migration list written in code: the CREATE TABLE and ALTER TABLE
        # texts its calls run are replayed in the order they are written,
        # so a query's columns resolve against the result.
        files = {
            "go.mod": "module example.com/shop\n\ngo 1.22\n",
            "store/migrations.go": """package store

import "database/sql"

func Migrate(db *sql.DB) {
\tdb.Exec(`CREATE TABLE accounts (
\t\tid INT PRIMARY KEY,
\t\tname TEXT
\t)`)
\tdb.Exec("ALTER TABLE accounts ADD COLUMN tenant INT")
\tdb.Exec("CREATE TABLE scratch (id INT)")
\tdb.Exec("DROP TABLE scratch")
}
""",
            "store/store.go": """package store

import "database/sql"

func Load(db *sql.DB) {
\tdb.Query("SELECT name, tenant FROM accounts")
}
""",
        }
        output = self.analyze(files)
        self.assertEqual(
            sorted(
                (
                    r.type,
                    r.source_match["qualified_name"].split("::")[-2],
                    r.target_match["qualified_name"].split("::db-table::")[-1],
                    r.properties.get("line"),
                )
                for r in output.relationships
                if r.type == "READS_COLUMN"
                or (
                    r.type == "DECLARES"
                    and "::column::" in r.target_match["qualified_name"]
                )
            ),
            [
                ("DECLARES", "store/migrations.go", "accounts::column::id", 7),
                ("DECLARES", "store/migrations.go", "accounts::column::name", 8),
                ("DECLARES", "store/migrations.go", "accounts::column::tenant", 10),
                ("READS_COLUMN", "Load", "accounts::column::name", 6),
                ("READS_COLUMN", "Load", "accounts::column::tenant", 6),
            ],
        )

    def test_foreign_keys_of_schema_statements_go_code_runs(self):
        # Keys in the texts a migration list runs, replayed with the DROP
        # statements after them; a column renamed without the COLUMN
        # keyword (PostgreSQL) is no table rename.
        files = {
            "go.mod": "module example.com/shop\n\ngo 1.22\n",
            "store/migrations.go": """package store

import "database/sql"

func Migrate(db *sql.DB) {
\tdb.Exec("CREATE TABLE users (id INT PRIMARY KEY, nick TEXT)")
\tdb.Exec(`CREATE TABLE feeds (
\t\tid INT PRIMARY KEY,
\t\tuser_id INT REFERENCES users (id) ON DELETE CASCADE
\t)`)
\tdb.Exec("CREATE TABLE scratch (id INT, feed_id INT REFERENCES feeds (id))")
\tdb.Exec("DROP TABLE scratch")
\tdb.Exec("ALTER TABLE users RENAME nick TO handle")
}
""",
        }
        output = self.analyze(files)
        self.assertEqual(
            [
                (
                    r.source_match["qualified_name"].split("::db-table::")[-1],
                    r.target_match["qualified_name"].split("::db-table::")[-1],
                    r.properties["columns"],
                    r.properties.get("on_delete"),
                    r.properties["line"],
                    r.properties["rule_id"],
                )
                for r in output.relationships
                if r.type == "REFERENCES_TABLE"
            ],
            [
                (
                    "feeds",
                    "users",
                    ["user_id"],
                    "CASCADE",
                    9,
                    "data-contracts.code-foreign-key",
                )
            ],
        )
        self.assertEqual(
            sorted(
                n.properties["name"] for n in output.nodes if "DbColumn" in n.labels
            ),
            ["feeds.id", "feeds.user_id", "users.handle", "users.id"],
        )

    def test_calls_through_a_module_interface_over_sqlx(self):
        # The module's own interface, which sqlx's DB satisfies: a call
        # through it runs SQL. One no SQL package type satisfies is not a
        # SQL call (its text is still SQL written anywhere: sql-text).
        files = {
            **go_stub_files(),
            "app/go.mod": go_mod("example.com/app", "github.com/jmoiron/sqlx"),
            "app/store/store.go": """package store

import (
\t"context"

\t"github.com/jmoiron/sqlx"
)

type getter interface {
\tGetContext(ctx context.Context, dest interface{}, query string, args ...interface{}) error
}

type cache interface {
\tGetContext(ctx context.Context, dest interface{}, key string, args ...interface{}) error
\tFlush()
}

var _ getter = (*sqlx.DB)(nil)

func Load(ctx context.Context, db getter, c cache) {
\tvar n int
\tdb.GetContext(ctx, &n, "SELECT count(*) FROM hours")
\tc.GetContext(ctx, &n, "SELECT count(*) FROM cached")
}
""",
        }
        output = self.analyze(files)
        self.assertEqual(
            go_edges(output),
            [
                ("READS", "Load", "cached", "sql-text"),
                ("READS", "Load", "hours", "go-sql-types"),
            ],
        )

    def test_sprintf_built_sql(self):
        # fmt.Sprintf of a known format gives the SQL: each verb takes its
        # argument's text (a constant's printed value), an argument not
        # known leaves text the code does not fix.
        files = {
            "go.mod": "module example.com/shop\n\ngo 1.22\n",
            "store/store.go": """package store

import (
\t"database/sql"
\t"fmt"
)

const usersTable = "users"
const limit = 10

func Load(db *sql.DB, column string) {
\tq := fmt.Sprintf("SELECT id FROM %s ul JOIN %s o ON o.user_id = ul.id LIMIT %d", usersTable, "orders", limit)
\tdb.Query(q)
\tdb.Query(fmt.Sprintf("DELETE FROM %q WHERE %s = 1", "sessions", column))
}
""",
        }
        output = self.analyze(files)
        self.assertEqual(
            go_edges(output),
            [
                ("READS", "Load", "orders", "go-sql-types"),
                ("READS", "Load", "users", "go-sql-types"),
                ("WRITES", "Load", "sessions", "go-sql-types"),
            ],
        )

    def test_generated_files_with_line_directives(self):
        # A //line directive names a template's lines (no column, another
        # file): facts keep the positions of the Go file read.
        files = {
            "go.mod": "module example.com/shop\n\ngo 1.22\n",
            "views/page.tmpl.go": """package views

import "database/sql"

//line views/page.tmpl:3
func Render(db *sql.DB) {
//line views/page.tmpl:8
\tdb.Query("SELECT id FROM accounts")
}
""",
        }
        output = self.analyze(files)
        self.assertEqual(
            go_edges(output), [("READS", "Render", "accounts", "go-sql-types")]
        )

    def test_files_outside_a_module(self):
        # A GOPATH-era package: checked as a module of its own.
        files = {
            "cmd/load/main.go": """package main

import "database/sql"

func Load(db *sql.DB) {
\tdb.Query("SELECT id FROM accounts")
}
""",
        }
        output = self.analyze(files)
        self.assertEqual(
            go_edges(output), [("READS", "Load", "accounts", "go-sql-types")]
        )
        self.assertFalse(
            output.metadata.custom_metrics["go_type_facts"].get("files_not_checked")
        )

    def test_gopath_packages_record_what_they_resolved(self):
        # The package imports a module served by a local module proxy; the
        # versions and go.sum the check resolved are kept on the facts.
        with tempfile.TemporaryDirectory() as proxy:
            _module_proxy(
                proxy,
                "example.com/dbx",
                "v1.2.0",
                {"dbx.go": 'package dbx\n\nconst Table = "accounts"\n'},
            )
            environment = {
                "GOPROXY": Path(proxy).as_uri(),
                "GOSUMDB": "off",
                "GOFLAGS": "",
            }
            files = {
                "cmd/load/main.go": """package main

import (
\t"database/sql"

\t"example.com/dbx"
)

func Load(db *sql.DB) {
\tdb.Query("SELECT id FROM " + dbx.Table)
}
""",
            }
            with mock.patch.dict(os.environ, environment):
                output = self.analyze(files)
        packages = output.metadata.custom_metrics["go_type_facts"]["gopath_packages"]
        self.assertEqual(list(packages), ["cmd/load"])
        self.assertEqual(packages["cmd/load"]["status"], "gopath_latest")
        self.assertEqual(packages["cmd/load"]["modules"], {"example.com/dbx": "v1.2.0"})
        self.assertRegex(packages["cmd/load"]["go_sum_sha256"], "^[0-9a-f]{64}$")


def _module_proxy(directory, path, version, sources):
    """A GOPROXY=file:// directory serving one module version."""
    import json
    import zipfile

    base = Path(directory) / path / "@v"
    base.mkdir(parents=True)
    (base / "list").write_text(version + "\n", encoding="utf-8")
    (base / f"{version}.info").write_text(
        json.dumps({"Version": version, "Time": "2020-01-01T00:00:00Z"}),
        encoding="utf-8",
    )
    mod = f"module {path}\n\ngo 1.16\n"
    (base / f"{version}.mod").write_text(mod, encoding="utf-8")
    with zipfile.ZipFile(base / f"{version}.zip", "w") as archive:
        archive.writestr(f"{path}@{version}/go.mod", mod)
        for name, text in sources.items():
            archive.writestr(f"{path}@{version}/{name}", text)


class GoToolchainTests(unittest.TestCase):
    def test_wanted_toolchain(self):
        from deepthought.analysis.adapters.languages.go.facts import wanted_toolchain

        for text, wanted in (
            ("module m\n\ngo 1.26.0\n", "go1.26.0"),
            ("module m\n\ngo 1.22\n", "go1.22.0"),
            ("module m\n\ngo 1.20\n", "go1.20"),
            ("module m\n\ngo 1.24\n\ntoolchain go1.26.10\n", "go1.26.10"),
            ("module m\n", None),
        ):
            self.assertEqual(wanted_toolchain(text), wanted)

    def test_module_cache_toolchain_only_when_newer_and_present(self):
        from deepthought.analysis.adapters.languages.go.facts import module_toolchain

        with tempfile.TemporaryDirectory() as cache:
            info = {
                "GOVERSION": "go1.24.7",
                "GOMODCACHE": cache,
                "GOOS": "linux",
                "GOARCH": "amd64",
            }
            newer = "module m\n\ngo 1.26.10\n"
            self.assertEqual(module_toolchain("go", info, newer), "go")
            path = (
                Path(cache) / "golang.org/toolchain@v0.0.1-go1.26.10.linux-amd64/bin/go"
            )
            path.parent.mkdir(parents=True)
            path.write_text("")
            self.assertEqual(module_toolchain("go", info, newer), str(path))
            older = "module m\n\ngo 1.22\n"
            self.assertEqual(module_toolchain("go", info, older), "go")

    def test_declared_toolchain_older_or_newer_when_present(self):
        from deepthought.analysis.adapters.languages.go.facts import declared_toolchain

        with tempfile.TemporaryDirectory() as cache:
            info = {
                "GOVERSION": "go1.27.3",
                "GOMODCACHE": cache,
                "GOOS": "linux",
                "GOARCH": "amd64",
            }
            older = "module m\n\ngo 1.26.4\n"
            # Not in the module cache: the installed Go.
            self.assertEqual(declared_toolchain("go", info, older), "go")
            path = (
                Path(cache) / "golang.org/toolchain@v0.0.1-go1.26.4.linux-amd64/bin/go"
            )
            path.parent.mkdir(parents=True)
            path.write_text("")
            self.assertEqual(declared_toolchain("go", info, older), str(path))
            self.assertEqual(
                declared_toolchain("go", info, "module m\n\ngo 1.27.3\n"), "go"
            )
            self.assertEqual(declared_toolchain("go", info, "module m\n"), "go")

    def test_installed_go_experiment_build_and_unreadable_version(self):
        from deepthought.analysis.adapters.languages.go.facts import (
            GoVersionUnreadable,
            installed_version,
            module_toolchain,
        )

        self.assertEqual(installed_version("go1.27.4-X:nodwarf5"), (1, 27, 4))
        self.assertEqual(installed_version("go1.27.4 X:nodwarf5"), (1, 27, 4))
        self.assertEqual(installed_version("go1.26"), (1, 26, 0))
        info = {
            "GOVERSION": "go1.27.4-X:nodwarf5",
            "GOMODCACHE": "/nonexistent",
            "GOOS": "linux",
            "GOARCH": "amd64",
        }
        self.assertEqual(module_toolchain("go", info, "module m\n\ngo 1.26\n"), "go")
        for name in ("devel go1.28-abc123", "", None):
            with self.assertRaisesRegex(GoVersionUnreadable, "GOVERSION"):
                installed_version(name)
        info["GOVERSION"] = "devel go1.28-abc123"
        with self.assertRaises(GoVersionUnreadable):
            module_toolchain("go", info, "module m\n\ngo 1.26\n")


SHARED_COMPOSE_DATABASE = {
    "docker-compose.yml": """\
services:
  pg:
    image: postgres:16-alpine
  api:
    build: .
    environment:
      DATABASE_URL: postgres://app:secret@pg:5432/shop
  checker:
    build: ./checker
    environment:
      - DB_URL=postgresql://pg/shop
  legacy:
    build: ./legacy
    environment:
      - DB_URL=postgres://pg/archive
  web:
    build: ./web
    environment:
      - API_URL=http://api:3000
  cache:
    build: ./cache
    environment:
      - DB_URL=${DB_URL}
""",
    "package.json": "{}",
    "db/package.json": '{"name": "db"}',
    "db/schema.sql": "CREATE TABLE monitor (id int);\n",
    "checker/go.mod": "module example.com/checker\n",
    "legacy/go.mod": "module example.com/legacy\n",
    "web/go.mod": "module example.com/web\n",
    "cache/go.mod": "module example.com/cache\n",
}
for _service in ("checker", "legacy", "web", "cache"):
    SHARED_COMPOSE_DATABASE[f"{_service}/store.go"] = f"""package store

import "database/sql"

func {_service.capitalize()}(db *sql.DB) {{
\tdb.Query("SELECT id FROM monitor")
}}
"""


class ComposeDatabaseTests(unittest.TestCase):
    @needs_deploy_tools
    def test_services_naming_one_compose_database_share_its_tables(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, SHARED_COMPOSE_DATABASE)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["go"])
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[1],
                r.target_match["qualified_name"],
            )
            for r in output.relationships
            if r.type not in ("CONTAINS", "POSSIBLY_SHARED")
            and "DbColumn" not in r.target_labels
        )
        # checker names the api's database: one monitor table. legacy names
        # another database of the same server; web names no database and
        # cache's URL is interpolated, so both keep their package, linked
        # as possibly the shop database's table.
        self.assertEqual(
            edges,
            [
                (
                    "DECLARES",
                    "db/schema.sql",
                    "r::compose:.#pg/shop::db-table::monitor",
                ),
                ("READS", "cache/store.go", "r::cache/go.mod::db-table::monitor"),
                (
                    "READS",
                    "checker/store.go",
                    "r::compose:.#pg/shop::db-table::monitor",
                ),
                (
                    "READS",
                    "legacy/store.go",
                    "r::compose:.#pg/archive::db-table::monitor",
                ),
                ("READS", "web/store.go", "r::web/go.mod::db-table::monitor"),
            ],
        )
        self.assertEqual(
            sorted(
                r.target_match["qualified_name"]
                for r in output.relationships
                if r.type == "POSSIBLY_SHARED"
                and r.source_match["qualified_name"] == "r::?::db-table::monitor"
            ),
            [
                "r::cache/go.mod::db-table::monitor",
                "r::compose:.#pg/shop::db-table::monitor",
                "r::web/go.mod::db-table::monitor",
            ],
        )


INIT_SCRIPT_DATABASE = {
    "docker-compose.yml": """\
services:
  db:
    image: postgres:16-alpine
    volumes:
      - ./schema:/docker-entrypoint-initdb.d
  svc:
    build: ./svc
    environment:
      DATABASE_URL: postgres://app:secret@db:5432/app
""",
    "schema/init.sql": "CREATE TABLE monitor (id int);\n",
    "svc/go.mod": "module example.com/svc\n",
    "svc/store.go": """package store

import "database/sql"

func Load(db *sql.DB) {
\tdb.Query("SELECT id FROM monitor")
}
""",
}


class InitScriptTests(unittest.TestCase):
    def tables(self, files):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["go"])
            )
        return sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[1],
                r.target_match["qualified_name"],
            )
            for r in output.relationships
            if r.type in ("DECLARES", "READS", "POSSIBLY_SHARED")
            and "::column::" not in r.target_match["qualified_name"]
        )

    @needs_deploy_tools
    def test_a_mounted_init_script_creates_the_databases_tables(self):
        self.assertEqual(
            self.tables(INIT_SCRIPT_DATABASE),
            [
                (
                    "DECLARES",
                    "schema/init.sql",
                    "r::compose:.#db/app::db-table::monitor",
                ),
                ("READS", "svc/store.go", "r::compose:.#db/app::db-table::monitor"),
            ],
        )

    @needs_deploy_tools
    def test_an_unmounted_schema_is_possibly_the_named_databases(self):
        files = dict(INIT_SCRIPT_DATABASE)
        files["docker-compose.yml"] = files["docker-compose.yml"].replace(
            "    volumes:\n      - ./schema:/docker-entrypoint-initdb.d\n", ""
        )
        found = self.tables(files)
        self.assertIn(("DECLARES", "schema/init.sql", "r::.::db-table::monitor"), found)
        self.assertIn(
            ("READS", "svc/store.go", "r::compose:.#db/app::db-table::monitor"), found
        )
        self.assertEqual(
            sorted(t for k, s, t in found if k == "POSSIBLY_SHARED" and s == "?"),
            [
                "r::.::db-table::monitor",
                "r::compose:.#db/app::db-table::monitor",
            ],
        )


KNEX = {
    "package.json": '{"dependencies": {"knex": "3.1.0"}}',
    "migrations/001_init.js": """exports.up = async function (knex) {
  await knex.schema.createTable('users', (table) => { table.increments(); });
  await knex.schema.withSchema('app').createTable('Teams', () => {});
  await knex.schema.table('users', (table) => { table.string('bio'); });
  await knex.batchInsert('audit', []);
};
""",
    "src/store.ts": """import type { Knex } from 'knex';

export class Store {
  constructor(private readonly db: Knex) {}

  async find(id: string) {
    return this.db<Row>('users as u')
      .leftJoin('app.teams as t', 'u.team_id', 't.id')
      .where('u.id', id)
      .first();
  }

  async purge(tx: Knex | Knex.Transaction, opaque: unknown) {
    const trx = opaque as Knex.Transaction;
    await trx.insert({ id: 1 }).into('archive');
    const query = tx('sessions').where('expired', true);
    const rows = await query.clone().select('id');
    await query.del();
    return rows;
  }
}
""",
    "src/report.js": """async function report(db) {
  await db.knex.transaction(async (t) => {
    await t('teams').update({ active: false });
  });
  return db.knex
    .with('recent', db.knex('logins').select('*'))
    .select('*')
    .from('recent');
}
function other(x) {
  return x.select('id').from('not_knex');
}
""",
}


class KnexTests(unittest.TestCase):
    maxDiff = None

    def test_queries_and_created_tables(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, KNEX)
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["javascript", "typescript"]
                )
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[1],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["line"],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES", "DECLARES")
        )
        self.assertEqual(
            edges,
            [
                # The schema builder migration replays: users with the
                # columns its migrations add; Teams, with no columns, as named.
                ("DECLARES", "migrations/001_init.js", "bio", 4, "knex-schema-column"),
                ("DECLARES", "migrations/001_init.js", "id", 2, "knex-schema-column"),
                ("DECLARES", "migrations/001_init.js", "teams", 3, "knex-create-table"),
                ("DECLARES", "migrations/001_init.js", "users", 2, "knex-schema-table"),
                ("READS", "src/report.js", "logins", 6, "knex-query"),
                ("READS", "src/store.ts", "sessions", 16, "knex-query"),
                ("READS", "src/store.ts", "teams", 8, "knex-query"),
                ("READS", "src/store.ts", "users", 7, "knex-query"),
                ("WRITES", "migrations/001_init.js", "audit", 5, "knex-query"),
                ("WRITES", "src/report.js", "teams", 3, "knex-query"),
                ("WRITES", "src/store.ts", "archive", 15, "knex-query"),
                ("WRITES", "src/store.ts", "sessions", 16, "knex-query"),
            ],
        )
        self.assertEqual(
            output.metadata.custom_metrics["knex"],
            {
                "queries": 7,
                "created": 2,
                "columns_read": 0,
                "objection_models": 0,
                "objection_queries": 0,
            },
        )

    def test_constant_tables_and_knex_type_aliases(self):
        files = {
            "package.json": '{"dependencies": {"knex": "3"}}',
            "src/tables.ts": (
                "export const TASKS = 'tasks';\n"
                "export const TWICE = 'a';\n"
                "export const TWICE = 'b';\n"
                "export let LOOSE = 'loose';\n"
            ),
            "src/repo.ts": (
                "import { type Knex } from 'knex';\n"
                "import { TASKS, TWICE, LOOSE } from './tables';\n"
                "const RUNS = 'runs';\n"
                "type Connection = Knex | Knex.Transaction;\n"
                "export async function list(db: Connection) {\n"
                "  await db(TASKS).select();\n"  # 6: imported constant
                "  await db(RUNS).insert({});\n"  # 7: the file's constant
                "  await db(TWICE).select();\n"  # 8: declared twice
                "  await db(LOOSE).select();\n"  # 9: not a const
                "}\n"
                "export async function shadow(db: Knex, RUNS: string) {\n"
                "  await db(RUNS).select();\n"  # 12: a parameter, not the const
                "}\n"
                "export async function sub(query: Knex.QueryBuilder) {\n"
                "  await query.from('steps');\n"  # 15: a typed query builder
                "}\n"
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["typescript"])
            )
        edges = sorted(
            (
                r.type,
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["line"],
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES")
        )
        self.assertEqual(
            edges,
            [
                ("READS", "steps", 15),
                ("READS", "tasks", 6),
                ("WRITES", "runs", 7),
            ],
        )

    def test_enum_tables_through_a_barrel_and_either_connection(self):
        files = {
            "package.json": '{"dependencies": {"knex": "3"}}',
            "src/db/models.ts": (
                "export enum TableName {\n"
                '  Session = "sessions",\n'
                '  Account = "accounts",\n'
                "  Count = 3,\n"
                "}\n"
            ),
            "src/db/index.ts": 'export * from "./models";\n',
            "src/dal.ts": (
                "import { Knex } from 'knex';\n"
                "import { TableName } from './db';\n"
                "export async function end(db: Knex, id: string, tx?: Knex) {\n"
                "  await (tx || db)(TableName.Session).where('id', id).update({ s: 1 });\n"
                "  await (tx ?? db)(TableName.Account).select();\n"
                "  await (tx || db)(TableName.Count).select();\n"  # not a string
                "}\n"
                "export async function other(db: Knex, TableName: any) {\n"
                "  await db(TableName.Session).select();\n"  # a parameter shadows it
                "}\n"
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["typescript"])
            )
        edges = sorted(
            (
                r.type,
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["line"],
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES")
        )
        self.assertEqual(edges, [("READS", "accounts", 5), ("WRITES", "sessions", 4)])

    def test_without_knex_nothing_is_read(self):
        files = {
            "package.json": "{}",
            "src/a.js": "async function f(knex) { await knex('users').del(); }\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["javascript"])
            )
        self.assertEqual(
            [r for r in output.relationships if r.type in ("READS", "WRITES")], []
        )


RAILS = {
    "db/schema.rb": """\
ActiveRecord::Schema[7.1].define(version: 2024_01_01_000000) do
  create_table "people", force: :cascade do |t|
    t.string "name"
  end
  create_table "legacy_orders" do |t|
  end
  create_table "admin_audit_entries" do |t|
  end
end
""",
    "app/models/application_record.rb": """\
class ApplicationRecord < ActiveRecord::Base
  primary_abstract_class
end
""",
    "app/models/person.rb": """\
class Person < ApplicationRecord
  def self.adults
    where("age >= 18")
  end
end
""",
    "app/models/employee.rb": "class Employee < Person\nend\n",
    "app/models/git_hub_user.rb": "class GitHubUser < ApplicationRecord\nend\n",
    "config/initializers/inflections.rb": """\
ActiveSupport::Inflector.inflections(:en) do |inflect|
  inflect.acronym "GitHub"
end
""",
    "app/models/order.rb": """\
class Order < ApplicationRecord
  self.table_name = "legacy_orders"

  class LineItem < ApplicationRecord
  end
end
""",
    "app/models/admin.rb": """\
module Admin
  def self.table_name_prefix
    "admin_"
  end
end
""",
    "app/models/admin/audit_entry.rb": """\
module Admin
  class AuditEntry < ApplicationRecord
  end
end
""",
    "app/models/dynamic.rb": """\
class Dynamic < ApplicationRecord
  self.table_name = ENV["TABLE"]
end
""",
    "app/services/payroll.rb": """\
class Payroll
  def run
    Employee.where(active: true).pluck(:id)
    Order.create!(total: 1)
    Order::LineItem.delete_all
    Admin::AuditEntry.insert_all([])
    Payroll.find(1)
  end
end

# Module.nesting is [Admin::Report]: AuditEntry is not Admin::AuditEntry.
class Admin::Report
  def run
    AuditEntry.count
  end
end
""",
}


class SourceLimitTests(unittest.TestCase):
    def test_file_limit_is_reported_and_can_be_raised(self):
        files = {
            f"app/models/m{i}.rb": f"class M{i} < ActiveRecord::Base\nend\n"
            for i in range(3)
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            capped = asyncio.run(
                DataContractTool(directory, max_files=2).analyze(
                    "r", languages=["ruby"]
                )
            )
            full = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["ruby"])
            )
        metrics = capped.metadata.custom_metrics
        self.assertEqual(metrics["analysis_status"], "partial")
        self.assertEqual(metrics["source_limits"], ["file_count_limit"])
        self.assertEqual(metrics["active_record_models"], 2)
        self.assertTrue(
            any("max_files=2" in w for w in capped.metadata.warnings),
            capped.metadata.warnings,
        )
        self.assertEqual(full.metadata.custom_metrics["source_limits"], [])
        self.assertEqual(full.metadata.custom_metrics["active_record_models"], 3)


class RailsTests(unittest.TestCase):
    def test_inflector_matches_active_support(self):
        from deepthought.analysis.tools.data_contracts.tables import (
            rails_pluralize,
            rails_singularize,
            rails_table_name,
        )

        # Cases from Rails' inflector_test_cases.rb (activesupport 8.0.2).
        for singular, plural in (
            ("search", "searches"),
            ("person", "people"),
            ("half", "halves"),
            ("matrix", "matrices"),
            ("analysis", "analyses"),
            ("database", "databases"),
            ("status", "statuses"),
            ("equipment", "equipment"),
            ("bus", "buses"),
            ("ox", "oxen"),
        ):
            self.assertEqual(rails_pluralize(singular), plural)
            self.assertEqual(rails_singularize(plural), singular)
        self.assertEqual(rails_table_name("PrimarySpokesman"), "primary_spokesmen")
        self.assertEqual(rails_table_name("Admin::HTTPLog"), "http_logs")

    def test_models_tables_and_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, RAILS)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["ruby"])
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type != "CONTAINS"
        )
        self.assertEqual(
            edges,
            [
                (
                    "DECLARES",
                    "db/schema.rb",
                    "admin_audit_entries",
                    "rails-schema-table",
                ),
                (
                    "DECLARES",
                    "db/schema.rb",
                    "legacy_orders",
                    "rails-schema-table",
                ),
                ("DECLARES", "db/schema.rb", "people", "rails-schema-table"),
                (
                    "MAPS_TO",
                    "Admin.AuditEntry",
                    "admin_audit_entries",
                    "active-record-default-table-name",
                ),
                ("MAPS_TO", "Employee", "people", "active-record-default-table-name"),
                (
                    "MAPS_TO",
                    "GitHubUser",
                    "github_users",
                    "active-record-default-table-name",
                ),
                ("MAPS_TO", "Order", "legacy_orders", "active-record-table-name"),
                (
                    "MAPS_TO",
                    "Order.LineItem",
                    "legacy_order_line_items",
                    "active-record-default-table-name",
                ),
                ("MAPS_TO", "Person", "people", "active-record-default-table-name"),
                ("READS", "Payroll.run", "people", "active-record-call"),
                ("WRITES", "Payroll.run", "admin_audit_entries", "active-record-call"),
                (
                    "WRITES",
                    "Payroll.run",
                    "legacy_order_line_items",
                    "active-record-call",
                ),
                ("WRITES", "Payroll.run", "legacy_orders", "active-record-call"),
            ],
        )
        metrics = output.metadata.custom_metrics
        self.assertEqual(metrics["active_record_models"], 6)
        self.assertEqual(metrics["active_record_unresolved"], 1)
        self.assertEqual(
            metrics["active_record_access_resolution"],
            {"linked": 4, "not_a_model": 2},
        )

    def test_application_naming_config_leaves_defaults_out(self):
        files = {
            **RAILS,
            "config/application.rb": (
                "module App\n  class Application < Rails::Application\n"
                '    config.active_record.table_name_prefix = "app_"\n  end\nend\n'
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["ruby"])
            )
        mapped = sorted(
            r.target_match["qualified_name"].rsplit("::", 1)[1]
            for r in output.relationships
            if r.type == "MAPS_TO"
        )
        self.assertEqual(mapped, ["legacy_orders"])

    def test_class_prefixes_vendored_code_and_call_shorthand(self):
        files = {
            "app/models/application_record.rb": (
                "class ApplicationRecord < ActiveRecord::Base\n"
                "  self.abstract_class = true\nend\n"
            ),
            "app/models/gdpr_delete_request.rb": (
                "class GDPRDeleteRequest < ApplicationRecord\n"
                '  def self.table_name_prefix\n    "users_"\n  end\nend\n'
            ),
            "app/models/users/setting.rb": (
                "module Users\n  class Setting < ApplicationRecord\n"
                '    self.table_name_prefix = "users_"\n  end\nend\n'
            ),
            "app/models/users/notification_setting.rb": (
                "module Users\n  class NotificationSetting < Users::Setting\n"
                "  end\nend\n"
            ),
            "app/models/users/base.rb": (
                "module Users\n  class Base < ApplicationRecord\n"
                "    self.abstract_class = true\n"
                '    self.table_name_prefix = "users_"\n  end\nend\n'
            ),
            "app/models/users/profile.rb": (
                "module Users\n  class Profile < Base\n  end\nend\n"
            ),
            "app/models/follow.rb": "class Follow < ApplicationRecord\nend\n",
            "vendor/cache/acts_as_follower/templates/model.rb": (
                "class Follow < ActiveRecord::Base\nend\n"
            ),
            "app/services/list.rb": (
                "class List\n  def call\n    step.(1)\n    Follow.where(a: 1)\n"
                "  end\nend\n"
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["ruby"])
            )
        mapped = sorted(
            (
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
            )
            for r in output.relationships
            if r.type == "MAPS_TO"
        )
        self.assertEqual(
            mapped,
            [
                ("Follow", "follows"),
                ("GDPRDeleteRequest", "users_gdpr_delete_requests"),
                ("Users.NotificationSetting", "users_settings"),
                ("Users.Profile", "users_profiles"),
                ("Users.Setting", "users_settings"),
            ],
        )
        reads = [r for r in output.relationships if r.type == "READS"]
        self.assertEqual(len(reads), 1)


GORM = {
    "go.mod": "module example.com/shop\n\ngo 1.22\n\nrequire gorm.io/gorm v1.25.12\n",
    "models/models.go": """\
package models

import "gorm.io/gorm"

type UserModel struct {
	gorm.Model
	Name string
}

type Address struct {
	ID uint
}

type Legacy struct {
	ID uint
}

func (Legacy) TableName() string { return "legacy_rows" }

type Plain struct {
	ID uint
}

func Migrate(db *gorm.DB) {
	db.AutoMigrate(&Address{})
}
""",
    "store/store.go": """\
package store

import "example.com/shop/models"

func Load(db DB, id uint) (models.UserModel, error) {
	var user models.UserModel
	err := db.First(&user, id).Error
	return user, err
}

func Rename(db DB, user *models.UserModel) {
	db.Model(user).Update("name", "x")
	db.Model(user).Association("Addresses").Find(&[]models.Address{})
}

func Save(db DB, value interface{}, rows []models.Legacy) {
	db.Save(value)
	db.Create(&models.Address{})
	db.Find(&rows)
	db.Delete(&models.Plain{})
}
""",
}


XORM = {
    "go.mod": "module example.com/notes\n\ngo 1.22\n\nrequire xorm.io/xorm v1.4.1\n",
    "models/models.go": """\
package models

type Note struct {
	ID    int64
	Title string
}

func (Note) TableName() string { return "notes" }

type Label struct {
	ID int64
}

func (*Label) TableName() string { return "labels" }
""",
    "store/store.go": """\
package store

import (
	"example.com/notes/models"
	"xorm.io/xorm"
)

func Load(s *xorm.Session, id int64) (*models.Note, error) {
	n := &models.Note{}
	_, err := s.Where("id = ?", id).Get(n)
	return n, err
}

func All(e *xorm.Engine) ([]*models.Label, error) {
	var labels []*models.Label
	return labels, e.Find(&labels)
}

func Save(s *xorm.Session, n *models.Note) error {
	_, err := s.Insert(n)
	if err != nil {
		return err
	}
	_, err = s.Where("id = ?", 1).Delete(&models.Label{})
	return err
}

func ByIDs(s *xorm.Session, ids []int64) (map[int64]*models.Note, error) {
	found := map[int64]*models.Note{}
	return found, s.In("id", ids).Find(&found)
}

func Other(s *xorm.Session, names []string) error {
	// A value xorm maps to no table of the repository.
	_, err := s.Insert(&names)
	return err
}
""",
}


GORM_COLUMNS = {
    "go.mod": "module example.com/shop\n\ngo 1.22\n\nrequire gorm.io/gorm v1.25.12\n",
    "models/models.go": """\
package models

import (
	"database/sql"
	"time"

	"gorm.io/gorm"
)

type Audit struct {
	CreatedBy string
	Note      string `gorm:"column:audit_note"`
}

type User struct {
	gorm.Model
	Name     string
	Email    sql.NullString `gorm:"column:mail"`
	Visits   int
	Seen     time.Time
	Secret   string `gorm:"-"`
	Audit    Audit  `gorm:"embedded;embeddedPrefix:a_"`
	Orders   []Order
	APIKey   string
	internal int
}

type Order struct {
	ID     uint
	UserID uint
	User   User
	Total  int
}

func Migrate(db *gorm.DB) {
	db.AutoMigrate(&User{}, &Order{})
}

type Tag struct {
	Label string
}

func (Order) TableName() string { return "orders" }
""",
    # A helper returning a chain with an aliased table and a join; the
    # chain continued on its result, two Where calls in one chain.
    "store/rows.go": """\
package store

import (
	"fmt"

	"example.com/shop/models"
	"gorm.io/gorm"
)

func orderRows(db *gorm.DB) *gorm.DB {
	return db.Table(fmt.Sprintf("%s as o", (&models.Order{}).TableName())).
		Joins(fmt.Sprintf("JOIN %s AS u ON o.user_id = u.id", "users"))
}

func Big(db *gorm.DB) {
	var ids []uint
	orderRows(db).Where("o.total > ?", 1).
		Where("u.visits = ?", 2).
		Pluck("o.id", &ids)
}
""",
    # Preloaded associations, a dotted path and clause.Associations.
    "store/loaded.go": """\
package store

import (
	"example.com/shop/models"
	"gorm.io/gorm"
	"gorm.io/gorm/clause"
)

func Loaded(db *gorm.DB) {
	var orders []models.Order
	db.Preload("User.Orders").Find(&orders)
	var users []models.User
	db.Preload(clause.Associations).Find(&users)
	db.Preload("Orders").Delete(&models.User{})
}
""",
    # A model migrated from another package, as new(T).
    "db/migrate.go": """\
package db

import (
	"example.com/shop/models"
	"gorm.io/gorm"
)

func Migrate(db *gorm.DB) {
	db.AutoMigrate(new(models.Tag))
}
""",
    "store/store.go": """\
package store

import (
	"example.com/shop/models"
	"gorm.io/gorm"
)

func Touch(db *gorm.DB, u *models.User) string {
	u.Visits++
	u.Name = "x"
	db.Where(&models.User{Name: "a"}).First(u)
	db.Create(&models.Order{UserID: u.ID, Total: 3})
	return u.Name
}

func Strings(db *gorm.DB, u *models.User) {
	db.Model(u).Where("name = ? AND visits > ?", "a", 1).Order("seen desc").Update("mail", "x")
	db.Model(&models.User{}).Updates(map[string]interface{}{"api_key": "k"})
	var names []string
	db.Model(&models.User{}).Pluck("name", &names)
}

func Multi(db *gorm.DB, flag bool) {
	col := "name"
	if flag {
		col = "visits"
	}
	db.Model(&models.User{}).Where(col+" = ? and seen > ?", 1, 2).First(&models.User{})
}
""",
}


GORM_GENERIC = {
    "go.mod": "module example.com/app\n\ngo 1.22\n\nrequire gorm.io/gorm v1.25.12\n",
    "models/models.go": """package models

type User struct{ ID int }

func (User) TableName() string { return "users" }

type Note struct{ ID int }

func (Note) TableName() string { return "notes" }
""",
    # Generic repositories: the model is a type parameter.
    "store/store.go": """package store

import "gorm.io/gorm"

type Repo[M any, K comparable] struct{ db *gorm.DB }

func (r *Repo[E, K]) Get(id K) (*E, error) {
	var m E
	err := r.db.First(&m, id).Error
	return &m, err
}

func (r *Repo[E, K]) Add(m *E) error {
	return r.db.Create(m).Error
}

func NewRepo[M any](db *gorm.DB) *Repo[M, int] {
	return &Repo[M, int]{db: db}
}

func Count[M any](db *gorm.DB) int64 {
	var n int64
	db.Model(new(M)).Count(&n)
	return n
}

func zero[M any]() *M { return new(M) }

// Only the type checker types a model a call returns.
func Purge[M any](db *gorm.DB) error {
	return db.Delete(zero[M]()).Error
}
""",
    "app/app.go": """package app

import (
	"example.com/app/models"
	"example.com/app/store"
	"gorm.io/gorm"
)

type Users struct {
	*store.Repo[models.User, int]
}

func Notes(db *gorm.DB) int64 {
	_ = store.NewRepo[models.Note](db)
	_ = store.Purge[models.Note](db)
	return store.Count[*models.Note](db)
}

func fresh() *models.User { return &models.User{} }

func Signup(db *gorm.DB) error {
	return db.Create(fresh()).Error
}
""",
}


class GormGenericTests(unittest.TestCase):
    @needs_go
    @unittest.skipUnless(GORM_RELEASES, "needs the Go module proxy")
    def test_lookups_on_a_type_parameter(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, GORM_GENERIC)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["go"])
            )
        edges = sorted(
            {
                (
                    r.type,
                    r.source_match["qualified_name"].split("::")[-2],
                    r.target_match["qualified_name"].rsplit("::", 1)[1],
                    r.properties["generic"],
                )
                for r in output.relationships
                if r.properties["rule_id"] == "data-contracts.gorm-generic-binding"
            }
        )
        # NewRepo passes its parameter on to Repo; Repo, NewRepo, Count and
        # Purge name no model of their own.
        self.assertEqual(
            edges,
            [
                ("READS", "Notes", "notes", "Count"),
                ("READS", "Notes", "notes", "Repo"),
                ("READS", "Users", "users", "Repo"),
                ("WRITES", "Notes", "notes", "Purge"),
                ("WRITES", "Notes", "notes", "Repo"),
                ("WRITES", "Users", "users", "Repo"),
            ],
        )
        calls = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
            )
            for r in output.relationships
            if r.properties["rule_id"] == "data-contracts.gorm-call"
        )
        self.assertEqual(calls, [("WRITES", "Signup", "users")])
        metrics = output.metadata.custom_metrics["gorm_access_resolution"]
        self.assertEqual(metrics["generic"], 4)
        self.assertEqual(metrics["generic_bindings"], 6)


GORM_PARAMETER = {
    "go.mod": "module example.com/app\n\ngo 1.22\n\nrequire gorm.io/gorm v1.25.12\n",
    "models/models.go": """package models

type User struct{ ID int }

func (User) TableName() string { return "users" }

type Note struct{ ID int }

func (Note) TableName() string { return "notes" }
""",
    # A save helper takes any value: each caller's argument names the model.
    "store/store.go": """package store

import (
	"example.com/app/models"
	"gorm.io/gorm"
)

type DB struct{ db *gorm.DB }

func (d *DB) save(value any) error {
	return d.db.Select("*").Updates(value).Error
}

func (d *DB) UpdateUser(user *models.User) error {
	return d.save(user)
}

func (d *DB) UpdateNote(note models.Note) error {
	return d.save(&note)
}

// An argument of an interface type names no model.
func (d *DB) UpdateAny(v any) error {
	return d.save(v)
}

// Updates with no Model takes its argument as the model.
func (d *DB) Rename(note *models.Note) error {
	return d.db.Updates(note).Error
}

// With a Model, the Model names it.
func (d *DB) Touch(user *models.User) error {
	return d.db.Model(user).Updates(map[string]any{"id": 1}).Error
}

// A call through an interface reaches the method that runs it.
type Saver interface{ Keep(v any) error }

func (d *DB) Keep(v any) error {
	return d.db.Save(v).Error
}

func Archive(s Saver, note *models.Note) error {
	return s.Keep(note)
}

// A parameter of a concrete type is the call's own model.
func (d *DB) Create(user *models.User) error {
	return d.db.Create(user).Error
}
""",
}


class GormParameterTests(unittest.TestCase):
    @needs_go
    @unittest.skipUnless(GORM_RELEASES, "needs the Go module proxy")
    def test_a_helper_saving_any_value_writes_each_callers_model(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, GORM_PARAMETER)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["go"])
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES")
        )
        self.assertEqual(
            edges,
            [
                ("WRITES", "Archive", "notes", "gorm-parameter-binding"),
                ("WRITES", "DB.Create", "users", "gorm-call"),
                ("WRITES", "DB.Rename", "notes", "gorm-call"),
                ("WRITES", "DB.Touch", "users", "gorm-call"),
                ("WRITES", "DB.UpdateNote", "notes", "gorm-parameter-binding"),
                ("WRITES", "DB.UpdateUser", "users", "gorm-parameter-binding"),
            ],
        )


class XormTests(unittest.TestCase):
    @needs_go
    @unittest.skipUnless(GORM_RELEASES, "needs the Go module proxy")
    def test_models_and_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, XORM)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["go"])
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type != "CONTAINS" and "column" not in r.properties["rule_id"]
        )
        # xorm reads a TableName method on the value or its pointer; the
        # first argument of Get/Find/Insert/Delete names the model, through
        # a pointer, a slice or a map of pointers.
        self.assertEqual(
            edges,
            [
                ("MAPS_TO", "Label", "labels", "xorm-table-name"),
                ("MAPS_TO", "Note", "notes", "xorm-table-name"),
                ("READS", "All", "labels", "xorm-call"),
                # A map's values, as a slice's elements.
                ("READS", "ByIDs", "notes", "xorm-call"),
                ("READS", "Load", "notes", "xorm-call"),
                ("WRITES", "Save", "labels", "xorm-call"),
                ("WRITES", "Save", "notes", "xorm-call"),
            ],
        )


class GormTests(unittest.TestCase):
    @needs_go
    @unittest.skipUnless(GORM_RELEASES, "needs the Go module proxy")
    def test_default_names_come_from_gorm(self):
        from deepthought.analysis.adapters.frameworks.gorm.naming import table_names

        # GORM's NamingStrategy at the version the module selects; these are
        # gorm.io/gorm 1.25.12's answers.
        with tempfile.TemporaryDirectory() as directory:
            write(
                directory,
                {
                    "svc/go.mod": "module example.com/svc\n\ngo 1.22\n\n"
                    "require gorm.io/gorm v1.25.12\n",
                },
            )
            names, reason = table_names(
                directory,
                "svc",
                ["UserModel", "HTTPSServer", "Human", "APIKey", "Person", "Leaf"],
            )
            self.assertIsNone(reason)
            self.assertEqual(
                names,
                {
                    "UserModel": "user_models",
                    "HTTPSServer": "http_s_servers",
                    "Human": "humen",
                    "APIKey": "api_keys",
                    "Person": "people",
                    "Leaf": "leafs",
                },
            )
            # A module that reaches GORM through a sibling it replaces with
            # a directory reads the same graph as in its own directory.
            write(
                directory,
                {
                    "app/go.mod": "module example.com/app\n\ngo 1.22\n\n"
                    "require example.com/svc v0.0.0\n\n"
                    "replace example.com/svc => ../svc\n",
                },
            )
            names, reason = table_names(directory, "app", ["Person"])
            self.assertIsNone(reason)
            self.assertEqual(names, {"Person": "people"})
            # A module whose go.mod selects no GORM gets no names, and why.
            write(directory, {"bare/go.mod": "module example.com/bare\n\ngo 1.22\n"})
            names, reason = table_names(directory, "bare", ["User"])
            self.assertEqual(names, {})
            self.assertIn("the module graph selects no gorm.io/gorm", reason)

    @needs_go
    @unittest.skipUnless(GORM_RELEASES, "needs the Go module proxy")
    def test_models_and_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, GORM)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["go"])
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type != "CONTAINS" and "column" not in r.properties["rule_id"]
        )
        self.assertEqual(
            edges,
            [
                ("MAPS_TO", "Address", "addresses", "gorm-default-table-name"),
                # The go.mod requires GORM, so go/types reads TableName.
                ("MAPS_TO", "Legacy", "legacy_rows", "gorm-table-name-types"),
                ("MAPS_TO", "UserModel", "user_models", "gorm-default-table-name"),
                ("READS", "Load", "user_models", "gorm-call"),
                # Association(...).Find reads the associated table.
                ("READS", "Rename", "addresses", "gorm-call"),
                ("READS", "Save", "legacy_rows", "gorm-call"),
                ("WRITES", "Rename", "user_models", "gorm-call"),
                ("WRITES", "Save", "addresses", "gorm-call"),
            ],
        )
        metrics = output.metadata.custom_metrics
        self.assertEqual(metrics["gorm_default_table_names"], 2)
        self.assertEqual(
            metrics["gorm_access_resolution"],
            {"linked": 6, "not_a_model": 1, "parameter": 1},
        )

    @needs_go
    def test_a_table_name_method_outside_gorm_leaves_the_run_complete(self):
        # A TableName() method is not GORM's alone (other Go SQL libraries
        # read it too). In a module whose graph has no GORM, GORM names no
        # columns of the type, and nothing is left unread.
        with tempfile.TemporaryDirectory() as directory:
            write(
                directory,
                {
                    "go.mod": "module example.com/app\n\ngo 1.22\n",
                    "store/rule.go": "package store\n\n"
                    'import "database/sql"\n\n'
                    "type Rule struct {\n\tID int64\n\tTitle string\n}\n\n"
                    'func (Rule) TableName() string { return "alert_rule" }\n\n'
                    "func Load(db *sql.DB) error {\n"
                    '\t_, err := db.Exec("DELETE FROM alert_rule")\n'
                    "\treturn err\n}\n",
                },
            )
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["go"])
            )
        maps = [
            r.target_match["qualified_name"].rsplit("::", 1)[1]
            for r in output.relationships
            if r.type == "MAPS_TO"
        ]
        self.assertEqual(maps, ["alert_rule"])
        metrics = output.metadata.custom_metrics
        self.assertEqual(metrics["gorm_naming_unread"], 0)
        self.assertEqual(metrics["gorm_columns"]["module_without_gorm"], 1, metrics)
        self.assertFalse(
            [w for w in output.metadata.warnings if "gorm" in w],
            output.metadata.warnings,
        )

    def test_chains_through_table_and_variables(self):
        from deepthought.analysis.tools.data_contracts.tables import extract_gorm
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        source = b"""package db

import (
\t"fmt"

\t"gorm.io/gorm"
)

func Summary(conn *gorm.DB, id string) {
\tq := conn.Table((&Usage{}).TableName()).Select("sum(credits)").Where("id = ?", id)
\tq = q.Where("draft = ?", false)
\tvar result Totals
\tq.Find(&result)
\tconn.Table(fmt.Sprintf("%s as u", (&Usage{}).TableName())).Delete(nil)
}
"""
        tree = make_parser("go", ".go").parse(source)
        _, uses, _ = extract_gorm(tree, source, "db/usage.go", [])
        self.assertEqual(
            [(u.model.name, u.reads, u.writes, u.line) for u in uses],
            [
                # The chain the variable holds names the model.
                ("Usage", False, False, 10),
                ("Usage", False, False, 11),
                ("Usage", True, False, 13),
                ("Usage", False, True, 14),
            ],
        )

    def test_variadic_records_and_their_range_elements_name_the_model(self):
        from deepthought.analysis.tools.data_contracts.tables import extract_gorm
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        source = b"""package db

import "gorm.io/gorm"

func InsertUsage(conn *gorm.DB, records ...Usage) error {
\treturn conn.CreateInBatches(records, 100).Error
}

func UpdateUsage(conn *gorm.DB, records ...Usage) {
\tfor _, record := range records {
\t\tconn.Save(record)
\t}
\tfor i := range records {
\t\tconn.Save(i)
\t}
}
"""
        tree = make_parser("go", ".go").parse(source)
        _, uses, _ = extract_gorm(tree, source, "db/usage.go", [])
        self.assertEqual(
            [(u.model.name, u.reads, u.writes, u.line) for u in uses],
            [("Usage", False, True, 6), ("Usage", False, True, 11)],
        )

    def test_preloads_are_read_from_the_chain(self):
        from deepthought.analysis.tools.data_contracts.tables import extract_gorm
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        source = GORM_COLUMNS["store/loaded.go"].encode()
        tree = make_parser("go", ".go").parse(source)
        _, uses, _ = extract_gorm(tree, source, "store/loaded.go", [])
        # Only reading chains load associations.
        self.assertEqual(
            [(u.model.name, u.reads, [p[0] for p in u.preloads]) for u in uses],
            [
                ("Order", True, [("User", "Orders")]),
                ("User", True, [("*",)]),
                ("User", False, []),
            ],
        )

    @needs_go
    @unittest.skipUnless(GORM_RELEASES, "needs the Go module proxy")
    def test_preloaded_associations_read_their_tables(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, GORM_COLUMNS)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["go"])
            )
        self.assertEqual(
            sorted(
                (
                    r.target_match["qualified_name"].split("::db-table::")[-1],
                    r.properties["relation"],
                    r.properties["loaded_with"].split("::db-table::")[-1],
                )
                for r in output.relationships
                if r.properties.get("rule_id") == "data-contracts.gorm-preload"
            ),
            [
                # Each step of a dotted path is loaded.
                ("orders", "Orders", "users"),
                ("orders", "User.Orders", "orders"),
                ("users", "User", "orders"),
            ],
        )

    @needs_go
    @unittest.skipUnless(GORM_RELEASES, "needs the Go module proxy")
    def test_columns_and_field_accesses(self):
        import deepthought
        from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

        m = "scip-go gomod example.com/shop v0 `example.com/shop/models`/"
        documents = {
            "models/models.go": [
                (10, "CreatedBy", m + "Audit#CreatedBy.", True, 0),
                (11, "Note", m + "Audit#Note.", True, 0),
                (16, "Name", m + "User#Name.", True, 0),
                (18, "Visits", m + "User#Visits.", True, 0),
                (29, "UserID", m + "Order#UserID.", True, 0),
                (31, "Total", m + "Order#Total.", True, 0),
            ],
            "store/store.go": [
                (8, "Visits", m + "User#Visits.", False, 0),
                (9, "Name", m + "User#Name.", False, 0),
                (10, "Name", m + "User#Name.", False, 0),
                (11, "UserID", m + "Order#UserID.", False, 0),
                (11, "Total", m + "Order#Total.", False, 0),
                (12, "Name", m + "User#Name.", False, 0),
            ],
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, GORM_COLUMNS)
            index = wire.Index()
            index.metadata.tool_info.name = "scip-go"
            index.metadata.tool_info.version = "0.1.26"
            for path, occurrences in documents.items():
                lines = GORM_COLUMNS[path].split("\n")
                document = index.documents.add(relative_path=path)
                for line, text, symbol, definition, _ in occurrences:
                    column = lines[line].index(text)
                    document.occurrences.add(
                        symbol=symbol,
                        range=[line, column, column + len(text)],
                        symbol_roles=wire.Definition if definition else 0,
                    )
            path = Path(directory) / ".index.scip"
            path.write_bytes(index.SerializeToString())
            ingested = deepthought.ingest_scip(path, repository_id="r")
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["go"], scip_indexes=[(ingested, "sha256:test")]
                )
            )
        self.maxDiff = None
        columns = sorted(
            r.target_match["qualified_name"].split("::db-table::")[-1]
            for r in output.relationships
            if r.type == "HAS_COLUMN"
        )
        # Orders []Order (has many) and Order.User (belongs to) are one
        # foreign key: orders.user_id to users.id.
        self.assertEqual(
            [
                (
                    r.source_match["qualified_name"].split("::db-table::")[-1],
                    r.target_match["qualified_name"].split("::db-table::")[-1],
                    r.properties["columns"],
                    r.properties["referenced_columns"],
                )
                for r in output.relationships
                if r.type == "REFERENCES_TABLE"
            ],
            [("orders", "users", ["user_id"], ["id"])],
        )
        # gorm.Model's fields, the embedded Audit with its prefix, tags and
        # GORM's default names; not the ignored, unexported or relation
        # fields.
        self.assertEqual(
            columns,
            [
                "orders::column::id",
                "orders::column::total",
                "orders::column::user_id",
                "tags::column::label",
                "users::column::a_audit_note",
                "users::column::a_created_by",
                "users::column::api_key",
                "users::column::created_at",
                "users::column::deleted_at",
                "users::column::id",
                "users::column::mail",
                "users::column::name",
                "users::column::seen",
                "users::column::updated_at",
                "users::column::visits",
            ],
        )
        access = sorted(
            (
                r.type,
                r.target_match["qualified_name"].split("::db-table::")[-1],
                r.properties["line"],
            )
            for r in output.relationships
            if r.type in ("READS_COLUMN", "WRITES_COLUMN")
            and r.properties["rule_id"].endswith("access")
        )
        keys = sorted(
            (
                r.type,
                r.target_match["qualified_name"].split("::db-table::")[-1],
                r.properties["line"],
                r.properties["method"],
            )
            for r in output.relationships
            if r.properties.get("rule_id") == "data-contracts.gorm-column-key"
        )
        # Where's SQL fragment and Order's read by sqlglot, Update's column
        # and a map key written, Pluck's column read.
        self.assertEqual(
            keys,
            [
                # Through orderRows' aliased table and join, not the join's
                # condition.
                ("READS_COLUMN", "orders::column::id", 19, "Pluck"),
                ("READS_COLUMN", "orders::column::total", 17, "Where"),
                ("READS_COLUMN", "users::column::name", 17, "Where"),
                ("READS_COLUMN", "users::column::name", 20, "Pluck"),
                # Both values of col; seen once, though both strings name it.
                ("READS_COLUMN", "users::column::name", 28, "Where"),
                ("READS_COLUMN", "users::column::seen", 17, "Order"),
                ("READS_COLUMN", "users::column::seen", 28, "Where"),
                ("READS_COLUMN", "users::column::visits", 17, "Where"),
                ("READS_COLUMN", "users::column::visits", 18, "Where"),
                ("READS_COLUMN", "users::column::visits", 28, "Where"),
                ("WRITES_COLUMN", "users::column::api_key", 18, "Updates"),
                ("WRITES_COLUMN", "users::column::mail", 17, "Update"),
            ],
        )
        # Every edge once, by the graph writer's identity of an edge (it
        # refuses a snapshot with a duplicate).
        from deepthought.storage.graph.writer import _canonical

        identities = [
            _canonical(
                [
                    r.type,
                    [
                        r.source_match["qualified_name"],
                        r.target_match["qualified_name"],
                    ],
                    dict(r.properties),
                ]
            )
            for r in output.relationships
        ]
        self.assertEqual(len(identities), len(set(identities)))
        self.assertEqual(
            access,
            [
                ("READS_COLUMN", "users::column::name", 11),
                ("READS_COLUMN", "users::column::name", 13),
                ("READS_COLUMN", "users::column::visits", 9),
                ("WRITES_COLUMN", "orders::column::total", 12),
                ("WRITES_COLUMN", "orders::column::user_id", 12),
                ("WRITES_COLUMN", "users::column::name", 10),
                ("WRITES_COLUMN", "users::column::visits", 9),
            ],
        )

    @needs_go
    def test_naming_strategy_leaves_defaults_out(self):
        files = {
            **GORM,
            "db/open.go": """\
package db

import (
	"gorm.io/gorm"
	"gorm.io/gorm/schema"
)

var Config = gorm.Config{NamingStrategy: schema.NamingStrategy{SingularTable: true}}
""",
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["go"])
            )
        mapped = sorted(
            r.target_match["qualified_name"].rsplit("::", 1)[1]
            for r in output.relationships
            if r.type == "MAPS_TO"
        )
        self.assertEqual(mapped, ["legacy_rows"])


DRIZZLE = {
    "package.json": '{"name": "shop"}',
    "src/db/schema/users.ts": """\
import { pgTable, pgTableCreator, serial, text } from "drizzle-orm/pg-core";

export const users = pgTable("users", { id: serial("id") });
const createTable = pgTableCreator((name) => `shop_${name}`);
export const orders = createTable("orders", { id: serial("id") });
const dynamic = pgTableCreator((name) => name.toUpperCase());
export const audit = dynamic("audit", { id: serial("id") });
""",
    "src/db/schema/index.ts": 'export * from "./users";\n',
    "src/db/index.ts": 'export * as schema from "./schema";\n',
    "src/orders.ts": """\
import { eq } from "drizzle-orm";
import { db } from "./client";
import { orders, users as people } from "./db/schema";
import { schema } from "./db";

export async function place(id: number) {
  await db.insert(orders).values({ id });
  const rows = await db
    .select()
    .from(people)
    .innerJoin(schema.orders, eq(people.id, id));
  await db.query.users.findMany();
  await db.delete(audit);
  return Array.from(rows);
}
""",
}


DRIZZLE_WORKSPACE = {
    "packages/db/package.json": '{"name": "@acme/db", "exports": {".": "./src/index.ts", '
    '"./schema": {"types": "./src/schema/index.ts", "import": "./src/schema/index.ts"}}}',
    "packages/db/src/index.ts": "export const version = 1;\n",
    "packages/db/src/schema/index.ts": "export * from './posts';\n",
    "packages/db/src/schema/posts.ts": """\
import { pgTable, text } from 'drizzle-orm/pg-core';

export const posts = pgTable('post', { id: text('id') });
""",
    "apps/core/package.json": '{"name": "core", "dependencies": {"@acme/db": "workspace:*"}}',
    "apps/core/src/database/schema.ts": "export * from '@acme/db/schema';\n",
    "apps/core/src/posts.service.ts": """\
import { posts } from './database/schema';

export const list = (db) => db.select().from(posts);
export const add = (db) => db.insert(posts).values({});
""",
    # A client-side collection named like a table is not the table.
    "apps/admin/package.json": '{"name": "admin"}',
    "apps/admin/src/post.ts": "export const posts = createCollection('posts');\n",
    "apps/admin/src/post.mutations.ts": """\
import { posts } from './post';

export const remove = (tx, id) => tx.delete(posts, id);
""",
}


class DrizzleTests(unittest.TestCase):
    def test_imports_through_a_workspace_package(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, DRIZZLE_WORKSPACE)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["typescript"])
            )
        rows = sorted(
            (
                r.type,
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.source_match["qualified_name"].split("::")[1],
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES")
        )
        service = "apps/core/src/posts.service.ts"
        self.assertEqual(
            rows, [("READS", "post", service), ("WRITES", "post", service)]
        )
        self.assertEqual(
            output.metadata.custom_metrics["drizzle_access_resolution"],
            {"linked": 2, "not_a_table": 1},
        )

    def test_tables_and_queries(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, DRIZZLE)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["typescript"])
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type != "CONTAINS"
        )
        self.assertEqual(
            edges,
            [
                ("DECLARES", "src/db/schema/users.ts", "shop_orders", "drizzle-table"),
                ("DECLARES", "src/db/schema/users.ts", "users", "drizzle-table"),
                ("READS", "place", "shop_orders", "drizzle-query"),
                ("READS", "place", "users", "drizzle-query"),
                ("READS", "place", "users", "drizzle-query"),
                ("WRITES", "place", "shop_orders", "drizzle-query"),
            ],
        )
        metrics = output.metadata.custom_metrics
        self.assertEqual(metrics["drizzle_tables"], {"tables": 2, "not_fixed": 1})
        self.assertEqual(
            metrics["drizzle_access_resolution"], {"linked": 4, "not_a_table": 0}
        )


MYBATIS = {
    "pom.xml": "<project><artifactId>shop</artifactId></project>",
    "src/main/java/com/shop/OrderMapper.java": """\
package com.shop;

import org.apache.ibatis.annotations.Delete;
import org.apache.ibatis.annotations.Select;

public interface OrderMapper {
    Order find(long id);
    void place(Order order);
    java.util.List<Order> search(String table);

    @Select({"SELECT o.* FROM orders o", "JOIN customers c ON c.id = o.customer_id"})
    java.util.List<Order> withCustomers();

    @Delete("<script>DELETE FROM orders <where><if test='id != null'>id = #{id}</if></where></script>")
    void purge(Long id);
}
""",
    "src/main/resources/com/shop/OrderMapper.xml": """\
<?xml version="1.0" encoding="UTF-8" ?>
<!DOCTYPE mapper PUBLIC "-//mybatis.org//DTD Mapper 3.0//EN"
  "http://mybatis.org/dtd/mybatis-3-mapper.dtd">
<mapper namespace="com.shop.OrderMapper">
  <sql id="columns">id, total</sql>
  <select id="find" resultType="Order">
    SELECT <include refid="columns"/> FROM orders
    <where>
      <if test="id != null">id = #{id}</if>
      <if test="vip">AND id IN (SELECT order_id FROM vip_orders)</if>
    </where>
  </select>
  <insert id="place">
    <selectKey keyProperty="id" resultType="long" order="BEFORE">
      SELECT nextval FROM order_seq
    </selectKey>
    INSERT INTO orders (id, total) VALUES (#{id}, #{total})
  </insert>
  <select id="search">SELECT * FROM ${table}</select>
  <select id="nested">SELECT * FROM order_lines</select>
</mapper>
""",
}


class MyBatisTests(unittest.TestCase):
    def test_mapper_xml_and_annotations(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, MYBATIS)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["java"])
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type != "CONTAINS"
        )
        self.assertEqual(
            edges,
            [
                ("READS", "OrderMapper.find", "orders", "mybatis-mapper-xml"),
                ("READS", "OrderMapper.find", "vip_orders", "mybatis-mapper-xml"),
                (
                    "READS",
                    "OrderMapper.withCustomers",
                    "customers",
                    "mybatis-annotation",
                ),
                ("READS", "OrderMapper.withCustomers", "orders", "mybatis-annotation"),
                # A statement no mapper method names belongs to its file.
                (
                    "READS",
                    "src/main/resources/com/shop/OrderMapper.xml",
                    "order_lines",
                    "mybatis-mapper-xml",
                ),
                ("WRITES", "OrderMapper.place", "orders", "mybatis-mapper-xml"),
                ("WRITES", "OrderMapper.purge", "orders", "mybatis-annotation"),
            ],
        )
        metrics = output.metadata.custom_metrics
        self.assertEqual(
            metrics["mybatis_mapper_statements"],
            {"statements": 4, "not_fixed": 1, "method_found": 3},
        )


LARAVEL = {
    "database/migrations/2024_01_01_000000_create_tables.php": """\
<?php
use Illuminate\\Support\\Facades\\Schema;

return new class {
    public function up(): void
    {
        Schema::create('user_profiles', function ($table) {});
        Schema::create('legacy_songs_new', function ($table) {});
        Schema::rename('legacy_songs_new', 'legacy_songs');
    }
};
""",
    "app/Models/Base.php": """\
<?php
namespace App\\Models;

use Illuminate\\Database\\Eloquent\\Model;

abstract class Base extends Model
{
}
""",
    "app/Models/UserProfile.php": """\
<?php
namespace App\\Models;

class UserProfile extends Base
{
}
""",
    "app/Models/Song.php": """\
<?php
namespace App\\Models;

use Illuminate\\Database\\Eloquent\\Model as Eloquent;

class Song extends Eloquent
{
    protected $table = 'legacy_songs';
}
""",
    "app/Models/Single.php": """\
<?php
namespace App\\Models;

class Single extends Song
{
}
""",
    "app/Models/Membership.php": """\
<?php
namespace App\\Models;

use Illuminate\\Database\\Eloquent\\Relations\\Pivot;

class Membership extends Pivot
{
}
""",
    "app/Services/Library.php": """\
<?php
namespace App\\Services;

use App\\Models\\{Song, UserProfile as Profile};
use Illuminate\\Support\\Arr;
use Illuminate\\Support\\Facades\\DB;

class Library
{
    public function prune(): void
    {
        Song::where('plays', 0)->delete();
        Profile::firstOrCreate(['id' => 1]);
        DB::table('audit as a')->insert([]);
        Arr::where([], fn () => true);
    }
}
""",
}


SEQUELIZE = {
    "package.json": '{"name": "shop"}',
    "tsconfig.json": """{
  // Comments and trailing commas, as tsconfig allows.
  "compilerOptions": {
    "baseUrl": ".",
    "paths": { "@server/*": ["./server/*"], },
  },
}
""",
    "migrations/20240101-create.js": """\
module.exports = {
  async up(queryInterface, Sequelize) {
    await queryInterface.createTable("Users", {});
    await queryInterface.createTable({ tableName: "line_items" }, {});
    await queryInterface.renameTable("Tags", "labels");
    await somethingElse.createTable("not_a_table", {});
  },
};
""",
    "server/db.js": """\
const { Sequelize } = require("sequelize");
const sequelize = new Sequelize("sqlite::memory:", {
  define: { underscored: true },
});
module.exports = sequelize;
""",
    "server/models/user.js": """\
const { Model, DataTypes } = require("sequelize");
module.exports = (sequelize) => {
  class User extends Model {}
  User.init({ name: DataTypes.STRING }, { sequelize, underscored: false });
  return User;
};
""",
    "server/models/tag.js": """\
module.exports = (sequelize, DataTypes) => {
  const Tag = sequelize.define("tag", {}, { tableName: "labels" });
  const Note = sequelize.define("Note", {}, { tableName: dynamicName });
  return Tag;
};
""",
    "server/models/base/IdModel.ts": """\
import { Model as SequelizeModel } from "sequelize-typescript";
class IdModel extends SequelizeModel {}
export default IdModel;
""",
    "app/models/base/IdModel.ts": """\
export default class IdModel {}
""",
    "server/models/LineItem.ts": """\
import { Table } from "sequelize-typescript";
import IdModel from "@server/models/base/IdModel";

@Table({ modelName: "LineItem" })
class LineItem extends IdModel {}
export default LineItem;
""",
    "server/routes/orders.js": """\
const db = require("../models");
const { User } = require("../models");
const Widget = require("./widget");

async function checkout(sequelize) {
  const user = await User.findByPk(1);
  await db.LineItem.bulkCreate([]);
  await sequelize.models.tag.findOrCreate({ where: {} });
  await Widget.create({});
  await user.save();
}

async function history() {
  return User.findAll({ include: [{ model: db.LineItem, include: [db.tag] }] });
}
module.exports = { checkout, history };
""",
    # Test sources are skipped by every script reader.
    "server/routes/orders.test.js": """\
const { User } = require("../models");

it("finds", async () => { await User.findAll(); });
""",
    "server/__tests__/factories.ts": """\
import { User } from "../models";

export const buildUser = () => User.create({});
""",
}


class SequelizeTests(unittest.TestCase):
    def test_default_names_match_sequelize(self):
        from deepthought.analysis.tools.data_contracts.tables import (
            inflection_pluralize,
            inflection_underscore,
            sequelize_table_name,
        )

        for word, plural in (
            ("person", "people"),
            ("Category", "Categories"),
            ("status", "statuses"),
            ("analysis", "analyses"),
            ("news", "news"),
            ("men", "men"),
            ("datum", "data"),
            ("bus", "buses"),
        ):
            self.assertEqual(inflection_pluralize(word), plural)
        self.assertEqual(
            inflection_underscore("MessageProperties"), "message_properties"
        )
        self.assertEqual(sequelize_table_name("UserProfile"), "UserProfiles")
        self.assertEqual(
            sequelize_table_name("UserProfile", underscored=True), "user_profiles"
        )
        self.assertEqual(
            sequelize_table_name("UserProfile", freeze=True), "UserProfile"
        )

    def test_migrations_models_and_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, SEQUELIZE)
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["javascript", "typescript"]
                )
            )
        rows = sorted(
            (
                r.type,
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
                r.properties.get("model"),
            )
            for r in output.relationships
            if r.type != "CONTAINS"
        )
        self.assertEqual(
            rows,
            [
                ("DECLARES", "labels", "sequelize-migration-table", None),
                ("DECLARES", "line_items", "sequelize-migration-table", None),
                ("DECLARES", "users", "sequelize-migration-table", None),
                ("MAPS_TO", "labels", "sequelize-table-name", "tag"),
                ("MAPS_TO", "line_items", "sequelize-default-table-name", "LineItem"),
                ("MAPS_TO", "users", "sequelize-default-table-name", "User"),
                ("READS", "labels", "sequelize-call", "tag"),
                # history's include loads line items and their tags.
                ("READS", "labels", "sequelize-include", "User"),
                ("READS", "line_items", "sequelize-include", "User"),
                ("READS", "users", "sequelize-call", "User"),
                ("READS", "users", "sequelize-call", "User"),
                ("WRITES", "labels", "sequelize-call", "tag"),
                ("WRITES", "line_items", "sequelize-call", "LineItem"),
            ],
        )
        metrics = output.metadata.custom_metrics
        self.assertEqual(metrics["sequelize_models"], 3)
        self.assertEqual(metrics["sequelize_unresolved"], 1)
        self.assertEqual(
            metrics["sequelize_access_resolution"],
            {"linked": 4, "not_a_model": 1, "includes": 2},
        )


PHP_SQL = {
    "app/Dao/EntryDao.php": """\
<?php
namespace App\\Dao;

use Illuminate\\Support\\Facades\\DB;

class EntryDao
{
    public function save($pdo, $id, $checked)
    {
        $stm = $pdo->prepare('UPDATE `_entry` SET read = 1 WHERE id = ?');
        $sql = <<<'SQL'
            SELECT * FROM `_feed`
            SQL;
        $sql .= ' WHERE id = :id';
        $pdo->query($sql);
        if ($checked) {
            $sql = "INSERT INTO entry_tags(id) VALUES ({$id})";
        } else {
            $sql = 'DELETE FROM entry_tags WHERE id = ' . $id;
        }
        $pdo->exec($sql);
        $sql = 'SELECT * FROM categories';
        $pdo->query($sql);
        mysqli_query($link, sprintf('SELECT * FROM %s WHERE a = 1', $table));
        pg_query("SELECT * FROM accounts");
        DB::select('select * from users where active = ?', [1]);
        DB::connection('audit')->statement('DELETE FROM audit_log');
        $xpath->query('//item');
        $request->query('page');
    }
}
""",
}


class PhpSqlTests(unittest.TestCase):
    def test_sql_text_in_pdo_mysqli_pg_and_db_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, PHP_SQL)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["php"])
            )
        rows = sorted(
            (
                r.type,
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["line"],
            )
            for r in output.relationships
            if r.properties.get("rule_id") == "data-contracts.php-sql"
        )
        self.assertEqual(
            rows,
            [
                ("READS", "_feed", 15),
                ("READS", "accounts", 25),
                ("READS", "categories", 23),
                ("READS", "users", 26),
                ("WRITES", "_entry", 10),
                ("WRITES", "audit_log", 27),
                # Either branch's text may run: both write entry_tags.
                ("WRITES", "entry_tags", 21),
            ],
        )
        self.assertEqual(
            output.metadata.custom_metrics["sql_text"],
            {
                "statements": 8,
                "not_fixed": 1,
                "unknown_entity": 0,
                "sqlglot": 6,
                "tokens": 1,
                "tokens_not_parsed": 0,
                "builder": 0,
            },
        )


class LaravelTests(unittest.TestCase):
    def test_default_names_match_laravel(self):
        from deepthought.analysis.tools.data_contracts.tables import laravel_table_name

        for name, table in (
            ("UserProfile", "user_profiles"),
            ("Person", "people"),
            ("SongAnalysis", "song_analyses"),
            ("Criterion", "criteria"),
            ("Media", "media"),
            ("HTTPLog", "h_t_t_p_logs"),
            ("Related", "related"),
            ("App\\Models\\Category", "categories"),
        ):
            self.assertEqual(laravel_table_name(name), table)

    def test_migrations_models_and_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, LARAVEL)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["php"])
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type != "CONTAINS" and r.type != "DECLARES"
        )
        declared = sorted(
            r.target_match["qualified_name"].rsplit("::", 1)[1]
            for r in output.relationships
            if r.type == "DECLARES"
        )
        self.assertEqual(
            declared, ["legacy_songs", "legacy_songs_new", "user_profiles"]
        )
        self.assertEqual(
            edges,
            [
                (
                    "MAPS_TO",
                    "App.Models.Single",
                    "legacy_songs",
                    "eloquent-table-name",
                ),
                ("MAPS_TO", "App.Models.Song", "legacy_songs", "eloquent-table-name"),
                (
                    "MAPS_TO",
                    "App.Models.UserProfile",
                    "user_profiles",
                    "eloquent-default-table-name",
                ),
                (
                    "READS",
                    "App.Services.Library.prune",
                    "legacy_songs",
                    "eloquent-call",
                ),
                (
                    "READS",
                    "App.Services.Library.prune",
                    "user_profiles",
                    "eloquent-call",
                ),
                ("WRITES", "App.Services.Library.prune", "audit", "laravel-db-table"),
                (
                    "WRITES",
                    "App.Services.Library.prune",
                    "legacy_songs",
                    "eloquent-call",
                ),
                (
                    "WRITES",
                    "App.Services.Library.prune",
                    "user_profiles",
                    "eloquent-call",
                ),
            ],
        )
        metrics = output.metadata.custom_metrics
        self.assertEqual(metrics["eloquent_models"], 3)
        self.assertEqual(metrics["eloquent_unresolved"], 1)
        self.assertEqual(
            metrics["eloquent_access_resolution"],
            {"linked": 3, "not_a_model": 1, "not_fixed": 0},
        )


class GraphCase(unittest.IsolatedAsyncioTestCase):
    """Writes a workspace's tree-sitter, components and data-contracts
    outputs to an isolated repository of the provisioned Neo4j."""

    files = WORKSPACE

    async def asyncSetUp(self):
        from deepthought.query.service import GraphQueryService
        from deepthought.storage.graph import Neo4jConnectionManager, setup_schema
        from deepthought.analysis.engine.write_coordinator import WriteCoordinator

        self.manager = Neo4jConnectionManager(
            os.environ["DEEPTHOUGHT_NEO4J_URI"],
            os.environ.get("DEEPTHOUGHT_NEO4J_USER", "neo4j"),
            os.environ["DEEPTHOUGHT_NEO4J_PASSWORD"],
            database=os.environ.get("DEEPTHOUGHT_NEO4J_DATABASE", "neo4j"),
        )
        await self.manager.connect()
        self.addAsyncCleanup(self.manager.close)
        await setup_schema(self.manager.driver, database=self.manager.database)
        self.repo = "data-" + uuid4().hex
        self.addAsyncCleanup(self.remove)
        self.service = GraphQueryService(
            self.manager.driver, database=self.manager.database
        )
        with tempfile.TemporaryDirectory() as directory:
            write(directory, self.files)
            self.outputs = [
                await TreeSitterTool(directory).analyze(self.repo, languages={"java"}),
                await ComponentsTool(directory).analyze(self.repo),
                await DataContractTool(directory).analyze(self.repo),
            ]
        self.snapshot = "rev-" + uuid4().hex
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs(self.outputs, self.repo, snapshot_id=self.snapshot)
        self.assertTrue(written.success, written.errors)

    async def remove(self):
        async with self.manager.driver.session(
            database=self.manager.database
        ) as session:
            await (
                await session.run(
                    "MATCH (n {repo_url:$repo}) DETACH DELETE n", repo=self.repo
                )
            ).consume()


@unittest.skipUnless(
    JAVA and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j and the java grammar",
)
class ImpactTests(GraphCase):
    async def test_a_writer_affects_the_readers_of_its_table(self):
        names = {
            n.properties["name"]: n.properties["qualified_name"]
            for n in self.outputs[0].nodes
            if "Symbol" in n.labels
        }
        impact = await self.service.get_impact(
            names["OrderRepository"], self.repo, snapshot_id=self.snapshot
        )
        self.assertEqual(
            [
                (
                    i["element"]["name"],
                    i["depth"],
                    i["evidence_type"],
                    [e["type"] for e in i["edges"]],
                )
                for i in impact["items"]
            ],
            [("orders", 1, "pattern_matched", ["WRITES"])],
        )
        # A reader changes nothing it reads.
        reader = await self.service.get_impact(
            names["LineItemReader"], self.repo, snapshot_id=self.snapshot
        )
        self.assertEqual(reader["items"], [])


@unittest.skipUnless(
    JAVA and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j and the java grammar",
)
class SharedTableTests(GraphCase):
    files = shared_datasource_files()

    async def test_tables_shared_between_packages(self):
        shared = await self.service.get_shared_tables(
            self.repo, snapshot_id=self.snapshot
        )
        self.assertEqual(
            [
                (
                    item["element"]["name"],
                    item["writers"],
                    [
                        (
                            p["qualified_name"].split("::")[1],
                            [(r["role"], r["count"]) for r in p["roles"]],
                        )
                        for p in item["packages"]
                    ],
                )
                for item in shared["items"]
            ],
            [
                (
                    "orders",
                    1,
                    [
                        (
                            "billing/pom.xml",
                            [("MAPS_TO", 1), ("READS", 1), ("WRITES", 1)],
                        ),
                        ("report/pom.xml", [("MAPS_TO", 1), ("READS", 1)]),
                    ],
                )
            ],
        )


MONGOOSE = {
    "package.json": '{"dependencies": {"mongoose": "^8.9.0"}}',
    "legacy/package.json": '{"dependencies": {"mongoose": "^5.0.0 || ^6.0.0"}}',
    "models/user.js": """\
const mongoose = require('mongoose');
const { Schema } = mongoose;
const userSchema = new Schema({ email: String });
userSchema.statics.byEmail = function (email) {
  return this.findOne({ email });
};
module.exports = mongoose.model('User', userSchema);
""",
    "models/post.ts": """\
import { Schema, model } from 'mongoose';
const base = { timestamps: true };
const postSchema = new Schema({}, { ...base, collection: 'blog_posts' });
class PostClass {
  static recent() { return this.find().limit(5); }
}
postSchema.loadClass(PostClass);
export const Post = model('Post', postSchema);
""",
    "models/event.js": """\
const mongoose = require('mongoose');
const Event = mongoose.model(
  'Event', new mongoose.Schema({}, { discriminatorKey: 'kind' }), 'audit_events');
const Click = Event.discriminator('Click', new mongoose.Schema({}));
const Odd = mongoose.model('Odd', new mongoose.Schema({}), process.env.TABLE);
const Shared = mongoose.model('Shared', require('shared-schemas').schema);
module.exports = { Event, Click, Odd, Shared };
""",
    "models/index.js": """\
module.exports = { User: require('./user'), Post: require('./post').Post };
""",
    "legacy/goose.js": """\
const mongoose = require('mongoose');
module.exports = mongoose.model('Goose', new mongoose.Schema({}));
""",
    "controllers/users.js": """\
const mongoose = require('mongoose');
const _ = require('lodash');
const User = require('../models/user');
const models = require('../models');
const { Click } = require('../models/event');
async function handle(list) {
  await User.find({}).lean();
  await models.User.updateOne({}, {});
  await models.Post.findOneAndUpdate({}, {});
  await mongoose.model('Event').countDocuments();
  await mongoose.models.Click.deleteMany({});
  await Click.create({});
  _.find(list, 'a');
  list.find((x) => x);
  await models.Missing.find();
}
""",
    "test/users.test.js": """\
const User = require('../models/user');
User.deleteMany({});
""",
}


MONGOOSE_REPOSITORIES = {
    "libs/dal/package.json": '{"name": "@acme/dal", "main": "dist/index.js", '
    '"types": "dist/index.d.ts", "dependencies": {"mongoose": "^8.0.0"}}',
    "libs/dal/tsconfig.build.json": """\
{
  // the build writes src/ to dist/
  "compilerOptions": {"outDir": "./dist", "rootDir": "./src"}
}
""",
    "libs/dal/src/index.ts": """\
export * from './base';
export * from './user';
export * from './audit';
""",
    "libs/dal/src/base.ts": """\
import { Model } from 'mongoose';

export class BaseRepository<T> {
  public _model: Model<T>;
  constructor(protected MongooseModel: Model<T>, protected entity?: unknown) {
    this._model = MongooseModel;
  }
  find(query) { return this.MongooseModel.find(query); }
  async findOne(query) { return await this.MongooseModel.findOne<T>(query); }
  async create(data) {
    const doc = new this.MongooseModel(data);
    return doc.save();
  }
  update(query, body) { return this._model.updateMany(query, body); }
  upsert(query) { return this.update(query, {}); }
  withTransaction() { return this._model.db.startSession(); }
}
""",
    "libs/dal/src/user.ts": """\
import { model, Schema } from 'mongoose';
import { BaseRepository } from './base';

export const User = model('User', new Schema({ email: String }));

export class UserRepository extends BaseRepository<unknown> {
  constructor() {
    super(User, Object);
  }
  findByEmail(email) { return this.MongooseModel.findOne({ email }); }
  touch() { return this.upsert({}); }
}

export {
  // a comment in the braces is not an export
  UserRepository as Users,
};
""",
    "libs/dal/src/audit.ts": """\
import mongoose from 'mongoose';
import { BaseRepository } from './base';

const Audit = mongoose.model('Audit', new mongoose.Schema({}), 'audit_log');

export class AuditRepository extends BaseRepository<unknown> {
  constructor() {
    super(Audit);
  }
}
""",
    "apps/api/package.json": '{"name": "api", "dependencies": {"@acme/dal": "workspace:*"}}',
    "apps/api/src/users.service.ts": """\
import { Logger } from '@nestjs/common';
import { AuditRepository, UserRepository } from '@acme/dal';

export class UsersService {
  private audit = new AuditRepository();
  constructor(private readonly users: UserRepository, private logger: Logger) {}
  get() { return this.users.findOne({}); }
  add() { return this.users.create({}); }
  byEmail() { return this.users.findByEmail('a'); }
  run() { return this.users.withTransaction(); }
  log() { return this.audit.update({}, {}); }
  refresh() { return this.users.upsert({}); }
  say() { this.logger.log('x'); }
}
""",
    "apps/other/package.json": '{"name": "other", "dependencies": {"@acme/dal": "^1.0.0"}}',
    "apps/other/src/x.ts": """\
import { UserRepository } from '@acme/dal';

export class X {
  constructor(private users: UserRepository) {}
  get() { return this.users.findOne({}); }
}
""",
}


NEST_MONGOOSE = {
    "package.json": '{"dependencies": {"mongoose": "^8.0.0"}}',
    "src/schema.options.ts": "export const base = { timestamps: true, collection: 'audit' };\n",
    "src/cats/cat.schema.ts": """\
import { Prop, Schema, SchemaFactory } from '@nestjs/mongoose';
@Schema({ timestamps: true })
export class Cat {
  @Prop() name: string;
}
export const CatSchema = SchemaFactory.createForClass(Cat);
""",
    "src/dogs/dog.schema.ts": """\
import { Schema, SchemaFactory } from '@nestjs/mongoose';
@Schema({ collection: 'canines' })
export class Dog {}
export const DogSchema = SchemaFactory.createForClass(Dog);
""",
    "src/audit/entry.schema.ts": """\
import { Schema } from 'mongoose';
import { base } from '../schema.options';
export const entrySchema = new Schema({}, base);
""",
    "src/cats/cats.module.ts": """\
import { MongooseModule } from '@nestjs/mongoose';
import { Cat, CatSchema } from './cat.schema';
import { Dog, DogSchema } from '../dogs/dog.schema';
import { entrySchema } from '../audit/entry.schema';
export const imports = [
  MongooseModule.forFeature([
    { name: Cat.name, schema: CatSchema },
    { name: Dog.name, schema: DogSchema },
    { name: 'Entry', schema: entrySchema },
  ]),
];
""",
    "src/dogs/dogs.module.ts": """\
import { MongooseModule } from '@nestjs/mongoose';
import { Cat, CatSchema } from '../cats/cat.schema';
export const imports = [MongooseModule.forFeature([{ name: Cat.name, schema: CatSchema }])];
""",
    "src/cats/cats.service.ts": """\
import { InjectModel } from '@nestjs/mongoose';
import { Model } from 'mongoose';
import { Cat } from './cat.schema';
export class CatsService {
  constructor(
    @InjectModel(Cat.name) private readonly catModel: Model<Cat>,
    @InjectModel('Dog') private dogs: Model<unknown>,
    private readonly other: OtherService,
  ) {}
  async all() {
    await this.catModel.find().exec();
    await this.dogs.updateOne({}, {});
    await this.other.find();
  }
}
""",
}


class MongooseTests(unittest.TestCase):
    def test_repository_classes_through_a_workspace_package(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, MONGOOSE_REPOSITORIES)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["typescript"])
            )
        rows = sorted(
            (
                r.type,
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
                r.properties.get("method", ""),
                r.source_match["qualified_name"].split("::")[1],
                r.properties.get("line"),
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES")
        )
        service = "apps/api/src/users.service.ts"
        user = "libs/dal/src/user.ts"
        self.assertEqual(
            rows,
            [
                ("READS", "users", "mongoose-repository-call", "", user, 10),
                ("READS", "users", "mongoose-repository-call", "findOne", service, 7),
                ("WRITES", "audit_log", "mongoose-repository-call", "update", service, 11),
                ("WRITES", "users", "mongoose-repository-call", "create", service, 8),
                ("WRITES", "users", "mongoose-repository-call", "upsert", service, 12),
                ("WRITES", "users", "mongoose-repository-call", "upsert", user, 11),
            ],
        )  # fmt: skip
        self.assertEqual(
            output.metadata.custom_metrics["mongoose_repository_resolution"],
            {
                "declared_method": 1,
                "linked": 6,
                "no_model_access": 1,
                "unresolved_model": 0,
            },
        )

    def test_nest_models_injected_models_and_imported_options(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, NEST_MONGOOSE)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["typescript"])
            )
        rows = sorted(
            (
                r.type,
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
                r.properties.get("model"),
                r.source_match["qualified_name"].split("::")[1],
            )
            for r in output.relationships
            if r.type != "CONTAINS"
        )
        cats = "src/cats/cats.module.ts"
        self.assertEqual(
            rows,
            [
                ("MAPS_TO", "audit", "mongoose-collection", "Entry", cats),
                ("MAPS_TO", "canines", "mongoose-collection", "Dog", cats),
                ("MAPS_TO", "cats", "mongoose-default-collection", "Cat", cats),
                ("MAPS_TO", "cats", "mongoose-default-collection", "Cat", "src/dogs/dogs.module.ts"),
                ("READS", "cats", "mongoose-call", "Cat", "src/cats/cats.service.ts"),
                ("WRITES", "canines", "mongoose-call", "Dog", "src/cats/cats.service.ts"),
            ],
        )  # fmt: skip
        self.assertEqual(
            output.metadata.custom_metrics["mongoose_access_resolution"],
            {"linked": 2, "unresolved_model": 0},
        )

    def test_default_names_match_mongoose(self):
        cases = {
            "User": "users", "UserHistory": "userhistories", "Person": "people",
            "Woman": "women", "Child": "children", "Ox": "oxen", "Axis": "axes",
            "Octopus": "octopi", "Status": "status", "Bus": "buses",
            "Tomato": "tomatoes", "Datum": "data", "Analysis": "analyses",
            "Leaf": "leafs", "Wolf": "wolves", "Knife": "knives", "Hive": "hives",
            "Category": "categories", "Box": "boxes", "Index": "indexes",
            "Mouse": "mice", "Quiz": "quizzes", "Fish": "fish", "News": "news",
            "Address": "addresses", "Photo": "photos", "Item2": "item2",
            "system.profile": "system.profile",
        }  # fmt: skip
        for name, plural in cases.items():
            self.assertEqual(mongoose_pluralize(name), plural, name)
        self.assertEqual(mongoose_pluralize("Goose", 5), "gooses")
        self.assertEqual(mongoose_pluralize("Goose", 6), "geese")
        self.assertEqual(mongoose_pluralize("Human", 6), "humen")
        self.assertEqual(mongoose_pluralize("Human", 7), "humans")
        self.assertEqual(mongoose_majors(["^8.23.0"]), {7})
        self.assertEqual(mongoose_majors(["~5.13.2"]), {5})
        self.assertEqual(mongoose_majors([">=6 <8"]), {6, 7})
        self.assertEqual(mongoose_majors(["latest"]), {5, 6, 7})
        self.assertEqual(mongoose_majors([]), {5, 6, 7})

    def test_factories_typed_receivers_and_schema_without_new(self):
        files = {
            "models.ts": """import mongoose, { Mongoose } from 'mongoose';
const COLLECTION = 'conformances';
let renamed = 'a';
const plain = mongoose.Schema({}, { collection: 'plain_items' });
export const Plain = mongoose.model('Plain', plain);
export function createUser(m: typeof import('mongoose')) {
  return m.models.User || m.model('User', new m.Schema({}));
}
export function createTeam(mg: typeof mongoose) {
  return mg.model('Team', plain);
}
export const providers = [
  { useFactory: (db: Mongoose) => db.model('Cat', new mongoose.Schema({})) },
];
let Kept;
Kept = mongoose.model('Kept', new mongoose.Schema({}), COLLECTION);
export const Varied = mongoose.model('Varied', plain, renamed);
// A name typed as mongoose in one function and not in another is left out.
export function shadowed(x: typeof mongoose) {
  return x.model('Shadowed', plain);
}
export function notMongoose(x: typeof Other) {
  return x.model('Other', plain);
}
""",
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["typescript"])
            )
        rows = sorted(
            (
                r.source_match["qualified_name"].split("::")[2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type == "MAPS_TO"
        )
        self.assertEqual(
            rows,
            [
                ("createTeam", "plain_items", "mongoose-collection"),
                ("createUser", "users", "mongoose-default-collection"),
                ("file", "cats", "mongoose-default-collection"),
                ("file", "conformances", "mongoose-collection"),
                ("file", "plain_items", "mongoose-collection"),
            ],
        )

    def test_package_dependency_gates_and_assigned_handles(self):
        files = {
            "package.json": '{"dependencies": {"mongodb": "6.0.0"}}',
            "src/mongo.js": """const connection = require('./connection');
let db;
async function init(mod) {
  const client = await connection.connect();
  db = client.db();
  const shared = mod.db || db;
  await db.collection('objects').createIndex({ key: 1 });
  await shared.collection('objects').ensureIndex({ key: 1 });
  return db.collection('objects').initializeUnorderedBulkOp();
}
""",
            "src/jobs.js": """class Manager {
  start(common) {
    this.collection = common.db.collection('jobs');
  }
  next() {
    return this.collection.find({}).toArray();
  }
}
""",
            "src/cache.js": """let store;
store = new Map();
store.collection('ignored');
""",
            "web/package.json": "{}",
            "web/other.js": "function f(x) { x.db.collection('below'); }\n",
            "lib/package.json": '{"name": "lib"}',
        }
        other = {
            "package.json": "{}",
            "src/plain.js": "function f(x) { x.db.collection('ungated'); }\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["javascript"])
            )
        with tempfile.TemporaryDirectory() as directory:
            write(directory, other)
            ungated = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["javascript"])
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[1],
                r.properties["collection"],
                r.properties["line"],
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES")
        )
        # No file imports mongodb; the root package.json depends on it, and
        # Node resolves it from there for web/ too. A name assigned only
        # handles is one; store is assigned a Map.
        self.assertEqual(
            edges,
            [
                ("READS", "src/jobs.js", "jobs", 3),
                ("READS", "web/other.js", "below", 1),
                ("WRITES", "src/mongo.js", "objects", 7),
                ("WRITES", "src/mongo.js", "objects", 8),
                ("WRITES", "src/mongo.js", "objects", 9),
                ("WRITES", "web/other.js", "below", 1),
            ],
        )
        self.assertEqual(
            [r for r in ungated.relationships if r.type in ("READS", "WRITES")], []
        )

    def test_driver_collections_by_name(self):
        files = {
            "package.json": "{}",
            "models/user.js": """const mongoose = require('mongoose');
module.exports = mongoose.model('User', new mongoose.Schema({}));
""",
            "scripts/migrate.ts": """import mongoose from 'mongoose';
import { MongoClient, Db } from 'mongodb';
const client = new MongoClient('x');
export async function migrate() {
  const db = client.db('app');
  await db.collection('users').updateMany({}, {});
  const projects = db.collection('projects');
  await projects.find({}).toArray();
  await mongoose.connection.db!.collection('sharedlinks').drop();
  await mongoose.connection.collection('logs').countDocuments();
  const both = db.collection('audit');
  await both.insertOne({});
  await both.findOne({});
}
export function watch(handle: Db) {
  return handle.collection('roles').watch([]);
}
export function untyped(thing) {
  return thing.collection('untyped').find();
}
export function dynamic(name: string) {
  return client.db('app').collection(name).find();
}
""",
            "scripts/typed.ts": """export function changes(m: typeof import('mongoose')) {
  const db = m.connection.db;
  return db!.collection('roles').watch([]);
}
""",
            "firestore.ts": """import { getFirestore } from 'firebase/firestore';
const db = getFirestore();
export const users = () => db.collection('users').get();
""",
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["javascript", "typescript"]
                )
            )
        rows = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
            )
            for r in output.relationships
            if r.properties.get("rule_id") == "data-contracts.mongodb-collection"
        )
        self.assertEqual(
            rows,
            [
                ("READS", "changes", "roles"),
                ("READS", "migrate", "audit"),
                ("READS", "migrate", "logs"),
                ("READS", "migrate", "projects"),
                ("READS", "watch", "roles"),
                ("WRITES", "migrate", "audit"),
                ("WRITES", "migrate", "sharedlinks"),
                ("WRITES", "migrate", "users"),
            ],
        )
        # The driver's users collection is the User model's table.
        users = {
            r.target_match["qualified_name"]
            for r in output.relationships
            if r.target_match.get("qualified_name", "").endswith("::users")
        }
        self.assertEqual(len(users), 1)
        self.assertEqual(
            output.metadata.custom_metrics["mongodb_collections"],
            {"linked": 7},
        )

    def test_models_collections_and_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, MONGOOSE)
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["javascript", "typescript"]
                )
            )
        rows = sorted(
            (
                r.type,
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
                r.properties.get("model"),
                r.properties.get("line"),
            )
            for r in output.relationships
            if r.type != "CONTAINS"
        )
        self.assertEqual(
            rows,
            [
                ("MAPS_TO", "audit_events", "mongoose-collection", "Click", 4),
                ("MAPS_TO", "audit_events", "mongoose-collection", "Event", 2),
                ("MAPS_TO", "blog_posts", "mongoose-collection", "Post", 8),
                ("MAPS_TO", "users", "mongoose-default-collection", "User", 7),
                ("READS", "audit_events", "mongoose-call", "Event", 10),
                ("READS", "blog_posts", "mongoose-call", "Post", 5),
                ("READS", "blog_posts", "mongoose-call", "Post", 9),
                ("READS", "users", "mongoose-call", "User", 5),
                ("READS", "users", "mongoose-call", "User", 7),
                ("WRITES", "audit_events", "mongoose-call", "Click", 11),
                ("WRITES", "audit_events", "mongoose-call", "Click", 12),
                ("WRITES", "blog_posts", "mongoose-call", "Post", 9),
                ("WRITES", "users", "mongoose-call", "User", 8),
            ],
        )
        discriminator = next(
            r
            for r in output.relationships
            if r.type == "MAPS_TO" and r.properties.get("model") == "Click"
        )
        self.assertEqual(discriminator.properties["discriminator_of"], "Event")
        metrics = output.metadata.custom_metrics
        self.assertEqual(metrics["mongoose_models"], 4)
        self.assertEqual(
            metrics["mongoose_unresolved"],
            {"collection": 1, "schema": 1, "version": 1},
        )
        self.assertEqual(
            metrics["mongoose_access_resolution"],
            {"linked": 8, "not_a_model": 1, "unresolved_model": 0},
        )


DOCTRINE = {
    "composer.lock": '{"packages": [{"name": "doctrine/orm", "version": "2.20.1"}]}',
    "config/packages/doctrine.yaml": """\
doctrine:
    orm:
        naming_strategy: doctrine.orm.naming_strategy.underscore
""",
    "config/doctrine/Invoice.orm.xml": """\
<doctrine-mapping xmlns="http://doctrine-project.org/schemas/orm/doctrine-mapping">
  <entity name="App\\Entity\\Invoice" table="invoices"/>
</doctrine-mapping>
""",
    "src/Entity/Invoice.php": """\
<?php
namespace App\\Entity;
class Invoice {}
""",
    "src/Entity/BlogPost.php": """\
<?php
namespace App\\Entity;
use App\\Repository\\BlogPostRepository;
use Doctrine\\ORM\\Mapping as ORM;
#[ORM\\Entity(repositoryClass: BlogPostRepository::class)]
class BlogPost
{
    #[ORM\\ManyToMany(targetEntity: Tag::class)]
    #[ORM\\JoinTable(name: 'blog_post_tags')]
    private $tags;
}
""",
    "src/Entity/Oauth2Client.php": """\
<?php
namespace App\\Entity;
use Doctrine\\ORM\\Mapping\\Entity;
#[Entity]
class Oauth2Client {}
""",
    "src/Entity/Person.php": """\
<?php
namespace App\\Entity;
use Doctrine\\ORM\\Mapping as ORM;
/**
 * @ORM\\Entity
 * @ORM\\Table(name="people", indexes={@ORM\\Index(name="idx", columns={"a"})})
 * @ORM\\InheritanceType("SINGLE_TABLE")
 */
class Person {}
""",
    "src/Entity/Employee.php": """\
<?php
namespace App\\Entity;
use Doctrine\\ORM\\Mapping as ORM;
/** @ORM\\Entity */
class Employee extends Person {}
""",
    "src/Entity/Base.php": """\
<?php
namespace App\\Entity;
use Doctrine\\ORM\\Mapping as ORM;
#[ORM\\MappedSuperclass]
abstract class Base {}
#[ORM\\Entity]
#[ORM\\Table(name: 'comments')]
class Comment extends Base {}
""",
    "src/Repository/BlogPostRepository.php": """\
<?php
namespace App\\Repository;
use App\\Entity\\BlogPost;
use Doctrine\\Bundle\\DoctrineBundle\\Repository\\ServiceEntityRepository;
class BlogPostRepository extends ServiceEntityRepository
{
    public function __construct($registry)
    {
        parent::__construct($registry, BlogPost::class);
    }
    public function findLatest()
    {
        return $this->createQueryBuilder('p')->getQuery()->getResult();
    }
    public function findByTag($tag)
    {
        return $this->findBy(['tag' => $tag]);
    }
}
""",
    "src/Controller/PostController.php": """\
<?php
namespace App\\Controller;
use App\\Entity\\Comment;
use App\\Entity\\Employee;
use App\\Entity\\Invoice;
use App\\Entity\\Oauth2Client;
use App\\Entity\\Person;
use App\\Repository\\BlogPostRepository;
use App\\Settings\\SystemConfig;
class PostController
{
    public function __construct(private BlogPostRepository $posts, private $em) {}
    public function index(SystemConfig $config)
    {
        $this->posts->findAll();
        $this->posts->findByTag('x');
        $this->em->getRepository(Person::class)->findOneBy([]);
        $this->em->find(Invoice::class, 1);
        $config->find('key');
    }
    public function save(Comment $comment, $qb)
    {
        $this->em->persist($comment);
        $employee = new Employee();
        $this->em->remove($employee);
        $qb->update(Oauth2Client::class, 'o')->getQuery()->execute();
        $dql = 'SELECT p FROM ' . Person::class . ' p JOIN p.manager m';
        $this->em->createQuery($dql . ' WHERE p.id IN (SELECT c.id FROM AppBundle:Comment c)');
        $this->em->createQuery('DELETE FROM App\\\\Entity\\\\Invoice i');
    }
}
""",
    "src/AppBundle.php": """\
<?php
namespace App;
class AppBundle {}
""",
    "tests/PostTest.php": """\
<?php
$this->em->find(App\\Entity\\Invoice::class, 1);
""",
}


class DoctrineTests(unittest.TestCase):
    def test_default_names_follow_the_naming_strategy(self):
        from deepthought.analysis.tools.data_contracts.tables import (
            doctrine_strategies,
            doctrine_table_name,
        )

        self.assertEqual(
            doctrine_table_name("App\\Entity\\BlogPost", "default"), "BlogPost"
        )
        self.assertEqual(
            doctrine_table_name("App\\BlogPost", "underscore"), "blog_post"
        )
        self.assertEqual(
            doctrine_table_name("Oauth2Client", "underscore", number_aware=False),
            "oauth2client",
        )
        self.assertEqual(
            doctrine_table_name("Oauth2Client", "underscore"), "oauth2_client"
        )
        underscore = ["doctrine.orm.naming_strategy.underscore"]
        self.assertEqual(
            doctrine_strategies(underscore, [], {3}), {("underscore", True)}
        )
        self.assertEqual(
            doctrine_strategies(underscore, [], set()),
            {("underscore", False), ("underscore", True)},
        )
        self.assertEqual(doctrine_strategies([], [], set()), {("default", True)})
        self.assertEqual(
            doctrine_strategies(
                [],
                [
                    "$c->setNamingStrategy(new UnderscoreNamingStrategy(CASE_LOWER, true));"
                ],
                {2},
            ),
            {("underscore", True)},
        )
        self.assertIs(doctrine_strategies(["app.naming"], [], {3}), UNKNOWN)

    def test_entities_repositories_and_entity_manager_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, DOCTRINE)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["php"])
            )
        rows = sorted(
            (
                r.type,
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
                r.properties["entity"].rpartition("\\")[2],
                r.source_match["qualified_name"].split("::")[1],
                r.properties.get("line"),
            )
            for r in output.relationships
            if r.type != "CONTAINS"
        )
        post = "src/Controller/PostController.php"
        repository = "src/Repository/BlogPostRepository.php"
        self.assertEqual(
            rows,
            [
                ("MAPS_TO", "blog_post", "doctrine-default-table", "BlogPost", "src/Entity/BlogPost.php", 6),
                ("MAPS_TO", "blog_post_tags", "doctrine-table", "BlogPost", "src/Entity/BlogPost.php", 8),
                ("MAPS_TO", "comments", "doctrine-table", "Comment", "src/Entity/Base.php", 8),
                ("MAPS_TO", "invoices", "doctrine-table", "Invoice", "src/Entity/Invoice.php", 3),
                ("MAPS_TO", "oauth2client", "doctrine-default-table", "Oauth2Client", "src/Entity/Oauth2Client.php", 5),
                ("MAPS_TO", "people", "doctrine-table", "Employee", "src/Entity/Employee.php", 5),
                ("MAPS_TO", "people", "doctrine-table", "Person", "src/Entity/Person.php", 9),
                ("READS", "blog_post", "doctrine-call", "BlogPost", post, 15),
                ("READS", "blog_post", "doctrine-call", "BlogPost", repository, 13),
                ("READS", "blog_post", "doctrine-call", "BlogPost", repository, 17),
                ("READS", "comments", "doctrine-dql", "Comment", post, 28),
                ("READS", "invoices", "doctrine-call", "Invoice", post, 18),
                ("READS", "people", "doctrine-call", "Person", post, 17),
                ("READS", "people", "doctrine-dql", "Person", post, 28),
                ("WRITES", "comments", "doctrine-call", "Comment", post, 23),
                ("WRITES", "invoices", "doctrine-dql", "Invoice", post, 29),
                ("WRITES", "oauth2client", "doctrine-call", "Oauth2Client", post, 26),
                ("WRITES", "people", "doctrine-call", "Employee", post, 25),
            ],
        )  # fmt: skip
        metrics = output.metadata.custom_metrics
        self.assertEqual(metrics["doctrine_entities"], 6)
        self.assertEqual(metrics["doctrine_unresolved"], {})
        self.assertEqual(
            metrics["doctrine_access_resolution"],
            {"linked": 11, "not_an_entity": 0, "unresolved_entity": 0},
        )

    def test_metadata_listener_leaves_tables_unresolved(self):
        files = dict(DOCTRINE)
        files["src/EventSubscriber/Prefix.php"] = """\
<?php
class Prefix
{
    public function loadClassMetadata($args)
    {
        $args->getClassMetadata()->setPrimaryTable(['name' => 'app_' . $name]);
    }
}
"""
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["php"])
            )
        self.assertFalse([r for r in output.relationships if r.type != "CONTAINS"])
        metrics = output.metadata.custom_metrics
        self.assertEqual(metrics["doctrine_unresolved"], {"metadata_listener": 6})
        self.assertEqual(metrics["doctrine_access_resolution"]["unresolved_entity"], 11)


@unittest.skipUnless(
    importlib.util.find_spec("tree_sitter")
    and importlib.util.find_spec("tree_sitter_typescript"),
    "Provision the typescript grammar",
)
@unittest.skipUnless(
    NODE, "TypeORM's naming strategy is installed with npm from its registry"
)
@unittest.skipUnless(
    os.environ.get("DEEPTHOUGHT_SCIP_TYPESCRIPT"),
    "Provision the pinned scip-typescript, whose compiler checks receivers",
)
class TypeormColumnTests(unittest.TestCase):
    """TypeORM entity properties: columns by TypeORM's own naming, accesses
    through the index, repository call keys by the entity's metadata."""

    def index(self, directory):
        import re

        import deepthought
        from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

        typeorm = "scip-typescript npm typeorm 0.3.28 "
        repository = typeorm + "repository/`Repository.d.ts`/Repository#"
        app = "scip-typescript npm app 1 src/"
        user = app + "`user.entity.ts`/User#"
        role = app + "`role.entity.ts`/Role#"
        service = app + "`user.service.ts`/UserService#"
        more = app + "`more.ts`/More#"
        more_repo = app + "`more.ts`/UserRepository#"
        own = app + "`more.ts`/Own#"
        where = typeorm + "find-options/`FindOptionsWhere.d.ts`/FindOptionsWhere#"
        manager = typeorm + "entity-manager/`EntityManager.d.ts`/EntityManager#"
        builder = (
            typeorm + "query-builder/`UpdateQueryBuilder.d.ts`/UpdateQueryBuilder#"
        )
        documents = {
            "src/base.entity.ts": [
                (2, "createdAt", app + "`base.entity.ts`/Base#createdAt.", True, 0)
            ],
            "src/role.entity.ts": [
                (2, "Role", role, True, 0),
                (3, "id", role + "id.", True, 0),
                (4, "name", role + "name.", True, 0),
            ],
            "src/user.entity.ts": [
                (4, "User", user, True, 0),
                (5, "id", user + "id.", True, 0),
                (6, "email", user + "email.", True, 0),
                (7, "firstName", user + "firstName.", True, 0),
                (8, "role", user + "role.", True, 0),
            ],
            "src/user.service.ts": [
                (1, "User", user, False, 0),
                (3, "repo", service + "repo.", True, 0),
                (3, "Repository", repository, False, 0),
                (3, "User", user, False, 0),
                (4, "repo", service + "repo.", False, 0),
                (4, "findOne", repository + "findOne().", False, 0),
                (5, "User", user, False, 0),
                (5, "firstName", user + "firstName.", False, 0),
                (5, "email", user + "email.", False, 0),
                (6, "repo", service + "repo.", False, 0),
                (6, "save", repository + "save().", False, 0),
                # The index resolves a DeepPartial key to the property.
                (6, "email", user + "email.", False, 0),
                (7, "repo", service + "repo.", False, 0),
                (7, "update", repository + "update().", False, 0),
                (8, "repo", service + "repo.", False, 0),
                (8, "find", repository + "find().", False, 0),
                (9, "User", user, False, 0),
                (9, "repo", service + "repo.", False, 0),
                (9, "save", repository + "save().", False, 0),
            ],
            "src/more.ts": [
                (1, "User", user, False, 0),
                (2, "UserRepository", more_repo, True, 0),
                (2, "Repository", repository, False, 0),
                (2, "User", user, False, 0),
                (4, "users", more + "users.", True, 0),
                (4, "UserRepository", more_repo, False, 0),
                (4, "repo", more + "repo.", True, 0),
                (4, "Repository", repository, False, 0),
                (4, "User", user, False, 0),
                (5, "users", more + "users.", False, 0),
                (5, "findBy", repository + "findBy().", False, 0),
                (6, "EntityManager", manager, False, 0),
                (6, "m", "local 1", True, 0),
                (6, "m", "local 1", False, 1),
                (6, "delete", manager + "delete().", False, 0),
                (6, "User", user, False, 0),
                (7, "repo", more + "repo.", False, 0),
                (
                    7,
                    "createQueryBuilder",
                    repository + "createQueryBuilder().",
                    False,
                    0,
                ),
                (7, "update", builder + "update().", False, 0),
                (7, "set", builder + "set().", False, 0),
                (7, "where", builder + "where().", False, 0),
                (7, "execute", builder + "execute().", False, 0),
                (8, "User", user, False, 0),
                (8, "email", user + "email.", False, 0),
                (9, "Own", own, False, 0),
                (9, "update", own + "update().", False, 0),
                (9, "firstName", user + "firstName.", False, 0),
                (10, "FindOptionsWhere", where, False, 0),
                (10, "User", user, False, 0),
                (10, "firstName", user + "firstName.", False, 0),
                (11, "byIds", more + "byIds().", True, 0),
                (11, "FindOptionsWhere", where, False, 0),
                (12, "byIds", more + "byIds().", False, 0),
                (12, "firstName", user + "firstName.", False, 0),
                (14, "Own", own, True, 0),
                (14, "update", own + "update().", True, 0),
                # A generic subclass's receiver gives Repository its User.
                (16, "findBy", repository + "findBy().", False, 0),
            ],
        }
        index = wire.Index()
        index.metadata.tool_info.name = "scip-typescript"
        index.metadata.tool_info.version = "0.6.2"
        for path, occurrences in documents.items():
            lines = TYPEORM_COLUMNS[path].split("\n")
            document = index.documents.add(relative_path=path)
            for line, text, symbol, definition, nth in occurrences:
                match = list(re.finditer(rf"\b{text}\b", lines[line]))[nth]
                document.occurrences.add(
                    symbol=symbol,
                    range=[line, match.start(), match.end()],
                    symbol_roles=wire.Definition if definition else 0,
                )
        path = Path(directory) / ".index.scip"
        path.write_bytes(index.SerializeToString())
        return deepthought.ingest_scip(path, repository_id="r"), "sha256:test"

    def test_typeorm_finds_read_the_tables_of_the_relations_they_load(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, TYPEORM_COLUMNS)
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["typescript"], scip_indexes=[self.index(directory)]
                )
            )
        loads = sorted(
            (
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].split("::db-table::")[-1],
                r.properties["relation"],
                r.properties["eager"],
            )
            for r in output.relationships
            if r.properties.get("rule_id") == "data-contracts.typeorm-relation-load"
        )
        # Every find of a user loads its eager role, unless it turns eager
        # relations off, as one naming the role in relations does; saves
        # and updates load nothing.
        self.assertEqual(
            loads,
            [
                ("More.named", "roles", "role", True),
                ("UserService.byEmail", "roles", "role", True),
                ("UserService.dynamic", "roles", "role", False),
                ("scoped", "roles", "role", True),
            ],
        )

    def test_typeorm_columns(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, TYPEORM_COLUMNS)
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["typescript"], scip_indexes=[self.index(directory)]
                )
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].split("::db-table::")[-1],
                r.properties.get("line"),
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type in ("READS_COLUMN", "WRITES_COLUMN", "HAS_COLUMN")
        )
        # A ManyToOne is the table's foreign key, in its join column.
        self.assertEqual(
            [
                (
                    r.source_match["qualified_name"].split("::db-table::")[-1],
                    r.target_match["qualified_name"].split("::db-table::")[-1],
                    r.properties["columns"],
                    r.properties["referenced_columns"],
                )
                for r in output.relationships
                if r.type == "REFERENCES_TABLE"
            ],
            [("users", "roles", ["roleId"], ["id"])],
        )
        users = "users::column::"
        roles = "roles::column::"
        key, access = "typeorm-column-key", "typeorm-scip-column-access"
        self.assertEqual(
            [e for e in edges if e[0] != "HAS_COLUMN"],
            [
                ("READS_COLUMN", "More.built", users + "id", 8, key),
                # A FindOptionsWhere, declared or a parameter's type, reads.
                ("READS_COLUMN", "More.call", users + "firstName", 13, access),
                ("READS_COLUMN", "More.managed", users + "firstName", 7, key),
                ("READS_COLUMN", "More.managed", users + "id", 7, key),
                ("READS_COLUMN", "More.named", users + "firstName", 6, key),
                ("READS_COLUMN", "More.rel", users + "firstName", 11, access),
                ("READS_COLUMN", "UserService.byEmail", roles + "name", 5, key),
                (
                    "READS_COLUMN",
                    "UserService.byEmail",
                    users + "email_address",
                    5,
                    key,
                ),
                ("READS_COLUMN", "UserService.byEmail", users + "firstName", 5, key),
                ("READS_COLUMN", "UserService.byEmail", users + "id", 5, key),
                ("READS_COLUMN", "UserService.byEmail", users + "roleId", 5, key),
                ("READS_COLUMN", "UserService.change", users + "id", 8, key),
                # A relation named in a string array reads its foreign key.
                ("READS_COLUMN", "UserService.dynamic", users + "roleId", 9, key),
                (
                    "READS_COLUMN",
                    "UserService.rename",
                    users + "email_address",
                    6,
                    access,
                ),
                ("READS_COLUMN", "scoped", users + "firstName", 17, key),
                ("WRITES_COLUMN", "More.built", users + "firstName", 8, key),
                # The project's own update takes values.
                ("WRITES_COLUMN", "More.own", users + "firstName", 10, access),
                (
                    "WRITES_COLUMN",
                    "UserService.add",
                    users + "email_address",
                    7,
                    access,
                ),
                ("WRITES_COLUMN", "UserService.add", users + "roleId", 7, key),
                ("WRITES_COLUMN", "UserService.change", users + "firstName", 8, key),
                # A saved entity object writes every column it maps.
                ("WRITES_COLUMN", "UserService.keep", users + "createdAt", 10, key),
                (
                    "WRITES_COLUMN",
                    "UserService.keep",
                    users + "email_address",
                    10,
                    key,
                ),
                ("WRITES_COLUMN", "UserService.keep", users + "firstName", 10, key),
                ("WRITES_COLUMN", "UserService.keep", users + "id", 10, key),
                ("WRITES_COLUMN", "UserService.keep", users + "roleId", 10, key),
                ("WRITES_COLUMN", "UserService.rename", users + "firstName", 6, access),
            ],
        )
        # Roles has no migration: its columns are declared by the entity.
        self.assertEqual(
            sorted(e[2] for e in edges if e[4] == "typeorm-column"),
            [roles + "id", roles + "name"],
        )
        resolved = {
            r.source_match["qualified_name"].split("::")[-2]: r.properties.get(
                "columns_resolved"
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES")
        }
        # A select limits byEmail's row; find with a variable is not read.
        self.assertEqual(
            resolved,
            {
                "More.built": True,
                "More.managed": True,
                "More.named": False,
                "UserService.byEmail": True,
                "UserService.add": True,
                "UserService.change": True,
                "UserService.dynamic": False,
                "UserService.keep": True,
                "scoped": False,
            },
        )
        metrics = output.metadata.custom_metrics["typeorm_columns"]
        self.assertEqual(metrics["columns"], 7)
        self.assertEqual(metrics["columns_declared"], 2)


def _pypi():
    """pip and the package index reachable: the engine installs the Django
    release a project declares to run its naming."""
    try:
        return (
            subprocess.run(
                [sys.executable, "-m", "pip", "index", "versions", "Django"],
                capture_output=True,
                timeout=60,
            ).returncode
            == 0
        )
    except (OSError, subprocess.SubprocessError):
        return False


PYPI = _pypi()


@unittest.skipUnless(
    PYPI, "Django's naming is installed with pip from the package index"
)
class DjangoColumnTests(unittest.TestCase):
    """Django model fields: columns by Django's own naming, attribute
    accesses through the index, lookups and field names by the model."""

    def index(self, directory):
        import deepthought
        from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

        models = "scip-python python site 0 `blog.models`/"
        documents = {
            "blog/models.py": [
                (1, "Stamped", models + "Stamped#", True),
                (2, "created", models + "Stamped#created.", True),
                (5, "Author", models + "Author#", True),
                (6, "name", models + "Author#name.", True),
                (7, "Post", models + "Post#", True),
                (8, "author", models + "Post#author.", True),
                (9, "title", models + "Post#title.", True),
                (11, "Tag", models + "Tag#", True),
                (13, "Comment", models + "Comment#", True),
                (14, "post", models + "Comment#post.", True),
                (15, "body", models + "Comment#body.", True),
            ],
            "blog/views.py": [
                (1, "Author", models + "Author#", False),
                (1, "Post", models + "Post#", False),
                (3, "Post", models + "Post#", False),
                (5, "title", models + "Post#title.", False),
                (6, "author", models + "Post#author.", False),
                (6, "name", models + "Author#name.", False),
                (8, "Post", models + "Post#", False),
                (10, "Author", models + "Author#", False),
                (12, "Post", models + "Post#", False),
                (14, "Post", models + "Post#", False),
                (17, "title", models + "Post#title.", False),
                (18, "Post", models + "Post#", False),
                (20, "Post", models + "Post#", False),
                (22, "Post", models + "Post#", False),
            ],
        }
        index = wire.Index()
        index.metadata.tool_info.name = "scip-python"
        index.metadata.tool_info.version = "0.6.8"
        for path, occurrences in documents.items():
            lines = DJANGO_COLUMNS[path].split("\n")
            document = index.documents.add(relative_path=path)
            for line, text, symbol, definition in occurrences:
                column = lines[line].index(text)
                document.occurrences.add(
                    symbol=symbol,
                    range=[line, column, column + len(text)],
                    symbol_roles=wire.Definition if definition else 0,
                )
        path = Path(directory) / ".index.scip"
        path.write_bytes(index.SerializeToString())
        return deepthought.ingest_scip(path, repository_id="r"), "sha256:test"

    def test_django_queries_read_the_tables_of_the_relations_they_load(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, DJANGO_COLUMNS)
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["python"], scip_indexes=[self.index(directory)]
                )
            )
        # select_related and prefetch_related load each model a path walks
        # to, through forward and reverse relations.
        self.assertEqual(
            sorted(
                (
                    r.source_match["qualified_name"].split("::")[-2],
                    r.target_match["qualified_name"].split("::db-table::")[-1],
                    r.properties["relation"],
                )
                for r in output.relationships
                if r.properties.get("rule_id") == "data-contracts.django-relation-load"
            ),
            [
                ("loaded", "blog_author", "author"),
                ("loaded", "blog_comment", "notes"),
                ("loaded", "blog_post", "author__post"),
            ],
        )

    def test_django_columns(self):
        self.maxDiff = None
        with tempfile.TemporaryDirectory() as directory:
            write(directory, DJANGO_COLUMNS)
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["python"], scip_indexes=[self.index(directory)]
                )
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].split("::db-table::")[-1],
                r.properties.get("line"),
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type in ("READS_COLUMN", "WRITES_COLUMN", "HAS_COLUMN")
        )
        self.assertEqual(
            sorted(e[2] for e in edges if e[0] == "HAS_COLUMN"),
            [
                "blog_author::column::created",
                "blog_author::column::full_name",
                "blog_author::column::id",
                "blog_comment::column::body",
                "blog_comment::column::id",
                "blog_comment::column::post_id",
                "blog_post::column::author_id",
                "blog_post::column::created",
                "blog_post::column::id",
                "blog_post::column::title",
                "blog_tag::column::label",
            ],
        )
        # A ForeignKey is the table's foreign key, in Django's own column,
        # to the related table's primary key.
        self.assertEqual(
            sorted(
                (
                    r.source_match["qualified_name"].split("::db-table::")[-1],
                    r.target_match["qualified_name"].split("::db-table::")[-1],
                    tuple(r.properties["columns"]),
                    tuple(r.properties["referenced_columns"]),
                    r.properties["rule_id"],
                )
                for r in output.relationships
                if r.type == "REFERENCES_TABLE"
            ),
            [
                (
                    "blog_comment",
                    "blog_post",
                    ("post_id",),
                    ("id",),
                    "data-contracts.django-foreign-key",
                ),
                (
                    "blog_post",
                    "blog_author",
                    ("author_id",),
                    ("id",),
                    "data-contracts.django-foreign-key",
                ),
            ],
        )
        # The class whose field is the column holds it; an abstract base's
        # field is each inheriting table's column. Implicit ids have no field.
        self.assertEqual(
            sorted(
                (
                    r.source_match["qualified_name"].split("::")[-2],
                    r.target_match["qualified_name"].split("::db-table::")[-1],
                    r.properties["field"],
                )
                for r in output.relationships
                if r.type == "MAPS_COLUMN"
            ),
            [
                ("Author", "blog_author::column::full_name", "name"),
                ("Comment", "blog_comment::column::body", "body"),
                ("Comment", "blog_comment::column::post_id", "post"),
                ("Post", "blog_post::column::author_id", "author"),
                ("Post", "blog_post::column::title", "title"),
                ("Stamped", "blog_author::column::created", "created"),
                ("Stamped", "blog_post::column::created", "created"),
                ("Tag", "blog_tag::column::label", "label"),
            ],
        )
        author, post = "blog_author::column::", "blog_post::column::"
        comment = "blog_comment::column::"
        key, access = "django-column-key", "django-scip-column-access"
        self.assertEqual(
            [e for e in edges if e[0] != "HAS_COLUMN"],
            [
                ("READS_COLUMN", "build", post + "title", 13, key),
                ("READS_COLUMN", "counts", author + "created", 11, key),
                ("READS_COLUMN", "counts", author + "full_name", 11, key),
                ("READS_COLUMN", "counts", author + "id", 11, key),
                ("READS_COLUMN", "counts", post + "author_id", 11, key),
                ("READS_COLUMN", "loaded", post + "author_id", 23, key),
                ("READS_COLUMN", "noted", comment + "body", 21, key),
                ("READS_COLUMN", "noted", comment + "post_id", 21, key),
                ("READS_COLUMN", "recent", author + "full_name", 4, key),
                ("READS_COLUMN", "recent", post + "author_id", 4, key),
                ("READS_COLUMN", "recent", post + "created", 4, key),
                ("READS_COLUMN", "recent", post + "title", 4, key),
                ("READS_COLUMN", "recent", post + "title", 4, key),
                ("READS_COLUMN", "rename", author + "full_name", 7, access),
                ("READS_COLUMN", "rename", post + "author_id", 7, access),
                ("READS_COLUMN", "tally", post + "title", 18, access),
                ("READS_COLUMN", "tally", post + "title", 19, key),
                ("READS_COLUMN", "tally", post + "title", 19, key),
                ("WRITES_COLUMN", "add", post + "author_id", 9, key),
                ("WRITES_COLUMN", "add", post + "title", 9, key),
                ("WRITES_COLUMN", "build", post + "author_id", 13, key),
                ("WRITES_COLUMN", "build", post + "title", 13, key),
                ("WRITES_COLUMN", "rename", post + "title", 6, access),
                ("WRITES_COLUMN", "tally", post + "title", 18, access),
                ("WRITES_COLUMN", "tally", post + "title", 19, key),
                ("WRITES_COLUMN", "touch", post + "title", 15, key),
            ],
        )
        resolved = sorted(
            (
                r.source_match["qualified_name"].split("::")[-2],
                r.type,
                r.properties.get("columns_resolved"),
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES")
            and r.properties["rule_id"] != "data-contracts.django-relation-load"
        )
        # values() names recent's columns; exists() reads no row; counts and
        # get_or_create return whole rows; touch filters by **kw.
        self.assertEqual(
            resolved,
            [
                ("add", "WRITES", True),
                ("counts", "READS", False),
                ("loaded", "READS", False),
                ("noted", "READS", True),
                ("recent", "READS", True),
                ("tally", "READS", False),
                ("tally", "WRITES", False),
                ("touch", "READS", False),
                ("touch", "WRITES", False),
            ],
        )


class SqlalchemyColumnTests(unittest.TestCase):
    """SQLAlchemy column attributes: columns by the name written, accesses
    through the index, filter_by/values keys and constructor keywords."""

    def index(self, directory):
        import deepthought
        from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

        m = "scip-python python site 0 `app.models`/"
        documents = {
            "app/models.py": [
                (4, "Stamped", m + "Stamped#", True, 0),
                (5, "created", m + "Stamped#created.", True, 0),
                (6, "User", m + "User#", True, 0),
                (6, "Stamped", m + "Stamped#", False, 0),
                (8, "id", m + "User#id.", True, 0),
                (9, "name", m + "User#name.", True, 0),
                (10, "email", m + "User#email.", True, 0),
                (12, "Post", m + "Post#", True, 0),
                (14, "id", m + "Post#id.", True, 0),
                (15, "author_id", m + "Post#author_id.", True, 0),
                (16, "title", m + "Post#title.", True, 0),
                (17, "Admin", m + "Admin#", True, 0),
                (17, "User", m + "User#", False, 0),
                (18, "level", m + "Admin#level.", True, 0),
                (19, "Solve", m + "Solve#", True, 0),
                (19, "Post", m + "Post#", False, 0),
                (21, "id", m + "Solve#id.", True, 0),
                (22, "author_id", m + "Solve#author_id.", True, 0),
            ],
            "app/views.py": [
                (1, "User", m + "User#", False, 0),
                (1, "Post", m + "Post#", False, 0),
                (1, "Admin", m + "Admin#", False, 0),
                (3, "User", m + "User#", False, 0),
                (5, "name", m + "User#name.", False, 0),
                (6, "created", m + "Stamped#created.", False, 0),
                (7, "email", m + "User#email.", False, 0),
                (9, "Post", m + "Post#", False, 0),
                (9, "Post", m + "Post#", False, 1),
                (9, "id", m + "Post#id.", False, 0),
                (10, "Post", m + "Post#", False, 0),
                (11, "User", m + "User#", False, 0),
                (11, "User", m + "User#", False, 1),
                (11, "email", m + "User#email.", False, 0),
                (13, "Post", m + "Post#", False, 0),
                (15, "User", m + "User#", False, 0),
                (15, "Post", m + "Post#", False, 0),
                (17, "Admin", m + "Admin#", False, 0),
                (19, "Solve", m + "Solve#", False, 0),
            ],
        }
        index = wire.Index()
        index.metadata.tool_info.name = "scip-python"
        index.metadata.tool_info.version = "0.6.8"
        for path, occurrences in documents.items():
            lines = SA_COLUMNS[path].split("\n")
            document = index.documents.add(relative_path=path)
            for line, text, symbol, definition, nth in occurrences:
                column = -1
                for _ in range(nth + 1):
                    column = lines[line].index(text, column + 1)
                document.occurrences.add(
                    symbol=symbol,
                    range=[line, column, column + len(text)],
                    symbol_roles=wire.Definition if definition else 0,
                )
        path = Path(directory) / ".index.scip"
        path.write_bytes(index.SerializeToString())
        return deepthought.ingest_scip(path, repository_id="r"), "sha256:test"

    def test_sqlalchemy_columns(self):
        self.maxDiff = None
        with tempfile.TemporaryDirectory() as directory:
            write(directory, SA_COLUMNS)
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["python"], scip_indexes=[self.index(directory)]
                )
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].split("::db-table::")[-1],
                r.properties.get("line"),
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type in ("READS_COLUMN", "WRITES_COLUMN", "HAS_COLUMN")
        )
        self.assertEqual(
            sorted(e[2] for e in edges if e[0] == "HAS_COLUMN"),
            [
                "posts::column::author_id",
                "posts::column::headline",
                "posts::column::id",
                "solves::column::author_id",
                "solves::column::id",
                "solves::column::password",
                "users::column::created",
                "users::column::email",
                "users::column::full_name",
                "users::column::id",
                "users::column::level",
            ],
        )
        # ForeignKey("table.column") on a column is the table's foreign key.
        self.assertEqual(
            sorted(
                (
                    r.source_match["qualified_name"].split("::db-table::")[-1],
                    r.target_match["qualified_name"].split("::db-table::")[-1],
                    tuple(r.properties["columns"]),
                    tuple(r.properties["referenced_columns"]),
                )
                for r in output.relationships
                if r.type == "REFERENCES_TABLE"
            ),
            [
                ("posts", "users", ("author_id",), ("id",)),
                ("solves", "posts", ("id",), ("id",)),
            ],
        )
        users, posts = "users::column::", "posts::column::"
        key, access = "sqlalchemy-column-key", "sqlalchemy-scip-column-access"
        self.assertEqual(
            [e for e in edges if e[0] != "HAS_COLUMN"],
            [
                ("READS_COLUMN", "admins", users + "level", 18, key),
                ("READS_COLUMN", "bulk", posts + "id", 10, access),
                ("READS_COLUMN", "find", users + "email", 4, key),
                ("READS_COLUMN", "find", users + "full_name", 4, key),
                ("READS_COLUMN", "rename", users + "created", 7, access),
                ("READS_COLUMN", "rename", users + "email", 8, access),
                ("READS_COLUMN", "solved", posts + "headline", 20, key),
                ("READS_COLUMN", "solved", "solves::column::author_id", 20, key),
                ("WRITES_COLUMN", "bulk", posts + "author_id", 10, key),
                ("WRITES_COLUMN", "bulk", posts + "headline", 10, key),
                ("WRITES_COLUMN", "bulk", posts + "headline", 11, key),
                ("WRITES_COLUMN", "bulk", users + "email", 12, access),
                ("WRITES_COLUMN", "make", posts + "author_id", 14, key),
                ("WRITES_COLUMN", "make", posts + "headline", 14, key),
                ("WRITES_COLUMN", "rename", users + "created", 7, access),
                ("WRITES_COLUMN", "rename", users + "full_name", 6, access),
            ],
        )


if __name__ == "__main__":
    unittest.main()


TYPED_REPOSITORY = {
    "db/package.json": json.dumps(
        {"name": "db", "private": True, "dependencies": {"typeorm": "0.3.28"}}
    ),
    "db/tsconfig.json": json.dumps(
        {
            "compilerOptions": {
                "experimentalDecorators": True,
                "strict": False,
                "target": "es2020",
                "module": "commonjs",
            },
            "include": ["src"],
        }
    ),
    "db/src/user.entity.ts": (
        'import { Column, Entity, PrimaryColumn } from "typeorm";\n'
        '@Entity("users")\n'
        "export class User {\n"
        "  @PrimaryColumn() id: string;\n"
        "  @Column() email: string;\n"
        "}\n"
    ),
    "db/src/user.service.ts": (
        'import { Repository } from "typeorm";\n'
        'import { User } from "./user.entity";\n'
        "export class UserService {\n"
        "  constructor(private readonly repo: Repository<User>) {}\n"
        "  async rename(id: string, email: string) {\n"
        "    await this.repo.save({ id, email });\n"
        "  }\n"
        "}\n"
    ),
    "db/go/go.mod": "module example.com/db\n\ngo 1.22\n",
    "db/go/store.go": (
        "package store\n\n"
        'import (\n\t"context"\n\t"database/sql"\n)\n\n'
        "type Store struct{ db *sql.DB }\n\n"
        "func (s *Store) Email(ctx context.Context, id string) *sql.Row {\n"
        '\treturn s.db.QueryRowContext(ctx, "SELECT email FROM users WHERE id = $1", id)\n'
        "}\n"
    ),
}


@unittest.skipUnless(
    NODE, "TypeORM's declarations are installed with npm from its registry"
)
@unittest.skipUnless(
    os.environ.get("DEEPTHOUGHT_SCIP_TYPESCRIPT"),
    "Provision the pinned scip-typescript",
)
class TypedRepositoryAcrossLanguagesTests(unittest.TestCase):
    def test_a_typed_repository_field_writes_the_table_a_nested_go_module_reads(
        self,
    ):
        # A fresh checkout: no node_modules. The indexer installs TypeORM
        # into a copy it removes; the checker typing this.repo's
        # Repository<User> installs its own. The Go module inside the
        # package reads the same table node.
        from deepthought.analysis.tools.scip.indexers import index_for_analysis

        def unchecked(root, files, modules):
            return GoFacts(uncovered=dict.fromkeys(files, "not_checked"))

        with (
            tempfile.TemporaryDirectory() as directory,
            tempfile.TemporaryDirectory() as scratch,
        ):
            write(directory, TYPED_REPOSITORY)
            _, indexes = index_for_analysis(
                directory, scratch, repository_id="r", languages=["typescript"]
            )
            self.assertFalse((Path(directory) / "db/node_modules").exists())
            with mock.patch(
                "deepthought.analysis.adapters.languages.go.facts.collect",
                side_effect=unchecked,
            ):
                output = asyncio.run(
                    DataContractTool(directory).analyze(
                        "r", languages=["typescript", "go"], scip_indexes=indexes
                    )
                )
        users = "r::db/package.json::db-table::users"
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES", "WRITES_COLUMN")
        )
        self.assertIn(("WRITES", "UserService.rename", users, "typeorm-scip"), edges)
        self.assertIn(("READS", "Store.Email", users, "go-sql"), edges)
        self.assertIn(
            (
                "WRITES_COLUMN",
                "UserService.rename",
                users + "::column::email",
                "typeorm-column-key",
            ),
            edges,
        )
        metrics = output.metadata.custom_metrics
        self.assertEqual(metrics["typeorm_scip"]["receiver_packages"], "installed")
        self.assertEqual(metrics["typeorm_scip"]["entity_unknown"], 0)


TYPEORM_NAMED = {
    "package.json": (
        '{"name": "app", "version": "1.0.0", "dependencies": {"typeorm": "0.3.28"}}\n'
    ),
    "tsconfig.json": (
        '{"compilerOptions": {"target": "es2020", "module": "commonjs", "strict": false, "experimentalDecorators": true}, "include": ["src"]}\n'
    ),
    "node_modules/typeorm/package.json": (
        '{"name": "typeorm", "version": "0.3.28", "types": "index.d.ts"}\n'
    ),
    "node_modules/typeorm/index.d.ts": (
        "export declare function Entity(name?: string): ClassDecorator;\n"
        "export type EntityTarget<E> = (new () => E) | string;\n"
        "export declare class Repository<E> {\n"
        "  find(): Promise<E[]>; save(e: any): Promise<any>; delete(c: any): Promise<any>;\n"
        "}\n"
        "export declare class EntityManager {\n"
        "  getRepository<E>(target: EntityTarget<E>): Repository<E>;\n"
        "}\n"
        "export declare class DataSource {\n"
        "  manager: EntityManager;\n"
        "  getRepository<E>(target: EntityTarget<E>): Repository<E>;\n"
        "}\n"
    ),
    "src/user.entity.ts": (
        "import { Entity } from 'typeorm';\n@Entity('users')\nexport class User {}\n"
    ),
    "src/account.entity.ts": (
        "import { Entity } from 'typeorm';\n"
        "@Entity('accounts')\n"
        "export class Account {}\n"
    ),
    "src/item.entity.ts": (
        "export class ItemEntity { id: string; }\n"
        "export class NoteEntity { id: string; }\n"
        "export class LoneEntity { id: string; }\n"
    ),
    "src/scoped-source.ts": (
        "import { DataSource, EntityTarget, Repository } from 'typeorm';\n"
        "export class ScopedSource extends DataSource {\n"
        "  override getRepository<E>(target: EntityTarget<E>): Repository<E> {\n"
        "    return this.manager.getRepository(target);\n"
        "  }\n"
        "}\n"
    ),
    "src/scoped-repository.ts": (
        "import { Repository } from 'typeorm';\n"
        "export class ScopedRepository<E> extends Repository<E> {\n"
        "  override async find(): Promise<E[]> { return []; }\n"
        "  override async save(e: any): Promise<any> { return e; }\n"
        "}\n"
        "export class AuditedRepository<E> extends ScopedRepository<E> {\n"
        "  override async delete(c: any): Promise<any> { return c; }\n"
        "  async label(): Promise<string> { return 'audited'; }\n"
        "}\n"
    ),
    "src/manager.ts": (
        "import { Repository } from 'typeorm';\n"
        "import { ScopedSource } from './scoped-source';\n"
        "export class ScopedManager {\n"
        "  constructor(private source: ScopedSource) {}\n"
        "  async getRepository<T>(scope: string, entity: { name: string } | string): Promise<Repository<T>> {\n"
        "    let name: string;\n"
        "    if (typeof entity === 'string') {\n"
        "      name = entity;\n"
        "    } else {\n"
        "      name = entity.name;\n"
        "    }\n"
        "    return this.source.getRepository<T>(name);\n"
        "  }\n"
        "  label<T>(scope: string, text: string): string { return scope + text; }\n"
        "}\n"
    ),
    "src/item.service.ts": (
        "import { DataSource } from 'typeorm';\n"
        "import { ScopedManager } from './manager';\n"
        "import { ItemEntity, NoteEntity, LoneEntity } from './item.entity';\n"
        "import { AuditedRepository } from './scoped-repository';\n"
        "export class ItemService {\n"
        "  constructor(private manager: ScopedManager, private ds: DataSource) {}\n"
        "  async list(scope: string) {\n"
        "    const repo = await this.manager.getRepository<ItemEntity>(scope, 'item');\n"
        "    return repo.find();\n"
        "  }\n"
        "  async add(scope: string, item: ItemEntity) {\n"
        "    const repo = await this.manager.getRepository<ItemEntity>(scope, 'item');\n"
        "    return repo.save(item);\n"
        "  }\n"
        "  notes() { return this.ds.getRepository<NoteEntity>('noteRecord').find(); }\n"
        "  accounts() { return this.ds.getRepository('Account').find(); }\n"
        "  keep(a: any) { return this.ds.getRepository('accounts').save(a); }\n"
        "  unknown() { return this.ds.getRepository('Nothing').find(); }\n"
        "  lone(scope: string) { return this.manager.label<LoneEntity>(scope, 'lone'); }\n"
        "  async held(scope: string) {\n"
        "    const repo = await this.manager.getRepository(scope, 'Account');\n"
        "    return repo.find();\n"
        "  }\n"
        "  async passed(scope: string) {\n"
        "    const repo = await this.manager.getRepository(scope, 'Account');\n"
        "    return this.keep(repo);\n"
        "  }\n"
        "  async drafts(repo: AuditedRepository<NoteEntity>) {\n"
        "    await repo.find();\n"
        "    await repo.label();\n"
        "    return repo.delete({});\n"
        "  }\n"
        "}\n"
    ),
}


@unittest.skipUnless(
    NODE, "TypeORM's naming strategy is installed with npm from its registry"
)
@unittest.skipUnless(
    os.environ.get("DEEPTHOUGHT_SCIP_TYPESCRIPT"),
    "Provision the pinned scip-typescript",
)
class TypeormNamedEntityTests(unittest.TestCase):
    def test_an_entity_named_as_text_through_wrappers_gets_its_table(self):
        # A class with no @Entity, named as text where TypeORM takes an
        # entity target: through a project wrapper whose parameter reaches
        # a subclass's getRepository(target: EntityTarget<E>), and directly
        # at TypeORM's own getRepository. Without a type argument the text
        # is looked up as TypeORM does: an entity's class name or table.
        # Text given to a parameter that reaches no target (label) names
        # nothing. A repository kept in a variable is read or written as the
        # methods later called on it say (held: find reads); one handed on
        # (passed) is used in a way not seen here: both.
        from deepthought.analysis.tools.scip.indexers import index_for_analysis

        with (
            tempfile.TemporaryDirectory() as directory,
            tempfile.TemporaryDirectory() as scratch,
        ):
            write(directory, TYPEORM_NAMED)
            _, indexes = index_for_analysis(
                directory, scratch, repository_id="r", languages=["typescript"]
            )
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["typescript"], scip_indexes=indexes
                )
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES", "MAPS_TO")
        )
        self.assertEqual(
            edges,
            [
                ("MAPS_TO", "Account", "accounts", "typeorm-entity-name"),
                ("MAPS_TO", "ItemEntity", "item", "typeorm-named-entity"),
                ("MAPS_TO", "NoteEntity", "note_record", "typeorm-named-entity"),
                ("MAPS_TO", "User", "users", "typeorm-entity-name"),
                ("READS", "ItemService.accounts", "accounts", "typeorm-entity-text"),
                ("READS", "ItemService.drafts", "note_record", "typeorm-scip"),
                ("READS", "ItemService.held", "accounts", "typeorm-entity-text"),
                ("READS", "ItemService.list", "item", "typeorm-scip"),
                ("READS", "ItemService.notes", "note_record", "typeorm-scip"),
                ("READS", "ItemService.passed", "accounts", "typeorm-entity-text"),
                ("WRITES", "ItemService.add", "item", "typeorm-scip"),
                ("WRITES", "ItemService.drafts", "note_record", "typeorm-scip"),
                ("WRITES", "ItemService.keep", "accounts", "typeorm-entity-text"),
                ("WRITES", "ItemService.passed", "accounts", "typeorm-entity-text"),
            ],
        )
        named = output.metadata.custom_metrics["name_texts"]
        self.assertEqual(named["classes"], 2)
        self.assertEqual(named["linked"], 2)
        # A text no entity has (Nothing) links nothing.
        self.assertEqual(named["text_linked"], 4)
        self.assertEqual(named["text_not_an_entity"], 1)


GO_TABLE_TEXTS = {
    "go.mod": (
        "module example.com/app\n"
        "\n"
        "go 1.22\n"
        "\n"
        "require xorm.io/xorm v1.4.1\n"
        "\n"
        "replace xorm.io/xorm => ./xorm\n"
    ),
    "xorm/go.mod": ("module xorm.io/xorm\n\ngo 1.22\n"),
    "xorm/xorm.go": (
        "package xorm\n"
        "\n"
        "type Engine struct{}\n"
        "type Session struct{}\n"
        "\n"
        "func (e *Engine) Table(nameOrBean any) *Session { return &Session{} }\n"
        "func (s *Session) Table(nameOrBean any) *Session { return s }\n"
        "func (s *Session) Cols(columns ...string) *Session { return s }\n"
        "func (s *Session) Where(query any, args ...any) *Session { return s }\n"
        "func (s *Session) Exist(bean ...any) (bool, error) { return false, nil }\n"
        "func (s *Session) Find(rows any) error { return nil }\n"
        "func (s *Session) Count(bean ...any) (int64, error) { return 0, nil }\n"
        "func (s *Session) Delete(bean ...any) (int64, error) { return 0, nil }\n"
    ),
    "db/engine.go": (
        "package db\n"
        "\n"
        'import "xorm.io/xorm"\n'
        "\n"
        "var x *xorm.Engine\n"
        "\n"
        "// IsTableNotEmpty reports whether the table holds a row.\n"
        "func IsTableNotEmpty(beanOrTableName any) (bool, error) {\n"
        "\treturn x.Table(beanOrTableName).Exist()\n"
        "}\n"
        "\n"
        "// FindIDs reads the ids of a table.\n"
        "func FindIDs(tableName, column string) ([]int64, error) {\n"
        "\tids := make([]int64, 0)\n"
        "\terr := x.Table(tableName).Cols(column).Find(&ids)\n"
        "\treturn ids, err\n"
        "}\n"
        "\n"
        "// Wipe deletes every row of a table, through FindIDs's helper.\n"
        "func Wipe(name string) error {\n"
        '\t_, err := x.Table(name).Where("1=1").Delete(struct{}{})\n'
        "\treturn err\n"
        "}\n"
        "\n"
        "// Count counts the rows directly.\n"
        "func Count() (int64, error) {\n"
        '\treturn x.Table("audit_log").Count()\n'
        "}\n"
        "\n"
        "// Held counts the rows through a held, reassigned session.\n"
        "func Held(id int64) (int64, error) {\n"
        '\tsess := x.Table("issue")\n'
        "\tif id > 0 {\n"
        '\t\tsess = sess.Where("id > ?", id)\n'
        "\t}\n"
        "\treturn sess.Count()\n"
        "}\n"
        "\n"
        "// Passed hands its session on: unknown use.\n"
        "func Passed() error {\n"
        '\tsess := x.Table("label")\n'
        "\treturn use(sess)\n"
        "}\n"
        "\n"
        "func use(s *xorm.Session) error { return nil }\n"
        "\n"
        "// Filtered hands its session to a helper that only adds a\n"
        "// condition, then counts.\n"
        "func Filtered() (int64, error) {\n"
        '\tsess := x.Table("milestone")\n'
        "\tfilter(sess, 3)\n"
        "\treturn sess.Count()\n"
        "}\n"
        "\n"
        'func filter(s *xorm.Session, n int) { s.Where("n > ?", n) }\n'
        "\n"
        "// Searched hands its session to a helper that reads through it.\n"
        "func Searched() ([]int64, error) {\n"
        '\tsess := x.Table("package_version")\n'
        "\treturn find(sess)\n"
        "}\n"
        "\n"
        "func find(s *xorm.Session) ([]int64, error) {\n"
        "\tids := make([]int64, 0)\n"
        "\treturn ids, s.Find(&ids)\n"
        "}\n"
        "\n"
        "// Sized points a session it already holds at a table, then reads.\n"
        "func Sized() ([]int64, error) {\n"
        "\tsess := x.Table(nil)\n"
        '\tsess.Cols("id").Table("lfs_object")\n'
        "\tids := make([]int64, 0)\n"
        "\treturn ids, sess.Find(&ids)\n"
        "}\n"
        "\n"
        "// Purged hands its session to a helper that deletes through it.\n"
        "func Purged() error {\n"
        '\tsess := x.Table("tmp_row")\n'
        "\treturn drop(sess)\n"
        "}\n"
        "\n"
        "func drop(s *xorm.Session) error {\n"
        "\t_, err := s.Delete(struct{}{})\n"
        "\treturn err\n"
        "}\n"
        "\n"
        "// Label names nothing stored.\n"
        'func Label(name string) string { return "label:" + name }\n'
    ),
    "svc/svc.go": (
        "package svc\n"
        "\n"
        'import "example.com/app/db"\n'
        "\n"
        "func HasRepos() bool {\n"
        '\tok, _ := db.IsTableNotEmpty("repository")\n'
        "\treturn ok\n"
        "}\n"
        "\n"
        "func Watched() []int64 {\n"
        '\tids, _ := db.FindIDs("watch", "repo_id")\n'
        "\treturn ids\n"
        "}\n"
        "\n"
        "func purge(table string) error { return db.Wipe(table) }\n"
        "\n"
        'func PurgeStars() error { return purge("star") }\n'
        "\n"
        'func Tag() string { return db.Label("nope") }\n'
    ),
}


class GoTableTextTests(unittest.TestCase):
    def test_a_table_named_through_helpers_is_read_or_written_by_the_caller(self):
        # xorm's Table takes a table name: the helpers' parameters pass their
        # callers' texts on to it (through two helpers for star), and the
        # chain after Table says whether the table is read or written. A
        # text that reaches no Table (Label) names nothing.
        from deepthought.analysis.tools.scip import indexers
        from deepthought.analysis.tools.scip.indexers import index_for_analysis

        if not indexers.locate(indexers.INDEXERS["scip-go"]):
            self.skipTest("Install scip-go")
        with (
            tempfile.TemporaryDirectory() as directory,
            tempfile.TemporaryDirectory() as scratch,
        ):
            write(directory, GO_TABLE_TEXTS)
            _, indexes = index_for_analysis(
                directory, scratch, repository_id="r", languages=["go"]
            )
            output = asyncio.run(
                DataContractTool(directory).analyze(
                    "r", languages=["go"], scip_indexes=indexes
                )
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["rule_id"].split(".", 1)[1],
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES")
        )
        self.assertEqual(
            edges,
            [
                ("READS", "Count", "audit_log", "table-name-text"),
                ("READS", "Filtered", "milestone", "table-name-text"),
                ("READS", "HasRepos", "repository", "table-name-text"),
                ("READS", "Held", "issue", "table-name-text"),
                ("READS", "Passed", "label", "table-name-text"),
                ("READS", "Searched", "package_version", "table-name-text"),
                ("READS", "Sized", "lfs_object", "table-name-text"),
                ("READS", "Watched", "watch", "table-name-text"),
                ("WRITES", "Passed", "label", "table-name-text"),
                ("WRITES", "PurgeStars", "star", "table-name-text"),
                ("WRITES", "Purged", "tmp_row", "table-name-text"),
            ],
        )
        self.assertEqual(output.metadata.custom_metrics["name_texts"]["texts"], 10)


@unittest.skipUnless(GO, "Install the go grammar")
class GoQueryFieldTests(unittest.TestCase):
    """A struct whose field tags name a repository's named queries is a
    query table: code that reads one of its fields runs that query."""

    QUERIES = b"""-- name: get-user
SELECT * FROM users WHERE id = $1;

-- name: add-user
INSERT INTO users (name) VALUES ($1);

-- name: list-orders
SELECT * FROM orders;
"""
    SOURCE = b"""package app

type Queries struct {
	GetUser    *sqlx.Stmt `query:"get-user"`
	AddUser    *sqlx.Stmt `query:"add-user"`
	ListOrders string     `db:"list-orders" json:"orders"`
	Other      int        `json:"get-user"`
}

type Lonely struct {
	GetUser *sqlx.Stmt `query:"get-user"`
}

type Plain struct {
	GetUser int
}

func load(q *Queries, p Plain) {
	q.GetUser.Get(&u, 1)
	db.Select(&o, q.ListOrders)
	_ = p.GetUser
}
"""

    def _found(self, sites):
        from deepthought.analysis.tools.data_contracts.tables import (
            extract_go_query_field_uses,
            go_query_fields,
        )
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        queries = {}
        for q in extract_sql_queries("queries/app.sql", self.QUERIES):
            queries.setdefault(q.name, []).append(q)
        # Another package's queries file reuses a name: the nearer one wins.
        for q in extract_sql_queries(
            "other/queries.sql", b"-- name: get-user\nSELECT * FROM admins;\n"
        ):
            queries.setdefault(q.name, []).append(q)
        tree = make_parser("go", ".go").parse(self.SOURCE)
        fields = go_query_fields(tree, self.SOURCE, "queries/app.go", queries)
        uses = extract_go_query_field_uses(
            tree, self.SOURCE, "queries/app.go", [], fields, sites
        )
        return fields, uses

    def test_fields_of_a_query_table(self):
        fields, _ = self._found(lambda *_: ())
        # Three fields name a query (the Other field's json name happens to
        # be a query's name too: two values, one query, so it counts); the
        # struct with one such field is not a query table.
        self.assertEqual(
            sorted((line, column, q.name) for (_, line, column), q in fields.items()),
            [
                (4, 1, "get-user"),
                (5, 1, "add-user"),
                (6, 1, "list-orders"),
                (7, 1, "get-user"),
            ],
        )

    def test_reads_of_a_field_run_its_query(self):
        def sites(file, line, column):
            # What the index resolves each selector to.
            return {
                (19, 3): (("queries/app.go", 4, 1),),
                (20, 17): (("queries/app.go", 6, 1),),
                (21, 7): (("queries/app.go", 15, 1),),
            }.get((line, column), ())

        _, uses = self._found(sites)
        self.assertEqual(
            [(u.how, u.line, u.statement.reads, u.statement.writes) for u in uses],
            [
                ("query-field", 19, ("users",), ()),
                ("query-field", 20, ("orders",), ()),
            ],
        )


class SqlFileQueryTests(unittest.TestCase):
    def test_named_queries(self):
        found = extract_sql_queries(
            "queries/users.sql",
            b"""-- name: get-users
-- All users.
select * from users where id = :id

-- name: add-user!
insert into users (name) values (:name)

-- name: GetAuthor :one
SELECT a.* FROM authors a JOIN books b ON b.author_id = a.id WHERE b.id = $1;

-- :name purge :! :n
delete from sessions where created < now();

--name:archive<!
insert into archive select * from sessions;
""",
        )
        self.assertEqual(
            [(q.name, q.line, q.statement.reads, q.statement.writes) for q in found],
            [
                ("get-users", 3, ("users",), ()),
                ("add-user", 6, (), ("users",)),
                ("GetAuthor", 9, ("authors", "books"), ()),
                ("purge", 12, (), ("sessions",)),
                ("archive", 15, ("sessions",), ("archive",)),
            ],
        )

    def test_unnamed_statements_and_ddl(self):
        found = extract_sql_queries(
            "seed.sql",
            b"CREATE TABLE t (id int);\nINSERT INTO t VALUES (1);\n"
            b"INSERT INTO t VALUES (2);\n",
        )
        self.assertEqual(
            [(q.name, q.line, q.statement.writes) for q in found],
            [(None, 2, ("t",)), (None, 3, ("t",))],
        )

    def test_the_file_reads_and_writes_its_tables(self):
        with tempfile.TemporaryDirectory() as directory:
            write(
                directory,
                {
                    "schema.sql": "CREATE TABLE users (id int, name text);\n",
                    "queries/users.sql": (
                        "-- name: get-user\nselect name from users where id = :id;\n"
                        "-- name: rename\nupdate users set name = :n where id = :id;\n"
                        "-- name: rename-again\nupdate users set name = :n;\n"
                    ),
                },
            )
            output = asyncio.run(DataContractTool(directory).analyze("r"))
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[1],
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties.get("statement"),
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES")
        )
        self.assertEqual(
            edges,
            [
                (
                    "READS",
                    "queries/users.sql",
                    "users",
                    "get-user",
                    "data-contracts.sql-file-query",
                ),
                (
                    "WRITES",
                    "queries/users.sql",
                    "users",
                    "rename",
                    "data-contracts.sql-file-query",
                ),
                (
                    "WRITES",
                    "queries/users.sql",
                    "users",
                    "rename-again",
                    "data-contracts.sql-file-query",
                ),
            ],
        )


QUERY_LIBRARY = {
    "schema.sql": "CREATE TABLE users (id int, name text);\n"
    "CREATE TABLE audit (id int);\nCREATE TABLE jobs (id int);\n",
    "app/db/sql/users.sql": "-- name: get-user^\nselect name from users;\n"
    "-- name: rename!\nupdate users set name = :n;\n",
    "app/db/sql/admin/audit.sql": "--name:log_event!\ninsert into audit values (1);\n",
    "pg/jobs.sql": "-- :name next_job :1\nselect * from jobs;\n",
    "app/db/paths.py": "import os\n\n"
    "HERE = os.path.dirname(os.path.abspath(__file__))\n",
    "app/db/queries.py": """import os
import aiosql
from app.db.paths import HERE

queries = aiosql.from_path(os.path.join(HERE, "sql"), "asyncpg")
""",
    "app/repo.py": """from app.db.queries import queries as q


async def find(conn):
    user = await q.get_user(conn)
    await q.admin.log_event(conn)
    await q.missing(conn)
    return user, q.rename.sql
""",
    "app/jobs/worker.py": """import pugsql


class Worker:
    def __init__(self):
        self.queries = pugsql.module("pg/")
        self.queries.connect("postgresql://")

    def take(self):
        return self.queries.next_job()


def other(queries):
    return queries.get_user()
""",
}


@unittest.skipUnless(PYTHON, "tree-sitter Python grammar is not installed")
class QueryLibraryTests(unittest.TestCase):
    def test_calls_of_loaded_queries_reach_their_tables(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, QUERY_LIBRARY)
            output = asyncio.run(DataContractTool(directory).analyze("r"))
        rule = "data-contracts.query-library-call"
        edges = sorted(
            (
                r.type,
                r.target_match["qualified_name"].rsplit("::", 1)[1],
                r.properties["line"],
            )
            for r in output.relationships
            if r.type in ("READS", "WRITES") and r.properties["rule_id"] == rule
        )
        # q.missing and connect() name no query; other() takes a parameter.
        self.assertEqual(
            edges,
            [
                ("READS", "jobs", 10),
                ("READS", "users", 5),
                ("WRITES", "audit", 6),
                ("WRITES", "users", 8),
            ],
        )
        sources = {
            r.source_match["qualified_name"]
            for r in output.relationships
            if r.properties.get("rule_id") == rule
        }
        self.assertTrue(all("app/repo.py" in s or "worker.py" in s for s in sources))


ALEMBIC = {
    "migrations/env.py": "from alembic import context\n",
    # The second revision sorts first by name: the chain orders them.
    "migrations/versions/a1_more.py": """from alembic import op
import sqlalchemy as sa

revision = "b2"
down_revision = "a1"


def upgrade():
    op.add_column("users", sa.Column("bio", sa.Text))
    op.rename_table("posts", "articles")
    op.alter_column("articles", "title", new_column_name="headline")
    op.drop_table("drafts")


def downgrade():
    op.drop_table("users")
""",
    "migrations/versions/z9_init.py": """from alembic import op
import sqlalchemy as sa

revision = "a1"
down_revision = None


def create_users():
    op.create_table(
        "users",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("email", sa.Text),
    )


def upgrade():
    create_users()
    op.create_table("posts", sa.Column("id", sa.Integer), sa.Column("title", sa.Text))
    op.create_table("drafts", sa.Column("id", sa.Integer), *timestamps())


def downgrade():
    op.drop_table("posts")
""",
}


ALEMBIC_KEYS = {
    "migrations/versions/a1_init.py": """from alembic import op
import sqlalchemy as sa

revision = "a1"
down_revision = None


def upgrade():
    op.create_table("users", sa.Column("id", sa.Integer, primary_key=True))
    op.create_table(
        "posts",
        sa.Column("id", sa.Integer),
        sa.Column("author_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE")),
        sa.Column("editor_id", sa.Integer),
        sa.ForeignKeyConstraint(["editor_id"], ["users.id"]),
    )
    op.create_table("drafts", sa.Column("id", sa.Integer), sa.Column("post_id", sa.ForeignKey("posts.id")))
""",
    "migrations/versions/b2_more.py": """from alembic import op
import sqlalchemy as sa

revision = "b2"
down_revision = "a1"


def upgrade():
    op.create_table("tags", sa.Column("id", sa.Integer))
    op.create_foreign_key("fk_tags_posts", "tags", "posts", ["id"], ["id"])
    op.create_foreign_key("fk_gone", "posts", "tags", ["id"], ["id"])
    op.drop_constraint("fk_gone", "posts", type_="foreignkey")
    op.drop_table("drafts")


def downgrade():
    op.create_foreign_key("fk_down", "users", "tags", ["id"], ["id"])
""",
}


class AlembicTests(unittest.TestCase):
    def test_foreign_keys_replay_with_their_drops(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, ALEMBIC_KEYS)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["python"])
            )
        keys = sorted(
            (
                r.source_match["qualified_name"].rsplit("::", 1)[-1],
                r.target_match["qualified_name"].rsplit("::", 1)[-1],
                tuple(r.properties["columns"]),
                tuple(r.properties["referenced_columns"]),
                r.properties.get("on_delete"),
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type == "REFERENCES_TABLE"
        )
        rule = "data-contracts.code-foreign-key"
        # Dropped by name, dropped with its table, or made by downgrade():
        # not kept.
        self.assertEqual(
            keys,
            [
                ("posts", "users", ("author_id",), ("id",), "CASCADE", rule),
                ("posts", "users", ("editor_id",), ("id",), None, rule),
                ("tags", "posts", ("id",), ("id",), None, rule),
            ],
        )

    def test_revisions_replay_in_chain_order(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, ALEMBIC)
            output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["python"])
            )
        tables = {
            n.properties["name"]: n.properties.get("columns_read")
            for n in output.nodes
            if "DbTable" in n.labels
        }
        self.assertEqual(tables, {"articles": True, "users": True})
        columns = sorted(
            n.properties["name"] for n in output.nodes if "DbColumn" in n.labels
        )
        self.assertEqual(
            columns,
            [
                "articles.headline",
                "articles.id",
                "users.bio",
                "users.email",
                "users.id",
            ],
        )
        rules = {
            r.properties["rule_id"]
            for r in output.relationships
            if r.type == "DECLARES"
        }
        self.assertEqual(
            rules,
            {"data-contracts.alembic-create-table", "data-contracts.alembic-column"},
        )
        # Python files keep the File node their own reader gives them.
        self.assertFalse(
            any(
                "File" in n.labels and n.properties.get("language") == "sql"
                for n in output.nodes
            )
        )
