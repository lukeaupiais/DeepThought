"""A Python query held in a variable or returned by a function keeps its
table: methods called on it later read and write as if chained, from the
function that calls them."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.data_contracts.tool import DataContractTool

READY = importlib.util.find_spec("tree_sitter_python")

FILES = {
    "app/models.py": """
from tortoise import fields
from tortoise.models import Model
from sqlalchemy import Column, Integer, String
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class Account(Model):
    name = fields.CharField(max_length=10)


class Session(Base):
    __tablename__ = "sessions"
    id = Column(Integer, primary_key=True)
    token = Column(String)
""",
    "app/views.py": """
from app.models import Account, Session


def active():
    return Account.filter(name="a")


async def purge():
    accounts = active()
    await accounts.delete()


async def rename():
    accounts = Account.filter(name="b")
    accounts = accounts.exclude(name="c")
    await accounts.update(name="d")


def sessions(db):
    return db.query(Session)


def expire(db):
    found = sessions(db)
    found.filter(Session.token == "x").delete()


def clear(db):
    db.query(Session).filter_by(token="y").delete()
""",
}


@unittest.skipUnless(READY, "Install the python grammar")
class HeldQueryTests(unittest.TestCase):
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

    def test_reads_and_writes_follow_the_value(self):
        edges = sorted(
            {
                (
                    r.type,
                    r.source_match["qualified_name"].split("::")[-2],
                    r.target_match["qualified_name"].split("::db-table::")[1],
                )
                for r in self.output.relationships
                if r.type in ("READS", "WRITES", "WRITES_COLUMN")
            }
        )
        self.assertEqual(
            edges,
            [
                ("READS", "active", "account"),
                ("READS", "rename", "account"),
                ("READS", "sessions", "sessions"),
                ("WRITES", "clear", "sessions"),
                ("WRITES", "expire", "sessions"),
                ("WRITES", "purge", "account"),
                ("WRITES", "rename", "account"),
                ("WRITES_COLUMN", "rename", "account::column::name"),
            ],
        )
