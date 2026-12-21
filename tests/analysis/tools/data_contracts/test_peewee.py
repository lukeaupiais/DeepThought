"""peewee: model classes map to their tables and columns, and queries
through a model class or instance read and write them."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.data_contracts.tables import peewee_table_name
from deepthought.analysis.tools.data_contracts.tool import DataContractTool

READY = importlib.util.find_spec("tree_sitter_python")

FILES = {
    "app/models.py": """
import peewee as pw
from peewee import *
from playhouse.sqlite_ext import FTS5Model, SearchField

db = SqliteDatabase(None)


class Base(Model):
    class Meta:
        database = db


class UserAccount(Base):
    email = CharField(unique=True)
    full_name = pw.CharField(column_name="name")


class Note(Base):
    owner = ForeignKeyField(UserAccount, backref="notes")
    body = TextField()
    tags = ManyToManyField(UserAccount)

    class Meta:
        table_name = "notes"


class NoteIndex(FTS5Model):
    content = SearchField()


class Snake(Base):
    code = CharField(primary_key=True)

    class Meta:
        legacy_table_names = False
""",
    "app/views.py": """
from app.models import Note, UserAccount


def find(email):
    return UserAccount.get(UserAccount.email == email)


def notes_of(user):
    return (
        Note.select(Note.body)
        .join(UserAccount)
        .where(UserAccount.full_name == user)
    )


def add(user, text):
    note = Note.create(owner=user, body=text)
    note.save()
    UserAccount.update({UserAccount.full_name: text}).execute()
    return note
""",
}


class NamingTests(unittest.TestCase):
    def test_default_table_names(self):
        self.assertEqual(peewee_table_name("UserAccount"), "useraccount")
        self.assertEqual(peewee_table_name("UserAccount", False), "user_account")
        self.assertEqual(peewee_table_name("HTTPLog", False), "http_log")


@unittest.skipUnless(READY, "Install the python grammar")
class PeeweeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as directory:
            for name, text in FILES.items():
                path = Path(directory) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            cls.output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["python"])
            )

    def edges(self, *kinds):
        return sorted(
            {
                (
                    r.type,
                    r.source_match["qualified_name"].split("::")[-2],
                    r.target_match["qualified_name"].split("::db-table::")[1],
                )
                for r in self.output.relationships
                if r.type in kinds and "peewee-" in str(r.properties)
            }
        )

    def test_models_map_to_tables(self):
        self.assertEqual(
            sorted(e[2] for e in self.edges("MAPS_TO")),
            ["noteindex", "notes", "snake", "useraccount"],
        )

    def test_columns(self):
        columns = sorted(
            r.target_match["qualified_name"].split("::db-table::")[1]
            for r in self.output.relationships
            if r.type == "HAS_COLUMN" and "peewee-" in str(r.properties)
        )
        self.assertEqual(
            columns,
            [
                "noteindex::column::content",
                "notes::column::body",
                "notes::column::id",
                "notes::column::owner_id",
                "snake::column::code",
                "useraccount::column::email",
                "useraccount::column::id",
                "useraccount::column::name",
            ],
        )

    def test_queries(self):
        self.assertEqual(
            self.edges("READS", "WRITES"),
            [
                ("READS", "find", "useraccount"),
                ("READS", "notes_of", "notes"),
                ("READS", "notes_of", "useraccount"),
                ("WRITES", "add", "notes"),
                ("WRITES", "add", "useraccount"),
            ],
        )

    def test_column_reads_and_writes(self):
        self.assertEqual(
            self.edges("READS_COLUMN", "WRITES_COLUMN"),
            [
                ("READS_COLUMN", "find", "useraccount::column::email"),
                ("READS_COLUMN", "notes_of", "notes::column::body"),
                ("READS_COLUMN", "notes_of", "useraccount::column::name"),
                ("WRITES_COLUMN", "add", "notes::column::body"),
                ("WRITES_COLUMN", "add", "notes::column::owner_id"),
                ("WRITES_COLUMN", "add", "useraccount::column::name"),
            ],
        )
