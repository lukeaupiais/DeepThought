"""beego ORM: the models its methods are given map to their tables and
columns, and its queries read and write them, through chains, variables
and helpers' returns."""

import asyncio
import importlib.util
import shutil
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.data_contracts.tables import (
    beego_column_expression,
    beego_snake,
)
from deepthought.analysis.tools.data_contracts.tool import DataContractTool

READY = importlib.util.find_spec("tree_sitter_go") and shutil.which("go")

ORM = "github.com/beego/beego/v2/client/orm"

FILES = {
    "go.mod": "module example.com/app\n\ngo 1.21\n\n"
    "require github.com/beego/beego/v2 v2.0.0\n\n"
    "replace github.com/beego/beego/v2 => ../fakebeego\n",
    "../fakebeego/go.mod": "module github.com/beego/beego/v2\n\ngo 1.21\n",
    "../fakebeego/client/orm/orm.go": """package orm

type Params map[string]interface{}

type QuerySeter interface {
	Filter(string, ...interface{}) QuerySeter
	OrderBy(...string) QuerySeter
	One(interface{}, ...string) error
	Update(Params) (int64, error)
	Delete() (int64, error)
}

type Ormer interface {
	QueryTable(interface{}) QuerySeter
	Read(interface{}, ...string) error
	Insert(interface{}) (int64, error)
	Update(interface{}, ...string) (int64, error)
}

func NewOrm() Ormer                                            { return nil }
func RegisterModel(models ...interface{})                      {}
func RegisterModelWithPrefix(prefix string, models ...interface{}) {}
""",
    "models/models.go": f"""package models

import "{ORM}"

const Prefix = "app_"

type UserProfile struct {{
	Id       int
	FullName string
	Mail     string `orm:"column(email);size(100)"`
	Secret   string `orm:"-"`
	Team     *Team  `orm:"rel(fk)"`
	Tags     []*Tag `orm:"rel(m2m)"`
}}

type Team struct {{
	Id   int
	Name string
}}

func (t *Team) TableName() string {{ return "groups" }}

type Tag struct {{
	Id int
}}

func init() {{
	orm.RegisterModelWithPrefix(Prefix, new(UserProfile), new(Team))
	orm.RegisterModel(new(Tag))
}}
""",
    "store/users.go": f"""package store

import (
	"example.com/app/models"
	"{ORM}"
)

func Find(mail string) (*models.UserProfile, error) {{
	u := &models.UserProfile{{}}
	err := orm.NewOrm().QueryTable(u).Filter("email__iexact", mail).OrderBy("-full_name").One(u)
	return u, err
}}

func Rename(u *models.UserProfile) error {{
	_, err := orm.NewOrm().Update(u, "full_name")
	return err
}}

func AddTeam(t *models.Team) error {{
	_, err := orm.NewOrm().Insert(t)
	return err
}}

func base() orm.QuerySeter {{
	return orm.NewOrm().QueryTable(new(models.UserProfile))
}}

func Purge(name string) error {{
	qs := base()
	qs = qs.Filter("full_name", name)
	_, err := qs.Delete()
	return err
}}

func Retag() error {{
	_, err := orm.NewOrm().QueryTable("tag").Filter("id", 1).Update(orm.Params{{"id": 2}})
	return err
}}
""",
}


class NamingTests(unittest.TestCase):
    def test_beego_snake(self):
        self.assertEqual(beego_snake("UserProfile"), "user_profile")
        self.assertEqual(beego_snake("UserID"), "user_i_d")
        self.assertEqual(beego_snake("_Private"), "_private")

    def test_column_expression(self):
        self.assertEqual(beego_column_expression("user_id__in"), "user_id")
        self.assertEqual(beego_column_expression("-created"), "created")
        self.assertIsNone(beego_column_expression("1 = 1"))


@unittest.skipUnless(READY, "Install the go grammar and Go")
class BeegoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # beego is a library outside the repository, as in a module cache.
        with tempfile.TemporaryDirectory() as parent:
            directory = Path(parent) / "app"
            for name, text in FILES.items():
                path = directory / name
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
            if r.type in kinds and "beego-" in str(r.properties)
        )

    def test_models_map_to_prefixed_tables_and_columns(self):
        self.assertEqual(
            sorted(e[2] for e in self.edges("MAPS_TO")),
            ["app_groups", "app_user_profile", "tag"],
        )
        columns = sorted(
            r.target_match["qualified_name"].split("::db-table::")[1]
            for r in self.output.relationships
            if r.type == "HAS_COLUMN"
            and "::app_user_profile::" in r.target_match["qualified_name"]
        )
        self.assertEqual(
            columns,
            [
                "app_user_profile::column::email",
                "app_user_profile::column::full_name",
                "app_user_profile::column::id",
                "app_user_profile::column::team_id",
            ],
        )

    def test_queries_read_and_write(self):
        self.assertEqual(
            self.edges("READS", "WRITES"),
            [
                ("READS", "Find", "app_user_profile"),
                ("READS", "Retag", "tag"),
                ("READS", "base", "app_user_profile"),
                ("WRITES", "AddTeam", "app_groups"),
                ("WRITES", "Purge", "app_user_profile"),
                ("WRITES", "Rename", "app_user_profile"),
                ("WRITES", "Retag", "tag"),
            ],
        )

    def test_columns_read_and_written(self):
        self.assertEqual(
            self.edges("READS_COLUMN", "WRITES_COLUMN"),
            [
                ("READS_COLUMN", "Find", "app_user_profile::column::email"),
                ("READS_COLUMN", "Find", "app_user_profile::column::full_name"),
                ("READS_COLUMN", "Purge", "app_user_profile::column::full_name"),
                ("READS_COLUMN", "Retag", "tag::column::id"),
                ("WRITES_COLUMN", "Rename", "app_user_profile::column::full_name"),
            ],
        )
