"""Checking a plan of typed edits against a stored snapshot."""

import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool
from deepthought.analysis.tools.data_contracts.tool import DataContractTool
from deepthought.query.service import GraphQueryService
from deepthought.planning.check import parse_plan
from deepthought.storage.graph import Neo4jConnectionManager, setup_schema
from deepthought.analysis.engine.write_coordinator import WriteCoordinator

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)
SOURCES = {
    "base.py": "class Base:\n"
    "    def run(self):\n"
    "        return helper()\n"
    "\n"
    "def helper():\n"
    "    return 1\n",
    "app.py": "from base import Base, helper\n"
    "\n"
    "def use():\n"
    "    return helper()\n"
    "\n"
    "def top():\n"
    "    return use()\n"
    "\n"
    "top()\n",
    "tests/test_base.py": "from base import helper\n\n"
    "def test_helper():\n    assert helper() == 1\n",
}

# Two services joined by one HTTP route.
SERVICES = {
    "orders/main.py": "from fastapi import FastAPI\n\n"
    "app = FastAPI()\n\n"
    '@app.get("/api/items/{item_id}")\n'
    "def item(item_id):\n"
    "    return item_id\n",
    "web/clients.py": "import requests\n\n"
    "def fetch(item_id):\n"
    '    return requests.get(f"http://orders/api/items/{item_id}")\n',
}


# A store with two methods; each caller uses one.
STORE = {
    "store.py": "class Store:\n"
    "    def find(self, key):\n"
    "        return key\n"
    "\n"
    "    def save(self, key):\n"
    "        return key\n",
    "reader.py": "from store import Store\n"
    "\n"
    "def read(store: Store):\n"
    "    return store.find(1)\n",
    "writer.py": "from store import Store\n"
    "\n"
    "def write(store: Store):\n"
    "    return store.save(1)\n",
    "maker.py": "from store import Store\n\ndef make():\n    return Store()\n",
}


class ParsePlanTests(unittest.TestCase):
    def test_edits_get_ids_and_are_checked(self):
        title, edits = parse_plan(
            '{"title": "Drop helper", "edits": ['
            '{"op": "remove", "target": " base.helper "},'
            '{"id": "callers", "op": "change_behaviour", "target": "app.py",'
            ' "note": "inline it"}]}'
        )
        self.assertEqual(title, "Drop helper")
        self.assertEqual(
            edits,
            [
                {"id": "e1", "op": "remove", "target": "base.helper"},
                {
                    "id": "callers",
                    "op": "change_behaviour",
                    "target": "app.py",
                    "note": "inline it",
                },
            ],
        )
        # A bare list is a plan too.
        self.assertEqual(
            parse_plan([{"op": "add", "target": "refunds"}])[1],
            [{"id": "e1", "op": "add", "target": "refunds"}],
        )

    def test_malformed_plans_are_refused(self):
        for plan, message in (
            ("{", "not valid JSON"),
            ({"edits": []}, "nonempty edits"),
            ({"edits": [{"op": "delete", "target": "x"}]}, "op must be one of"),
            ({"edits": [{"op": "remove", "target": ""}]}, "target must be"),
            ({"edits": [{"op": "remove", "target": "x", "why": 1}]}, "unknown fields"),
            (
                {"edits": [{"op": "move", "target": "x", "parts": ["a"]}]},
                "only change_signature, remove, rename, change_behaviour, deprecate take parts",
            ),
            ({"edits": [{"op": "remove", "target": "x", "parts": []}]}, "parts must"),
            (
                {
                    "edits": [
                        {"id": "a", "op": "remove", "target": "x"},
                        {"id": "a", "op": "remove", "target": "y"},
                    ]
                },
                "unique",
            ),
        ):
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    parse_plan(plan)


class PackagePartsTests(unittest.IsolatedAsyncioTestCase):
    """An outside package's parts are the library names its users use."""

    async def test_users_of_names_that_stay_are_retested(self):
        from deepthought.planning.check import UnknownParts, split_by_parts

        rows = [
            {"user": "a", "symbols": ["grpc.Dial", "grpc.DialOption"], "total": None},
            {"user": "b", "symbols": ["grpc.NewServer"], "total": None},
            {"user": "c", "symbols": ["grpc.NewServer"], "total": 40},
        ]

        class Record:
            def __init__(self, row):
                self.row = row

            def data(self):
                return self.row

        class Result:
            def __aiter__(self):
                async def records():
                    for row in rows:
                        yield Record(row)

                return records()

        class Tx:
            async def run(self, query, parameters):
                return Result()

        root = {
            "name": "grpc",
            "qualified_name": "p",
            "contract_kind": "ExternalPackage",
        }
        seeds = {"r": root}
        found = {n: {"relations": {"USES_PACKAGE"}} for n in ("a", "b", "c", "d")}
        must, retest = await split_by_parts(
            Tx(), root, seeds, found, ["Dial"], "x", "s"
        )
        # c's names were cut and d's are unknown: they cannot be cleared.
        self.assertEqual(sorted(must), ["a", "c", "d"])
        self.assertEqual({k: sorted(v) for k, v in retest.items()}, {"grpc": ["b"]})
        with self.assertRaisesRegex(UnknownParts, "no code uses a grpc name Listen"):
            await split_by_parts(Tx(), root, seeds, found, ["Listen"], "x", "s")


