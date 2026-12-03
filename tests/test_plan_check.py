"""Checking a plan of typed edits against a stored snapshot."""

import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from deepthought.analysis_tools import ServiceContractTool, TreeSitterTool
from deepthought.analysis_tools.data_contracts import DataContractTool
from deepthought.graph_queries import GraphQueryService
from deepthought.plan_check import parse_plan
from deepthought.storage.graph import (
    Neo4jConnectionManager,
    WriteCoordinator,
    setup_schema,
)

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
                "only change_signature, remove, rename take parts",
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
        from deepthought.plan_check import UnknownParts, split_by_parts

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

    async def test_replacing_an_object_forces_its_records_api_hooks(self):
        # A hook names its object only in a decorator string; nothing else
        # references it, yet it must move with the object.
        repo, snapshot, names = await self.write(
            {
                "decorators.ts": (
                    "export function WorkspaceQueryHook(k: string): ClassDecorator {\n"
                    "  return () => undefined;\n"
                    "}\n"
                ),
                "entity.ts": "export class TaskWorkspaceEntity {\n  title = '';\n}\n",
                "hook.ts": (
                    "import { WorkspaceQueryHook } from './decorators';\n"
                    "@WorkspaceQueryHook('task.destroyOne')\n"
                    "export class TaskDestroyOnePreQueryHook {\n"
                    "  async execute(): Promise<void> {}\n"
                    "}\n"
                ),
            },
            contracts=True,
        )
        report = await self.service.check_plan(
            {
                "edits": [
                    {
                        "op": "replace",
                        "target": names["TaskWorkspaceEntity"],
                        "replacement": "TaskEntity",
                    }
                ]
            },
            repo,
            snapshot_id=snapshot,
        )
        self.assertEqual(
            [i["name"] for i in report["scope_gap"]["items"]],
            ["TaskDestroyOnePreQueryHook.execute"],
        )

    async def test_moving_a_store_changes_the_constructors_that_wire_it(self):
        # A method reaches the table through its entity; the store client it
        # uses comes in through its class constructor, which changes too.
        files = {
            "decorators.ts": (
                "export function WorkspaceQueryHook(k: string): ClassDecorator {\n"
                "  return () => undefined;\n"
                "}\n"
            ),
            "entity.ts": "export class TaskWorkspaceEntity {\n  title = '';\n}\n",
            "hook.ts": (
                "import { WorkspaceQueryHook } from './decorators';\n"
                "@WorkspaceQueryHook('task.destroyOne')\n"
                "export class TaskDestroyOnePreQueryHook {\n"
                "  async execute(): Promise<void> {}\n"
                "}\n"
            ),
            "service.ts": (
                "import { TaskWorkspaceEntity } from './entity';\n"
                "export class TaskService {\n"
                "  constructor(private readonly manager: object) {}\n"
                "  find(): TaskWorkspaceEntity {\n"
                "    const task: TaskWorkspaceEntity = new TaskWorkspaceEntity();\n"
                "    return task;\n"
                "  }\n"
                "}\n"
            ),
        }
        repo, snapshot, names = await self.write(files, contracts=True)

        async def gap(op):
            edit = {"op": op, "target": names["TaskWorkspaceEntity"]}
            if op == "replace":
                edit["replacement"] = "TaskEntity"
            report = await self.service.check_plan(
                {"edits": [edit]}, repo, snapshot_id=snapshot
            )
            return {i["name"]: i for i in report["scope_gap"]["items"]}

        moved = await gap("replace")
        self.assertIn("TaskService.find", moved)
        self.assertIn("TaskService.constructor", moved)
        self.assertEqual(moved["TaskService.constructor"]["relations"], ["WIRES"])
        self.assertEqual(
            moved["TaskService.constructor"]["evidence_type"], "pattern_matched"
        )
        self.assertNotIn("TaskService.constructor", await gap("change_signature"))

    async def test_replacing_a_records_object_moves_its_entity_class(self):
        # The object alone has no code users: they use its entity class,
        # which moves with it.
        repo, snapshot, names = await self.write(
            {
                "decorators.ts": (
                    "export function WorkspaceQueryHook(k: string): ClassDecorator {\n"
                    "  return () => undefined;\n"
                    "}\n"
                ),
                "entity.ts": "export class TaskWorkspaceEntity {\n  title = '';\n}\n",
                "hook.ts": (
                    "import { WorkspaceQueryHook } from './decorators';\n"
                    "@WorkspaceQueryHook('task.destroyOne')\n"
                    "export class TaskDestroyOnePreQueryHook {\n"
                    "  async execute(): Promise<void> {}\n"
                    "}\n"
                ),
                "service.ts": (
                    "import { TaskWorkspaceEntity } from './entity';\n"
                    "export function find(): TaskWorkspaceEntity {\n"
                    "  return new TaskWorkspaceEntity();\n"
                    "}\n"
                ),
            },
            contracts=True,
        )
        report = await self.service.check_plan(
            {
                "edits": [
                    {"op": "replace", "target": "task", "replacement": "core.task"}
                ]
            },
            repo,
            snapshot_id=snapshot,
        )
        self.assertEqual(
            sorted(i["name"] for i in report["scope_gap"]["items"]),
            ["TaskDestroyOnePreQueryHook.execute", "find"],
        )

    async def test_a_table_no_class_maps_to_moves_no_class_by_its_name(self):
        # A records object named like a table is not taken to be its store:
        # without a link from the code, no entity class moves with the table.
        repo, snapshot, names = await self.write(
            {
                "decorators.ts": (
                    "export function WorkspaceQueryHook(k: string): ClassDecorator {\n"
                    "  return () => undefined;\n"
                    "}\n"
                ),
                "entity.ts": "export class TaskWorkspaceEntity {\n  title = '';\n}\n",
                "hook.ts": (
                    "import { WorkspaceQueryHook } from './decorators';\n"
                    "@WorkspaceQueryHook('task.destroyOne')\n"
                    "export class TaskDestroyOnePreQueryHook {\n"
                    "  async execute(): Promise<void> {}\n"
                    "}\n"
                ),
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

    async def test_unlinked_calls_by_a_common_name_do_not_count(self):
        # Many classes declare helper: an unlinked obj.helper() is almost
        # never the one the plan changes.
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
        self.assertEqual(completeness["unresolved_calls_with_these_names"], 0)
        self.assertEqual(completeness["common_names_not_counted"], ["helper"])
        self.assertNotEqual(report["verdict"], "not_fully_checked")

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
