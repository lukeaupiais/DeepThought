"""bun: models embedding bun.BaseModel map to their tables and columns, and
query builders run on them read and write them."""

import asyncio
import importlib.util
import shutil
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.data_contracts.tables import bun_underscore
from deepthought.analysis.tools.data_contracts.tool import DataContractTool

READY = importlib.util.find_spec("tree_sitter_go") and shutil.which("go")

FILES = {
    "go.mod": "module example.com/app\n\ngo 1.21\n\n"
    "require github.com/uptrace/bun v1.0.0\n\n"
    "replace github.com/uptrace/bun => ./fakebun\n",
    "fakebun/go.mod": "module github.com/uptrace/bun\n\ngo 1.21\n",
    "fakebun/schema/schema.go": "package schema\n\ntype BaseModel struct{}\n",
    "fakebun/bun.go": """package bun

import (
	"context"

	"github.com/uptrace/bun/schema"
)

type BaseModel = schema.BaseModel
type DB struct{}
type SelectQuery struct{}
type InsertQuery struct{}

func (db *DB) NewSelect() *SelectQuery                      { return &SelectQuery{} }
func (db *DB) NewInsert() *InsertQuery                      { return &InsertQuery{} }
func (q *SelectQuery) Model(m interface{}) *SelectQuery     { return q }
func (q *SelectQuery) Table(t ...string) *SelectQuery       { return q }
func (q *SelectQuery) Scan(ctx context.Context) error       { return nil }
func (q *InsertQuery) Model(m interface{}) *InsertQuery     { return q }
func (q *InsertQuery) Exec(ctx context.Context) error       { return nil }
""",
    "models/user.go": """package models

import "github.com/uptrace/bun"

type User struct {
	bun.BaseModel `bun:"table:users,alias:u"`

	ID        int64  `bun:",pk,autoincrement"`
	FullName  string
	Email     string `bun:"mail"`
	Secret    string `bun:"-"`
	Team      *Team  `bun:"rel:belongs-to"`
}

type Team struct {
	bun.BaseModel `bun:"teams"`
	ID int64
}
""",
    "store/users.go": """package store

import (
	"context"

	"example.com/app/models"
	"github.com/uptrace/bun"
)

func List(ctx context.Context, db *bun.DB) ([]models.User, error) {
	var users []models.User
	err := db.NewSelect().Model(&users).Scan(ctx)
	return users, err
}

func Add(ctx context.Context, db *bun.DB, u *models.User) error {
	return db.NewInsert().Model(u).Exec(ctx)
}

func Audit(ctx context.Context, db *bun.DB) error {
	return db.NewSelect().Table("audit_log").Scan(ctx)
}
""",
}


class UnderscoreTests(unittest.TestCase):
    def test_bun_underscore(self):
        self.assertEqual(bun_underscore("FullName"), "full_name")
        self.assertEqual(bun_underscore("ID"), "id")
        self.assertEqual(bun_underscore("UserID"), "user_id")
        self.assertEqual(bun_underscore("HTTPServer"), "http_server")


@unittest.skipUnless(READY, "Install the go grammar and Go")
class BunTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as directory:
            for name, text in FILES.items():
                path = Path(directory) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            cls.output = asyncio.run(
                DataContractTool(directory).analyze("r", languages=["go"])
            )

    def edges(self, *kinds):
        return sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].split("::db-table::")[1],
            )
            for r in self.output.relationships
            if r.type in kinds and "bun-" in str(r.properties)
        )

    def test_models_map_to_tables_and_columns(self):
        self.assertEqual([e[2] for e in self.edges("MAPS_TO")], ["teams", "users"])
        columns = sorted(
            r.target_match["qualified_name"].split("::db-table::")[1]
            for r in self.output.relationships
            if r.type == "HAS_COLUMN"
            and "::users::" in r.target_match["qualified_name"]
        )
        self.assertEqual(
            columns,
            ["users::column::full_name", "users::column::id", "users::column::mail"],
        )

    def test_builders_read_and_write(self):
        self.assertEqual(
            self.edges("READS", "WRITES"),
            [
                ("READS", "Audit", "audit_log"),
                ("READS", "List", "users"),
                ("WRITES", "Add", "users"),
            ],
        )