@unittest.skipUnless(
    READY and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j and the python extra",
)
class PlanCheckTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.manager = Neo4jConnectionManager(
            os.environ["DEEPTHOUGHT_NEO4J_URI"],
            os.environ.get("DEEPTHOUGHT_NEO4J_USER", "neo4j"),
            os.environ["DEEPTHOUGHT_NEO4J_PASSWORD"],
            database=os.environ.get("DEEPTHOUGHT_NEO4J_DATABASE", "neo4j"),
        )
        await self.manager.connect()
        self.addAsyncCleanup(self.manager.close)
        await setup_schema(self.manager.driver, database=self.manager.database)
        self.repos = []
        self.addAsyncCleanup(self.remove)
        self.service = GraphQueryService(
            self.manager.driver, database=self.manager.database
        )

    async def remove(self):
        async with self.manager.driver.session(
            database=self.manager.database
        ) as session:
            for repo in self.repos:
                await (
                    await session.run(
                        "MATCH (n {repo_url:$repo}) DETACH DELETE n", repo=repo
                    )
                ).consume()

    async def write(self, files, contracts=False, data=False):
        repo = "plan-" + uuid4().hex
        self.repos.append(repo)
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            output = await TreeSitterTool(directory).analyze(repo)
            outputs = [output]
            if contracts:
                outputs.append(await ServiceContractTool(Path(directory)).analyze(repo))
            if data:
                outputs.append(await DataContractTool(Path(directory)).analyze(repo))
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs(
            outputs, repo, snapshot_id=output.metadata.custom_metrics["snapshot_id"]
        )
        self.assertTrue(written.success, written.errors)
        names = {
            n.properties["name"]: n.properties["qualified_name"]
            for n in output.nodes
            if "Symbol" in n.labels
        }
        return repo, output.metadata.custom_metrics["snapshot_id"], names

    @staticmethod
    def places(items):
        return [(item["name"], item["file"], item.get("lines")) for item in items]

    async def test_moving_a_store_changes_only_what_uses_it(self):
        # A method reaches the table through its entity; a constructor that
        # never names the entity is not guessed to change with it.
        files = {
            "models.py": (
                "from sqlalchemy.orm import declarative_base\n"
                "Base = declarative_base()\n"
                "class Task(Base):\n"
                '    __tablename__ = "task"\n'
            ),
            "service.py": (
                "from models import Task\n"
                "class TaskService:\n"
                "    def __init__(self, session):\n"
                "        self.session = session\n"
                "    def find(self) -> Task:\n"
                "        task: Task = Task()\n"
                "        return task\n"
            ),
        }
        repo, snapshot, names = await self.write(files, data=True)

        async def gap(op):
            edit = {"op": op, "target": names["Task"]}
            if op == "replace":
                edit["replacement"] = "TaskRecord"
            report = await self.service.check_plan(
                {"edits": [edit]}, repo, snapshot_id=snapshot
            )
            return {i["name"]: i for i in report["scope_gap"]["items"]}

        moved = await gap("replace")
        self.assertIn("TaskService.find", moved)
        self.assertNotIn("TaskService.__init__", moved)

    async def test_a_replacement_others_inject_is_injected_where_used(self):
        # TaskRecord is taken by a constructor, so a class whose code uses
        # Task must inject it there: its own constructor, else the one it
        # inherits. A helper whose constructor takes nothing is left out.
        files = {
            "models.py": "class Session:\n    pass\n"
            "class Task:\n    pass\n"
            "class TaskRecord:\n    pass\n",
            "records.py": "from models import TaskRecord\n"
            "class RecordReader:\n"
            "    def __init__(self, record: TaskRecord):\n"
            "        self.record = record\n",
            "service.py": "from models import Session, Task\n"
            "class TaskService:\n"
            "    def __init__(self, session: Session):\n"
            "        self.session = session\n"
            "    def find(self) -> Task:\n"
            "        return Task()\n"
            "class BaseService:\n"
            "    def __init__(self, session: Session):\n"
            "        self.session = session\n"
            "class Child(BaseService):\n"
            "    def load(self) -> Task:\n"
            "        return Task()\n"
            "class Mapper:\n"
            "    def to(self) -> Task:\n"
            "        return Task()\n",
        }
        repo, snapshot, names = await self.write(files)

        async def gap(replacement):
            edit = {"op": "replace", "target": names["Task"]}
            edit["replacement"] = replacement
            report = await self.service.check_plan(
                {"edits": [edit]}, repo, snapshot_id=snapshot
            )
            return {i["name"]: i for i in report["scope_gap"]["items"]}

        found = await gap(names["TaskRecord"])
        injected = sorted(n for n, i in found.items() if "INJECTS" in i["relations"])
        self.assertEqual(injected, ["BaseService.__init__", "TaskService.__init__"])
        self.assertEqual(found["TaskService.__init__"]["via"], ["TaskRecord"])
        self.assertIn("Mapper.to", found)
        # A replacement nothing injects, or a new one, adds no constructor.
        for replacement in (names["Mapper"], "TaskEntity"):
            found = await gap(replacement)
            self.assertNotIn("TaskService.__init__", found)

    async def test_the_data_most_callers_read_offers_the_code_reading_it_without(
        self,
    ):
        # Most callers of the check go on to read projects; a report reads
        # them without it. Keyed on the data, whatever the check is named.
        files = {
            "app/models.py": (
                "from sqlalchemy import Column, Integer\n"
                "from sqlalchemy.orm import declarative_base\n"
                "Base = declarative_base()\n"
                "class Project(Base):\n"
                '    __tablename__ = "projects"\n'
                "    id = Column(Integer, primary_key=True)\n"
                "    owner = Column(Integer)\n"
            ),
            "app/views.py": (
                "from .models import Project\n"
                "def allowed(user, project_id):\n"
                "    return user.id > 0\n"
                "def show(session, user, project_id):\n"
                "    allowed(user, project_id)\n"
                "    return session.query(Project).filter_by(id=project_id).all()\n"
                "def edit(session, user, project_id):\n"
                "    allowed(user, project_id)\n"
                "    return session.query(Project).filter_by(owner=user.id).all()\n"
                "def report(session):\n"
                "    return session.query(Project).filter_by(owner=1).all()\n"
            ),
        }
        repo, snapshot, names = await self.write(files, data=True)
        radius = await self.service.get_blast_radius(
            names["allowed"], repo, snapshot_id=snapshot, view="places"
        )
        self.assertEqual(len(radius["same_data"]), 1, radius.get("same_data"))
        line = radius["same_data"][0]
        self.assertTrue(line.startswith("projects: read by 2 of the 2 callers"), line)
        self.assertIn(f"guard={names['allowed']!r}", line)
        table = line.split("subject=")[1].split(",")[0].strip("'")
        guarded = await self.service.get_blast_radius(
            table, repo, snapshot_id=snapshot, guard=names["allowed"], view="places"
        )
        self.assertIn("report", guarded["paste"])
        self.assertNotIn("app/views.py: show", guarded["paste"])
        self.assertNotIn("same_data", guarded)

    async def test_a_check_on_a_model_offers_the_code_reading_its_table_without(
        self,
    ):
        # The check is a method of the model: what it guards is the model's
        # table, though only two of its five callers read it themselves.
        # What callers read only through the subject does not count.
        files = {
            "app/models.py": (
                "from sqlalchemy import Column, Integer\n"
                "from sqlalchemy.orm import declarative_base\n"
                "Base = declarative_base()\n"
                "class Project(Base):\n"
                '    __tablename__ = "projects"\n'
                "    id = Column(Integer, primary_key=True)\n"
                "    owner = Column(Integer)\n"
                "    def visible_to(self, user):\n"
                "        return self.owner == user.id\n"
            ),
            "app/views.py": (
                "from .models import Project\n"
                "def load(session, project_id):\n"
                "    return session.query(Project).filter_by(id=project_id).one()\n"
                "def show(session, user, project):\n"
                "    Project().visible_to(user)\n"
                "    return session.query(Project).filter_by(id=project.id).all()\n"
                "def edit(session, user, project):\n"
                "    Project().visible_to(user)\n"
                "    return session.query(Project).filter_by(owner=user.id).all()\n"
                "def badge(user, project):\n"
                "    return Project().visible_to(user)\n"
                "def title(user, project):\n"
                "    return Project().visible_to(user) and 'x'\n"
                "def icon(user, project):\n"
                "    return Project().visible_to(user) and 'y'\n"
                "def page(session, a):\n"
                "    return load(session, a)\n"
                "def row(session, b):\n"
                "    return load(session, b)\n"
                "def report(session):\n"
                "    return session.query(Project).filter_by(owner=1).all()\n"
            ),
        }
        repo, snapshot, names = await self.write(files, data=True)
        check = names["Project.visible_to"]
        radius = await self.service.get_blast_radius(
            check, repo, snapshot_id=snapshot, view="places"
        )
        self.assertEqual(len(radius["same_data"]), 1, radius.get("same_data"))
        line = radius["same_data"][0]
        self.assertTrue(
            line.startswith(
                "projects: the table of Project.visible_to's model, read by 2 of "
                "the 5 callers"
            ),
            line,
        )
        self.assertIn(f"guard={check!r}", line)
        # A lookup's callers read the table only through it.
        lookup = await self.service.get_blast_radius(
            names["load"], repo, snapshot_id=snapshot, view="places"
        )
        self.assertNotIn("same_data", lookup)

    async def test_a_wrapper_of_the_same_interface_method_changes_with_it(self):
        # A cache layer implements the interface and calls through it to
        # the next store: a change to the store's method reaches it.
        files = {
            "go.mod": "module example.com/store\n\ngo 1.22\n",
            "store/store.go": (
                "package store\n\n"
                "type ChannelStore interface {\n\tGet(id int) string\n}\n"
            ),
            "sqlstore/channel.go": (
                "package sqlstore\n\n"
                "type SqlChannelStore struct{}\n\n"
                'func (s SqlChannelStore) Get(id int) string { return "sql" }\n'
            ),
            "cache/channel.go": (
                "package cache\n\n"
                'import "example.com/store/store"\n\n'
                "type LocalCacheChannelStore struct {\n\tstore.ChannelStore\n}\n\n"
                "func (s LocalCacheChannelStore) Get(id int) string "
                "{ return s.ChannelStore.Get(id) }\n"
            ),
            "app/app.go": (
                "package app\n\n"
                'import "example.com/store/store"\n\n'
                "func Show(s store.ChannelStore) string { return s.Get(1) }\n"
            ),
        }
        repo, snapshot, names = await self.write(files)
        target = names["SqlChannelStore.Get"]
        radius = await self.service.get_blast_radius(
            target, repo, snapshot_id=snapshot, view="places"
        )
        # One line for the wrapper's file; other places may name it as the
        # step their value comes through.
        wrapper = [
            line
            for line in radius["paste"].splitlines()
            if line.startswith("cache/channel.go:")
        ]
        self.assertEqual(len(wrapper), 1, radius["paste"])
        self.assertIn("wraps ChannelStore.Get", wrapper[0])
        report = await self.service.check_plan(
            {"edits": [{"op": "change_signature", "target": target}]},
            repo,
            snapshot_id=snapshot,
        )
        gap = {i["name"]: i for i in report["scope_gap"]["items"]}
        self.assertEqual(gap["LocalCacheChannelStore.Get"]["relations"], ["WRAPS"])
        report = await self.service.check_plan(
            {"edits": [{"op": "remove", "target": target}]},
            repo,
            snapshot_id=snapshot,
        )
        gap = {i["name"] for i in report["scope_gap"]["items"]}
        self.assertNotIn("LocalCacheChannelStore.Get", gap)

    async def test_a_wrapper_the_call_graph_links_to_the_store_is_a_wrapper(self):
        # The program builds the cache over the SQL store, so the call graph
        # links the cache's Get straight to the store's: the walk reaches
        # it from the store's method, not through the interface method.
        files = {
            "go.mod": "module example.com/store\n\ngo 1.22\n",
            "store/store.go": (
                "package store\n\n"
                "type ChannelStore interface {\n\tGet(id int) string\n}\n"
            ),
            "sqlstore/channel.go": (
                "package sqlstore\n\n"
                "type SqlChannelStore struct{}\n\n"
                'func (s SqlChannelStore) Get(id int) string { return "sql" }\n'
            ),
            "cache/channel.go": (
                "package cache\n\n"
                'import "example.com/store/store"\n\n'
                "type LocalCacheChannelStore struct {\n\tstore.ChannelStore\n}\n\n"
                "func (s LocalCacheChannelStore) Get(id int) string "
                "{ return s.ChannelStore.Get(id) }\n"
            ),
            "main.go": (
                "package main\n\n"
                "import (\n"
                '\t"example.com/store/cache"\n'
                '\t"example.com/store/sqlstore"\n'
                '\t"example.com/store/store"\n'
                ")\n\n"
                "func main() {\n"
                "\tvar s store.ChannelStore = cache.LocalCacheChannelStore{"
                "ChannelStore: sqlstore.SqlChannelStore{}}\n"
                "\ts.Get(1)\n"
                "}\n"
            ),
        }
        repo, snapshot, names = await self.write(files)
        radius = await self.service.get_blast_radius(
            names["SqlChannelStore.Get"], repo, snapshot_id=snapshot, view="places"
        )
        # One line for the wrapper's file; other places may name it as the
        # step their value comes through.
        wrapper = [
            line
            for line in radius["paste"].splitlines()
            if line.startswith("cache/channel.go:")
        ]
        self.assertEqual(len(wrapper), 1, radius["paste"])
        self.assertIn(
            "wraps SqlChannelStore.Get: implements the same method", wrapper[0]
        )

    async def test_the_code_clearing_what_a_cache_wrapper_keeps_changes_with_it(self):
        # The caching layer looks the result up in a cache its root holds,
        # calls through on a miss and keeps the result there: the code that
        # clears that cache changes with the wrapped method (where it ends,
        # not its callers). A field it only passes the result to (an
        # authorizer checking it) is no cache, and another wrapper beside
        # it keeps its own result.
        files = {
            "go.mod": "module example.com/shop\n\ngo 1.22\n",
            "store/store.go": (
                "package store\n\n"
                "type OrderStore interface {\n"
                "\tGet(id string) (string, error)\n"
                "\tList(owner string) ([]string, error)\n"
                "}\n"
            ),
            "db/orders.go": (
                "package db\n\n"
                "type Orders struct{}\n\n"
                "func (Orders) Get(id string) (string, error) { return id, nil }\n\n"
                "func (Orders) List(owner string) ([]string, error) "
                "{ return nil, nil }\n"
            ),
            "caching/layer.go": (
                "package caching\n\n"
                "type Cache struct{ items map[string]any }\n\n"
                "func (c *Cache) Get(key string) (any, bool) "
                "{ v, ok := c.items[key]; return v, ok }\n"
                "func (c *Cache) Set(key string, v any) { c.items[key] = v }\n"
                "func (c *Cache) Remove(key string)     { delete(c.items, key) }\n\n"
                "type Checker struct{}\n\n"
                "func (Checker) Allow(v any) bool { return v != nil }\n\n"
                "type Layer struct {\n"
                "\torders    OrderCache\n"
                "\torderByID *Cache\n"
                "\tchecker   Checker\n"
                "}\n\n"
                "func (l *Layer) Forget(id string) { l.orderByID.Remove(id) }\n"
            ),
            "caching/orders.go": (
                "package caching\n\n"
                'import "example.com/shop/store"\n\n'
                "type OrderCache struct {\n"
                "\tstore.OrderStore\n"
                "\troot *Layer\n"
                "}\n\n"
                "func (s OrderCache) Get(id string) (string, error) {\n"
                "\tif v, ok := s.root.orderByID.Get(id); ok {\n"
                "\t\treturn v.(string), nil\n"
                "\t}\n"
                "\to, err := s.OrderStore.Get(id)\n"
                "\tif err == nil {\n"
                "\t\ts.root.orderByID.Set(id, o)\n"
                "\t}\n"
                "\treturn o, err\n"
                "}\n\n"
                "func (s OrderCache) List(owner string) ([]string, error) {\n"
                "\tif !s.root.checker.Allow(owner) {\n"
                "\t\treturn nil, nil\n"
                "\t}\n"
                "\tl, err := s.OrderStore.List(owner)\n"
                "\ts.root.checker.Allow(l)\n"
                "\treturn l, err\n"
                "}\n\n"
                "func (s OrderCache) Audit(v any) bool { return s.root.checker.Allow(v) }\n"
            ),
            "app/app.go": (
                "package app\n\n"
                'import (\n\t"example.com/shop/caching"\n\t"example.com/shop/store"\n)\n\n'
                "func Show(s store.OrderStore, id string) string "
                "{ o, _ := s.Get(id); return o }\n\n"
                "func Cancel(l *caching.Layer, id string) { l.Forget(id) }\n"
            ),
        }
        repo, snapshot, names = await self.write(files)
        radius = await self.service.get_blast_radius(
            names["Orders.Get"], repo, snapshot_id=snapshot, view="places"
        )
        paste = radius["paste"]
        self.assertIn("Layer.Forget", paste)
        self.assertIn("uses what OrderCache.Get keeps", paste)
        self.assertNotIn("Cancel", paste)
        listed = await self.service.get_blast_radius(
            names["Orders.List"], repo, snapshot_id=snapshot, view="places"
        )
        self.assertIn("OrderCache.List", listed["paste"])
        self.assertNotIn("Audit", listed["paste"])
        self.assertNotIn("keeps", listed["paste"])

    async def test_a_registration_passing_a_called_handler_is_where_it_stops(self):
        # The dispatcher calls the handler it holds; the startup code that
        # registers it only stores it, so its callers are not reached.
        files = {
            "go.mod": "module example.com/svc\n\ngo 1.22\n",
            "web/web.go": (
                "package web\n\n"
                "type Handler struct{ Fn func(id string) }\n\n"
                "func (h Handler) Serve(id string) { h.Fn(id) }\n\n"
                "func Listen(routes map[string]Handler) "
                '{ routes["patch"].Serve("x") }\n'
            ),
            "api/api.go": (
                "package api\n\n"
                'import "example.com/svc/web"\n\n'
                "func Init(routes map[string]web.Handler) {\n"
                '\troutes["patch"] = web.Handler{Fn: patch}\n'
                "}\n\n"
                "func patch(id string) {}\n"
            ),
            "main.go": (
                "package main\n\n"
                'import "example.com/svc/api"\n'
                'import "example.com/svc/web"\n\n'
                "func main() {\n"
                "\troutes := map[string]web.Handler{}\n"
                "\tapi.Init(routes)\n"
                "}\n"
            ),
        }
        repo, snapshot, names = await self.write(files)
        radius = await self.service.get_blast_radius(
            names["patch"], repo, snapshot_id=snapshot, view="places"
        )
        paste = radius["paste"]
        init = [line for line in paste.splitlines() if ": Init (" in line]
        self.assertEqual(len(init), 1, paste)
        self.assertIn("passes patch as a value", init[0])
        self.assertIn("Handler.Serve", paste)
        # main only registers it.
        self.assertNotIn("main.go", paste)

    async def test_code_returning_a_called_handler_hands_it_to_its_callers(self):
        # Patch returns a handler built from patch: its callers receive the
        # function, so the walk goes on to them.
        files = {
            "go.mod": "module example.com/svc\n\ngo 1.22\n",
            "web/web.go": (
                "package web\n\n"
                "type Handler struct{ Fn func(id string) }\n\n"
                "func (h Handler) Serve(id string) { h.Fn(id) }\n"
            ),
            "api/api.go": (
                "package api\n\n"
                'import "example.com/svc/web"\n\n'
                "func Patch() web.Handler {\n"
                "\treturn web.Handler{Fn: patch}\n"
                "}\n\n"
                "func patch(id string) {}\n"
            ),
            "main.go": (
                "package main\n\n"
                'import "example.com/svc/api"\n'
                'import "example.com/svc/web"\n\n'
                "var handlers []web.Handler\n\n"
                "func main() {\n"
                "\thandlers = append(handlers, api.Patch())\n"
                "}\n"
            ),
        }
        repo, snapshot, names = await self.write(files)
        radius = await self.service.get_blast_radius(
            names["patch"], repo, snapshot_id=snapshot, view="places"
        )
        paste = radius["paste"]
        self.assertIn("Handler.Serve", paste)
        self.assertIn(": Patch (", paste)
        self.assertIn("main.go", paste)

    async def test_a_dispatcher_running_a_held_handler_is_where_it_stops(self):
        # Serve runs whichever handler it holds: its caller Listen, and what
        # Listen does, do not change with patch. Each, which runs the
        # callback its caller passes, leads on to that caller.
        files = {
            "go.mod": "module example.com/svc\n\ngo 1.22\n",
            "web/web.go": (
                "package web\n\n"
                "type Handler struct{ Fn func(id string) }\n\n"
                "func (h Handler) Serve(id string) { h.Fn(id) }\n\n"
                "func Listen(routes map[string]Handler) "
                '{ routes["patch"].Serve("x") }\n\n'
                "func Each(ids []string, fn func(id string)) {\n"
                "\tfor _, id := range ids {\n\t\tfn(id)\n\t}\n}\n"
            ),
            "api/api.go": (
                "package api\n\n"
                'import "example.com/svc/web"\n\n'
                "func Init(routes map[string]web.Handler) {\n"
                '\troutes["patch"] = web.Handler{Fn: patch}\n'
                "}\n\n"
                "func patch(id string) {}\n\n"
                "func PatchAll(ids []string) { web.Each(ids, patch) }\n"
            ),
            "main.go": (
                "package main\n\n"
                'import "example.com/svc/api"\n'
                'import "example.com/svc/web"\n\n'
                "func main() {\n"
                "\troutes := map[string]web.Handler{}\n"
                "\tapi.Init(routes)\n"
                "\tweb.Listen(routes)\n"
                "}\n\n"
                'func cleanup() { api.PatchAll([]string{"a"}) }\n'
            ),
        }
        repo, snapshot, names = await self.write(files)
        radius = await self.service.get_blast_radius(
            names["patch"], repo, snapshot_id=snapshot, view="places"
        )
        paste = radius["paste"]
        self.assertIn("Handler.Serve", paste)
        self.assertIn("Each (", paste)
        self.assertIn("cleanup", paste)
        self.assertNotIn("Listen", paste)
        self.assertNotIn("main.go: main", paste)

    async def test_a_changed_interface_method_changes_its_implementations(self):
        # Every method a call through the interface dispatches to declares
        # the same signature; a behaviour change leaves them alone.
        files = {
            "go.mod": "module example.com/store\n\ngo 1.22\n",
            "store.go": (
                "package store\n\n"
                "type Store interface {\n\tGet(id int) string\n}\n\n"
                "type sqlStore struct{}\n\n"
                'func (s sqlStore) Get(id int) string { return "sql" }\n\n'
                "type cachedStore struct{ next Store }\n\n"
                "func (c cachedStore) Get(id int) string { return c.next.Get(id) }\n\n"
                "func Name(s Store) string { return s.Get(1) }\n"
            ),
        }
        repo, snapshot, _ = await self.write(files)
        async with self.manager.driver.session(
            database=self.manager.database
        ) as session:
            # The interface's method (Go's index also keeps it as a field).
            method = await (
                await session.run(
                    "MATCH (m:Method {repo_url: $repo, name: 'Store.Get'}) "
                    "RETURN m.qualified_name AS name",
                    repo=repo,
                )
            ).single()

        async def gap(op):
            report = await self.service.check_plan(
                {"edits": [{"op": op, "target": method["name"]}]},
                repo,
                snapshot_id=snapshot,
            )
            return {i["name"]: i for i in report["scope_gap"]["items"]}

        changed = await gap("change_signature")
        for name in ("sqlStore.Get", "cachedStore.Get", "Name"):
            self.assertIn(name, changed)
        self.assertEqual(changed["sqlStore.Get"]["relations"], ["IMPLEMENTS"])
        renamed = await gap("rename")
        self.assertIn("sqlStore.Get", renamed)
        # Removing the method from the interface leaves the types' methods
        # as they are.
        self.assertNotIn("sqlStore.Get", await gap("remove"))

    async def test_a_table_no_class_maps_to_moves_no_class_by_its_name(self):
        # A class named like a table is not taken to be its store: without
        # a link from the code, no entity class moves with the table.
        repo, snapshot, names = await self.write(
            {
                "entity.ts": "export class TaskWorkspaceEntity {\n  title = '';\n}\n",
                "service.ts": (
                    "import { TaskWorkspaceEntity } from './entity';\n"
                    "export function find(): TaskWorkspaceEntity {\n"
                    "  return new TaskWorkspaceEntity();\n"
                    "}\n"
                ),
                "migrations/001_task.sql": "CREATE TABLE task (id integer);\n",
            },
            contracts=True,
            data=True,
        )
        table = f"{repo}::.::db-table::task"
        report = await self.service.check_plan(
            {"edits": [{"op": "replace", "target": table, "replacement": "core.task"}]},
            repo,
            snapshot_id=snapshot,
        )
        self.assertNotIn(
            "find", [i["name"] for i in report["scope_gap"]["items"]], report
        )

    async def test_named_parts_narrow_what_must_change(self):
        repo, snapshot, names = await self.write(STORE)

        async def check(**extra):
            edit = {"op": "change_signature", "target": names["Store"]} | extra
            return await self.service.check_plan(
                {"edits": [edit]}, repo, snapshot_id=snapshot
            )

        # Without parts every user of the class must change.
        report = await check()
        self.assertEqual(
            sorted(i["name"] for i in report["scope_gap"]["items"]),
            ["make", "read", "write"],
        )
        # Naming the part that changes keeps its users and the users the
        # graph cannot tie to a part (make calls the class itself); the user
        # of the part that stays is counted to re-test.
        report = await check(parts=["find"])
        self.assertEqual(
            sorted(i["name"] for i in report["scope_gap"]["items"]),
            ["make", "read"],
        )
        self.assertEqual(
            report["edits"][0]["parts"],
            {"changed": ["find"], "uses_of_parts_that_stay": {"save": 1}},
        )
        report = await check(parts=["missing"])
        self.assertEqual(report["verdict"], "invalid_plan")
        self.assertIn("no part named missing", report["edits"][0]["reason"])
        self.assertIn("find, save", report["edits"][0]["reason"])

    async def test_a_signature_change_alone_misses_every_caller(self):
        repo, snapshot, names = await self.write(SOURCES)
        report = await self.service.check_plan(
            {"edits": [{"op": "change_signature", "target": names["helper"]}]},
            repo,
            snapshot_id=snapshot,
        )
        self.assertEqual(report["verdict"], "gaps")
        # Every direct caller is in the gap, strongest evidence, then file
        # and line, first; the transitive caller top only needs re-testing.
        self.assertEqual(
            self.places(report["scope_gap"]["items"]),
            [
                ("use", "app.py", [4]),
                ("Base.run", "base.py", [3]),
                ("test_helper", "tests/test_base.py", [4]),
            ],
        )
        self.assertEqual(report["scope_gap"]["places"], 3)
        self.assertEqual(
            report["first_unplanned_break"]["qualified_name"], names["use"]
        )
        self.assertEqual(report["first_unplanned_break"]["relations"], ["CALLS"])
        self.assertEqual(report["first_unplanned_break"]["needed_by"], ["e1"])
        self.assertTrue(
            report["summary"].startswith("The plan's edits force 3 more place(s)")
        )
        (edit,) = report["edits"]
        self.assertEqual(edit["status"], "checked")
        self.assertEqual(
            edit["must_change"], {"places": 3, "covered": 0, "not_covered": 3}
        )
        self.assertEqual(edit["retest"]["dependents"], 5)

    async def test_edits_to_the_callers_cover_them(self):
        repo, snapshot, names = await self.write(SOURCES)
        report = await self.service.check_plan(
            {
                "title": "Add a parameter to helper",
                "edits": [
                    {"op": "change_signature", "target": names["helper"]},
                    # The class holds run, so changing it covers run.
                    {"id": "base", "op": "change_behaviour", "target": names["Base"]},
                    {"id": "app", "op": "change_behaviour", "target": "app.py:3"},
                    {"op": "change_behaviour", "target": "tests/test_base.py"},
                ],
            },
            repo,
            snapshot_id=snapshot,
        )
        self.assertEqual(report["title"], "Add a parameter to helper")
        self.assertEqual(report["verdict"], "no_known_gaps")
        self.assertIsNone(report["first_unplanned_break"])
        self.assertEqual(
            [(item["name"], item["covered_by"]) for item in report["covered"]["items"]],
            [("use", ["app"]), ("Base.run", ["base"]), ("test_helper", ["e4"])],
        )
        self.assertEqual(
            report["edits"][0]["must_change"],
            {"places": 3, "covered": 3, "not_covered": 0},
        )
        # Behaviour edits have a retest scope but nothing that must change.
        self.assertNotIn("must_change", report["edits"][1])
        self.assertIn("retest", report["edits"][1])

    async def test_unlinked_calls_keep_the_plan_from_reading_complete(self):
        repo, snapshot, names = await self.write(
            {
                **SOURCES,
                # Names helper, but no rule can tell which helper it calls.
                "dyn.py": "def dyn(obj):\n    return obj.helper()\n",
            }
        )
        report = await self.service.check_plan(
            [
                {"op": "rename", "target": names["helper"]},
                {"op": "change_behaviour", "target": names["Base"]},
                {"op": "change_behaviour", "target": "app.py"},
                {"op": "change_behaviour", "target": "tests/test_base.py"},
            ],
            repo,
            snapshot_id=snapshot,
        )
        self.assertEqual(report["verdict"], "not_fully_checked")
        self.assertEqual(report["not_fully_checked"], ["e1"])
        self.assertGreater(
            report["edits"][0]["completeness"]["unresolved_calls_with_these_names"],
            0,
        )

    async def test_unlinked_calls_by_a_common_name_still_count(self):
        # Many classes declare helper: an unlinked obj.helper() may still
        # be the one the plan changes, so it is counted.
        many = "".join(
            f"class C{i}:\n    def helper(self):\n        return {i}\n\n"
            for i in range(8)
        )
        repo, snapshot, names = await self.write(
            {
                **SOURCES,
                "many.py": many,
                "dyn.py": "def dyn(obj):\n    return obj.helper()\n",
            }
        )
        report = await self.service.check_plan(
            [{"op": "rename", "target": names["helper"]}],
            repo,
            snapshot_id=snapshot,
        )
        completeness = report["edits"][0]["completeness"]
        self.assertEqual(completeness["unresolved_calls_with_these_names"], 1)
        self.assertNotIn("common_names_not_counted", completeness)

    async def test_unknown_targets_and_additions(self):
        repo, snapshot, names = await self.write(SOURCES)
        report = await self.service.check_plan(
            [
                {"op": "remove", "target": "nothing.here"},
                {"op": "add", "target": "refunds service"},
            ],
            repo,
            snapshot_id=snapshot,
        )
        self.assertEqual(report["verdict"], "invalid_plan")
        self.assertEqual(
            [(e["id"], e["status"]) for e in report["edits"]],
            [("e1", "unknown_target"), ("e2", "not_checked")],
        )
        self.assertIn("nothing named nothing.here", report["edits"][0]["reason"])

    async def test_removing_a_handler_breaks_the_clients_of_its_route(self):
        repo, snapshot, names = await self.write(SERVICES, contracts=True)
        report = await self.service.check_plan(
            [{"op": "remove", "target": names["item"]}], repo, snapshot_id=snapshot
        )
        self.assertEqual(report["verdict"], "gaps")
        (site,) = report["scope_gap"]["items"]
        self.assertEqual(
            (site["name"], site["file"], site["relations"], site["via"]),
            ("fetch", "web/clients.py", ["REQUESTS"], ["GET /api/items/{item_id}"]),
        )
        # A body change of the handler keeps the route: nothing must change,
        # but the client in the other service needs re-testing.
        report = await self.service.check_plan(
            [{"op": "change_behaviour", "target": names["item"]}],
            repo,
            snapshot_id=snapshot,
        )
        self.assertEqual(report["scope_gap"]["places"], 0)
        self.assertEqual(
            report["edits"][0]["retest"]["crosses_contracts"],
            ["HttpRoute GET /api/items/{item_id}"],
        )

    async def test_changing_a_route_changes_its_handler_and_its_clients(self):
        repo, snapshot, names = await self.write(SERVICES, contracts=True)
        report = await self.service.check_plan(
            [
                {
                    "id": "route",
                    "op": "change_signature",
                    "target": "GET /api/items/{item_id}",
                },
                {"id": "server", "op": "change_signature", "target": "orders/main.py"},
            ],
            repo,
            snapshot_id=snapshot,
        )
        self.assertEqual(report["verdict"], "gaps")
        self.assertEqual(report["edits"][0]["resolved"]["kind"], "HttpRoute")
        self.assertEqual(
            [(i["name"], i["relations"]) for i in report["covered"]["items"]],
            [("item", ["HANDLES"])],
        )
        self.assertEqual(
            [
                (i["name"], i["relations"], i["needed_by"])
                for i in report["scope_gap"]["items"]
            ],
            [("fetch", ["REQUESTS"], ["route"])],
        )
