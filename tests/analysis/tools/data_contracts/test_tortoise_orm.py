"""Tortoise ORM: models map to their tables and columns, and their class
queries and instance saves read and write them."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.data_contracts.tool import DataContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)

MODELS = """from tortoise import fields
from tortoise.models import Model


class Stamped(Model):
    created = fields.DatetimeField(auto_now_add=True)

    class Meta:
        abstract = True


class Team(Stamped):
    name = fields.CharField(max_length=20)


class User(Stamped):
    id = fields.IntField(pk=True)
    name = fields.CharField(max_length=20, source_field="user_name")
    team = fields.ForeignKeyField("models.Team", related_name="users")
    tags = fields.ManyToManyField("models.Tag")

    class Meta:
        table = "users"

    async def rename(self, name):
        self.name = name
        await self.save()
"""

SERVICE = """from typing import Optional

from app import models
from app.models import User


async def find(name):
    return await User.filter(name__icontains=name, team_id=1).first()


async def add(name):
    return await models.User.create(name=name)


async def drop(user_id):
    user = await User.get(id=user_id)
    await user.delete()


async def keep(user: Optional[User]):
    await user.save()


async def teams():
    return await models.Team.all()


class Message:
    @classmethod
    def get(cls):
        return None


def other():
    return Message.get()
"""


def analyze(files):
    with tempfile.TemporaryDirectory() as directory:
        for name, text in files.items():
            path = Path(directory) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return asyncio.run(
            DataContractTool(directory).analyze("r", languages={"python"})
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


@unittest.skipUnless(READY, "tree-sitter Python grammar not installed")
class TortoiseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.output = analyze({"app/models.py": MODELS, "app/service.py": SERVICE})

    def test_models_map_to_their_tables(self):
        self.assertEqual(
            links(self.output, "MAPS_TO"),
            [("MAPS_TO", "Team", "team"), ("MAPS_TO", "User", "users")],
        )

    def test_fields_declare_columns(self):
        columns = sorted(
            r.target_match["qualified_name"].split("::db-table::")[1]
            for r in self.output.relationships
            if r.type == "HAS_COLUMN"
        )
        self.assertEqual(
            columns,
            [
                "team::column::created",
                "team::column::id",
                "team::column::name",
                "users::column::created",
                "users::column::id",
                "users::column::team_id",
                "users::column::user_name",
            ],
        )

    def test_queries_and_saves_read_and_write(self):
        found = links(self.output, "READS", "WRITES")
        for expected in (
            ("READS", "find", "users"),
            ("WRITES", "add", "users"),
            ("READS", "drop", "users"),
            ("WRITES", "drop", "users"),
            ("WRITES", "keep", "users"),
            ("READS", "teams", "team"),
            ("WRITES", "User.rename", "users"),
        ):
            self.assertIn(expected, found)
        self.assertFalse([f for f in found if f[1] == "other"])

    def test_keywords_name_columns(self):
        found = links(self.output, "READS_COLUMN", "WRITES_COLUMN")
        for expected in (
            ("READS_COLUMN", "find", "users::column::user_name"),
            ("READS_COLUMN", "find", "users::column::team_id"),
            ("WRITES_COLUMN", "add", "users::column::user_name"),
            ("READS_COLUMN", "drop", "users::column::id"),
        ):
            self.assertIn(expected, found)
