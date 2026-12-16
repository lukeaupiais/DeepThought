"""Building a plan one edit at a time, with an answer to each edit."""

import os
import time
import unittest

import test_plan_check
from test_plan_check import READY, SOURCES


@unittest.skipUnless(
    READY and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j and the python extra",
)
class PlanSessionTests(unittest.IsolatedAsyncioTestCase):
    # The graph set-up of the plan check tests, not their tests.
    asyncSetUp = test_plan_check.PlanCheckTests.asyncSetUp
    remove = test_plan_check.PlanCheckTests.remove
    write = test_plan_check.PlanCheckTests.write

    async def open(self, files=SOURCES):
        repo, snapshot, names = await self.write(files)
        session = await self.service.open_plan(
            repo, snapshot_id=snapshot, title="Add a parameter to helper"
        )
        return repo, snapshot, names, session["session_id"]

    async def test_each_edit_answers_with_what_it_changes(self):
        repo, snapshot, names, plan = await self.open()

        started = time.perf_counter()
        answer = await self.service.add_plan_edit(
            plan, {"id": "sig", "op": "change_signature", "target": names["helper"]}
        )
        self.assertLess(time.perf_counter() - started, 5)
        self.assertIn("sig: change the signature of helper", answer["says"])
        self.assertIn("breaks 3 places in 3 files", answer["says"])
        self.assertIn("its edits name 0, 3 more must change", answer["plan_now"])
        self.assertTrue(answer["complete"].startswith("Complete:"))
        self.assertEqual(names_in(answer["must_change"]), ["use", "Base.run"])
        # Tests are listed apart, by file.
        self.assertEqual(
            answer["must_change"]["tests"]["files"], ["tests/test_base.py"]
        )
        self.assertIn("app.py:4 use: calls helper", lines(answer["must_change"]))
        self.assertTrue(
            answer["next"].startswith(
                'addPlanEdit(op="change_behaviour", target="app.py:4")'
            )
        )
        self.assertIn("\napp.py:4 use", answer["paste"])
        self.assertTrue(answer["paste"].startswith("2 places. Paste every line"))
        self.assertNotIn("qualified_name", str(answer))

        # Changing the class covers its method, and re-tests its users.
        answer = await self.service.add_plan_edit(
            plan, {"id": "base", "op": "change_behaviour", "target": names["Base"]}
        )
        self.assertEqual(
            [n.split(":")[-1] for n in answer["now_covered"]], [" calls helper"]
        )
        self.assertIn("Base.run", answer["now_covered"][0])
        self.assertIn("its edits name 1, 2 more must change", answer["plan_now"])
        self.assertNotIn("must_change", answer)
        self.assertNotIn("reopened", answer)

        answer = await self.service.add_plan_edit(
            plan, {"op": "change_behaviour", "target": "app.py:3"}
        )
        self.assertEqual(answer["edit"], "e1")
        # Its re-test places come with their own paste, every one of them.
        retest = lines(answer["retest"])
        self.assertTrue(retest)
        for line in retest:
            self.assertIn(line.split(": ")[0], answer["retest_paste"])
        answer = await self.service.add_plan_edit(
            plan,
            {
                "op": "change_behaviour",
                "target": "tests/test_base.py",
                "parts": ["test_helper"],
            },
        )
        self.assertIn("its edits name 3, 0 more must change", answer["plan_now"])
        self.assertTrue(answer["next"].startswith("Nothing open"))

        # Dropping an edit reopens what only it covered.
        answer = await self.service.drop_plan_edit(plan, "base")
        self.assertTrue(answer["says"].startswith("Dropped base: change the behaviour"))
        self.assertEqual(names_in(answer["reopened"]), ["Base.run"])
        self.assertIn("1 more must change", answer["plan_now"])
        self.assertIn("Base.run", answer["next"])

        # The session's plan is a plan checkPlan takes, with the same answer.
        status = self.service.plan_status(plan)
        self.assertIn("1 more must change", status["says"])
        self.assertEqual(names_in(status["open"]), ["Base.run"])
        report = await self.service.check_plan(
            status["plan"], repo, snapshot_id=snapshot
        )
        self.assertEqual(report["scope_gap"]["places"], 1)
        self.assertEqual(report["first_unplanned_break"]["name"], "Base.run")

    async def test_several_targets_are_added_in_one_call(self):
        repo, snapshot, names, plan = await self.open()
        answer = await self.service.add_plan_edits(
            plan,
            [
                {"op": "change_signature", "target": names["helper"]},
                {"op": "change_behaviour", "target": "app.py:4"},
            ],
        )
        self.assertEqual(len(answer["added"]), 2)
        self.assertIn("Added 2 edit(s)", answer["says"])
        status = self.service.plan_status(plan)
        self.assertEqual(len(status["edits"]), 2)
        self.assertNotIn("app.py:4 use", answer.get("paste") or "")

    async def test_edits_of_several_ops_answer_briefly(self):
        repo, snapshot, names, plan = await self.open()
        answer = await self.service.add_plan_edits(
            plan,
            [
                {"id": "sig", "op": "change_signature", "target": names["helper"]},
                {"op": "change_behaviour", "target": "app.py:4"},
                {"op": "remove", "target": "no_such_thing_anywhere"},
            ],
            brief=True,
        )
        self.assertEqual(answer["added"], ["sig", "e1"])
        self.assertEqual(len(answer["not_added"]), 1)
        self.assertEqual(answer["open_places"], 2)
        self.assertEqual(answer["new_places"], 2)
        self.assertIn("Added 2 edit(s)", answer["says"])
        self.assertIn("getPlan(", answer["says"])
        self.assertIn("Base.run", answer["next"])
        for long in ("must_change", "paste", "plan_now", "retest"):
            self.assertNotIn(long, answer)
        status = self.service.plan_status(plan)
        self.assertEqual(len(status["edits"]), 2)
        self.assertIn("2 more must change", status["says"])

    async def test_check_plan_reads_like_the_session(self):
        repo, snapshot, names, _ = await self.open()
        sessions = len(self.service._plan_sessions)
        answer = await self.service.check_plan_answer(
            [
                {"id": "sig", "op": "change_signature", "target": names["helper"]},
                {"op": "change_behaviour", "target": "app.py:4"},
            ],
            repo,
            snapshot_id=snapshot,
        )
        self.assertEqual(answer["verdict"], "gaps")
        self.assertTrue(answer["says"].startswith("2 places in 2 files"))
        self.assertIn("must change with the plan's edits", answer["says"])
        self.assertIn("name 1 of 3", answer["says"])
        self.assertTrue(answer["edits"][0].startswith("sig: change the signature"))
        self.assertIn("re-test 2 places", answer["edits"][1])
        self.assertEqual(answer["edits"][1].count("re-test"), 1)
        self.assertEqual(names_in(answer["missed"]), ["Base.run"])
        self.assertIn(
            "1 place in 1 file are in tests", answer["missed"]["tests"]["says"]
        )
        self.assertTrue(answer["next"].startswith('Add {"op": "change_'))
        self.assertNotIn("addPlanEdit", answer["next"])
        self.assertNotIn("qualified_name", str(answer))
        # The check leaves no session behind.
        self.assertEqual(len(self.service._plan_sessions), sessions)

    async def test_unlinked_calls_keep_coverage_from_reading_complete(self):
        _, _, names, plan = await self.open(
            {**SOURCES, "dyn.py": "def dyn(obj):\n    return obj.helper()\n"}
        )
        answer = await self.service.add_plan_edit(
            plan, {"op": "rename", "target": names["helper"]}
        )
        self.assertTrue(answer["complete"].startswith("Not complete:"))
        self.assertIn("named helper could not be linked", answer["complete"])
        for target, parts in (
            (names["Base"], None),
            ("app.py", ["use"]),
            ("tests/test_base.py", ["test_helper"]),
        ):
            answer = await self.service.add_plan_edit(
                plan,
                {"op": "change_behaviour", "target": target}
                | ({"parts": parts} if parts else {}),
            )
        self.assertIn("0 more must change", answer["plan_now"])
        status = self.service.plan_status(plan)
        self.assertIn("calls named helper", status["next"])
        self.assertTrue(status["complete"].startswith("Not complete:"))

    async def test_parts_split_must_change_from_retest(self):
        repo, snapshot, names, plan = await self.open(test_plan_check.STORE)
        answer = await self.service.add_plan_edit(
            plan,
            {"op": "change_signature", "target": names["Store"], "parts": ["save"]},
        )
        self.assertIn("(changing save only)", answer["says"])
        self.assertIn("1 more use only parts that stay (find 1)", answer["says"])
        self.assertEqual(names_in(answer["must_change"]), ["make", "write"])
        self.assertEqual(names_in(answer["retest"]), ["read"])
        answer = await self.service.add_plan_edit(
            plan,
            {"op": "change_signature", "target": names["Store"], "parts": ["nope"]},
        )
        self.assertEqual(answer["status"], "unknown_part")

    async def test_a_target_named_like_another_says_so(self):
        repo, snapshot, names = await self.write(
            {
                "entity.ts": "export class Task {\n  title = '';\n}\n",
                "migrations/001_task.sql": "CREATE TABLE task (id integer);\n",
            },
            data=True,
        )
        plan = (await self.service.open_plan(repo, snapshot_id=snapshot))["session_id"]
        answer = await self.service.add_plan_edit(
            plan, {"op": "remove", "target": f"{repo}::.::db-table::task"}
        )
        self.assertIn("also named alike: Task (class, entity.ts:1", answer["says"])

    async def test_a_member_two_readers_record_is_one_target(self):
        repo, snapshot, names = await self.write(
            {
                "panel.ts": "export class Panel {\n"
                "  handle = (n: number) => n + 1;\n"
                "}\n",
                "use.ts": "import { Panel } from './panel';\n"
                "export function run(p: Panel) {\n"
                "  return p.handle(1);\n"
                "}\n",
            }
        )
        plan = (await self.service.open_plan(repo, snapshot_id=snapshot))["session_id"]
        answer = await self.service.add_plan_edit(
            plan, {"op": "change_signature", "target": "Panel.handle"}
        )
        self.assertNotEqual(answer.get("status"), "unknown_target", answer)

    async def test_bad_targets_and_sessions(self):
        _, _, names, plan = await self.open()
        answer = await self.service.add_plan_edit(
            plan, {"op": "remove", "target": "nothing.here"}
        )
        self.assertEqual(answer["status"], "unknown_target")
        self.assertIn("Nothing", answer["says"])
        # A near miss answers with what it could have meant.
        answer = await self.service.add_plan_edit(
            plan, {"op": "remove", "target": "base.Run"}
        )
        self.assertIn("Base.run", answer["did_you_mean"][0])
        self.assertTrue(answer["next"].startswith('addPlanEdit(op="remove", target="'))
        self.assertEqual(self.service.plan_status(plan)["edits"], [])
        with self.assertRaisesRegex(ValueError, "no open plan session"):
            await self.service.add_plan_edit("plan-x", {"op": "add", "target": "x"})
        with self.assertRaisesRegex(ValueError, "op must be one of"):
            await self.service.add_plan_edit(plan, {"op": "delete", "target": "x"})
        await self.service.add_plan_edit(
            plan, {"id": "a", "op": "remove", "target": names["use"]}
        )
        with self.assertRaisesRegex(ValueError, "already has an edit a"):
            await self.service.add_plan_edit(
                plan, {"id": "a", "op": "remove", "target": names["top"]}
            )
        with self.assertRaisesRegex(ValueError, "no edit 'b'"):
            await self.service.drop_plan_edit(plan, "b")

    async def test_removing_a_class_names_its_members(self):
        repo, snapshot, names, plan = await self.open()
        answer = await self.service.add_plan_edit(
            plan, {"id": "gone", "op": "remove", "target": names["Base"]}
        )
        self.assertIn("remove Base", answer["says"])
        self.assertIn("with its 1 members (run)", answer["says"])
        # A behaviour change keeps the members: the line doesn't list them.
        answer = await self.service.add_plan_edit(
            plan, {"id": "same", "op": "change_behaviour", "target": names["Base"]}
        )
        self.assertNotIn("members", answer["says"])
        # Removing a whole file takes the declarations it defines along.
        answer = await self.service.add_plan_edit(
            plan, {"id": "file", "op": "remove", "target": "base.py"}
        )
        self.assertIn("with its 3 members (Base, run, helper)", answer["says"])

    async def test_a_change_passes_through_generated_code_to_its_users(self):
        # fetch is generated: regenerating it for a changed helper changes
        # it, so use, which calls fetch, changes too.
        files = {
            "pyproject.toml": '[project]\nname = "shop"\n',
            "shop/__init__.py": "",
            "shop/base.py": "def helper(x):\n    return x\n",
            "shop/orders_pb2.py": "# Generated by the protocol buffer compiler.  DO NOT EDIT!\nfrom shop.base import helper\n\n\n"
            "def fetch():\n    return helper(1)\n",
            "shop/app.py": "from shop.orders_pb2 import fetch\n\n\n"
            "def use():\n    return fetch()\n",
        }
        repo, snapshot, names = await self.write(files)
        plan = (await self.service.open_plan(repo, snapshot_id=snapshot))["session_id"]
        answer = await self.service.add_plan_edit(
            plan, {"op": "change_signature", "target": names["helper"]}
        )
        self.assertIn("use", names_in(answer["must_change"]))
        self.assertIn("shop/orders_pb2.py", str(answer))

    async def test_a_retyped_field_changes_the_fields_it_is_copied_into(self):
        # to_view copies a row's title into a view's, and from_draft a
        # draft's: one value in three fields.
        files = {
            "pyproject.toml": '[project]\nname = "shop"\n',
            "shop/__init__.py": "",
            "shop/models.py": "class Row:\n"
            "    def __init__(self):\n"
            "        self.title = ''\n"
            "        self.size = 0\n\n\n"
            "class Draft:\n"
            "    def __init__(self):\n"
            "        self.title = ''\n\n\n"
            "class View:\n"
            "    def __init__(self):\n"
            "        self.title = ''\n",
            "shop/convert.py": "from shop.models import Draft, Row, View\n\n\n"
            "def to_view(row: Row) -> View:\n"
            "    view = View()\n"
            "    view.title = row.title\n"
            "    return view\n\n\n"
            "def from_draft(draft: Draft) -> View:\n"
            "    view = View()\n"
            "    view.title = draft.title\n"
            "    return view\n",
        }
        repo, snapshot, names = await self.write(files)
        plan = (await self.service.open_plan(repo, snapshot_id=snapshot))["session_id"]
        retyped = await self.service.add_plan_edit(
            plan,
            {"op": "change_signature", "target": names["Row"], "parts": ["title"]},
        )
        self.assertIn("View.title: holds a copy of", str(retyped))
        self.assertNotIn("Draft.title", str(retyped))
        # A part with no copies lists none.
        other = await self.service.add_plan_edit(
            plan,
            {"op": "change_signature", "target": names["Row"], "parts": ["size"]},
        )
        self.assertNotIn("holds a copy", str(other))
        # Its behaviour can change without the copy changing type.
        same = await self.service.add_plan_edit(
            plan,
            {"op": "change_behaviour", "target": names["Row"]},
        )
        self.assertNotIn("holds a copy", str(same))

    async def test_an_edited_copy_offers_the_other_readers_of_its_source(self):
        # to_view copies a row's title into a view's; describe and shout read
        # the row's title too: the same datum, offered apart from the plan.
        files = {
            "pyproject.toml": '[project]\nname = "shop"\n',
            "shop/__init__.py": "",
            "shop/models.py": "class Row:\n"
            "    def __init__(self):\n"
            "        self.title = ''\n"
            "        self.size = 0\n\n\n"
            "class View:\n"
            "    def __init__(self):\n"
            "        self.title = ''\n"
            "        self.size = 0\n",
            "shop/convert.py": "from shop.models import Row, View\n\n\n"
            "def to_view(row: Row) -> View:\n"
            "    view = View()\n"
            "    view.title = row.title\n"
            "    view.size = row.size\n"
            "    return view\n",
            "shop/report.py": "from shop.models import Row, View\n\n\n"
            "def describe(row: Row) -> str:\n"
            "    return row.title\n\n\n"
            "def weigh(row: Row) -> int:\n"
            "    return row.size\n\n\n"
            "def show(view: View) -> str:\n"
            "    return view.title\n",
        }
        repo, snapshot, names = await self.write(files)
        plan = (await self.service.open_plan(repo, snapshot_id=snapshot))["session_id"]
        answer = await self.service.add_plan_edit(
            plan,
            {"op": "change_signature", "target": names["View"], "parts": ["title"]},
        )
        copied = answer["copied_from"]
        self.assertIn("Other readers of the copied-from value", copied["says"])
        self.assertIn("Row.title", copied["says"])
        listed = str(copied["places"])
        self.assertIn("describe: reads Row.title", listed)
        # Not the copy itself, nor readers of a part that stays.
        self.assertNotIn("to_view", listed)
        self.assertNotIn("weigh", listed)
        # The plan does not take them.
        self.assertNotIn("describe", str(self.service.plan_status(plan)))
        # Added with others in one call, the short answer offers them too.
        brief = await self.service.add_plan_edits(
            plan,
            [{"op": "change_signature", "target": names["View"], "parts": ["title"]}],
            brief=True,
        )
        self.assertIn("describe", str(brief["copied_from"]["places"]))
        # A field nothing is copied into offers nothing.
        answer = await self.service.add_plan_edit(
            plan, {"op": "change_behaviour", "target": names["Row"]}
        )
        self.assertNotIn("copied_from", answer)
        # A changed converter can change the datum it copies: the readers
        # of what it copies from are offered too, not the converter itself.
        answer = await self.service.add_plan_edit(
            plan, {"op": "change_behaviour", "target": names["to_view"]}
        )
        listed = str(answer["copied_from"]["places"])
        self.assertIn("describe: reads Row.title", listed)
        self.assertNotIn("to_view", listed)

    async def test_a_title_word_starts_a_library_name_part(self):
        from deepthought.planning.session import _start

        repo, snapshot, names, plan = await self.open()
        async with self.manager.driver.session(
            database=self.manager.database
        ) as session:
            await (
                await session.run(
                    "MATCH (f:File {repo_url: $repo, snapshot_id: $snap}) "
                    "WITH f LIMIT 1 UNWIND $names AS name "
                    "CREATE (p:ExternalPackage {repo_url: $repo, "
                    "snapshot_id: $snap, name: name}) "
                    "CREATE (f)-[:USES_PACKAGE]->(p)",
                    repo=repo,
                    snap=snapshot,
                    names=["grpcio", "@grpc/grpc-js", "prosemirror-view"],
                )
            ).consume()
        start = await _start(self.service, repo, snapshot, "Mirror every grpc call", 30)
        libs = [line.split(":")[0] for line in start["libraries"]]
        self.assertEqual(sorted(libs), ["@grpc/grpc-js", "grpcio"])

    async def test_a_suggested_target_resolves_with_its_label_and_twin_routes(self):
        files = {
            **test_plan_check.SERVICES,
            "orders/local.py": "from fastapi import FastAPI\n\n"
            "local = FastAPI()\n\n"
            '@local.get("/api/items/{item_id}")\n'
            "def local_item(item_id):\n"
            "    return item_id\n",
        }
        repo, snapshot, names = await self.write(files, contracts=True)
        plan = (
            await self.service.open_plan(
                repo, snapshot_id=snapshot, title="Change the items route"
            )
        )["session_id"]
        # The route is served twice: one contract to its client.
        answer = await self.service.add_plan_edit(
            plan,
            {
                "op": "change_signature",
                "target": "GET /api/items/{item_id} (HTTP route)",
            },
        )
        self.assertNotEqual(answer.get("status"), "unknown_target", answer)
        self.assertEqual(
            sorted(names_in(answer["must_change"])), ["item", "local_item"]
        )
        # Named by one copy's qualified name, it is still both.
        async with self.service.driver.session(database=self.service.database) as neo:
            result = await neo.run(
                "MATCH (h {repo_url: $repo})-[:HANDLES]->(c:Contract) "
                "WHERE h.name = 'local_item' RETURN c.qualified_name AS q",
                repo=repo,
            )
            (qualified,) = [row["q"] async for row in result]
        answer = await self.service.add_plan_edit(
            plan, {"op": "change_signature", "target": qualified}
        )
        self.assertNotEqual(answer.get("status"), "unknown_target", answer)
        self.assertIn("2 of them were already in the plan", answer["says"])

    async def test_a_behaviour_change_re_tests_the_clients_of_its_route(self):
        files = {
            **test_plan_check.SERVICES,
            "web/page.py": "from web.clients import fetch\n\n"
            "def show(item_id):\n"
            "    return fetch(item_id)\n",
        }
        repo, snapshot, names = await self.write(files, contracts=True)
        plan = (
            await self.service.open_plan(
                repo, snapshot_id=snapshot, title="Change how items are served"
            )
        )["session_id"]
        answer = await self.service.add_plan_edit(
            plan, {"op": "change_behaviour", "target": names["item"]}
        )
        self.assertNotIn("must_change", answer)
        self.assertIn("web/clients.py:", "\n".join(lines(answer["retest"])))
        self.assertIn("fetch", names_in(answer["retest"]))
        # The client's callers use the route too.
        self.assertIn("web/page.py", answer["retest_across_contract"]["paste"])

    async def test_an_add_inside_a_declaration_changes_it(self):
        repo, snapshot, names = await self.write(
            test_plan_check.SERVICES, contracts=True
        )
        plan = (
            await self.service.open_plan(
                repo, snapshot_id=snapshot, title="Log each item read"
            )
        )["session_id"]
        answer = await self.service.add_plan_edit(
            plan, {"op": "add", "target": "orders/main.py:7"}
        )
        self.assertIn("inside the existing", answer["says"])
        self.assertIn("item", answer["says"])
        self.assertIn("fetch", names_in(answer["retest"]))


class ServerTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(
        __import__("importlib").util.find_spec("mcp"), "Provision the mcp extra"
    )
    async def test_a_plan_outlives_the_client_connection(self):
        # The server opens a fresh service for every client connection; a
        # client that reconnects mid-plan must still find its plan.
        from unittest.mock import AsyncMock, patch

        from deepthought.apps.mcp_server import create_server

        manager = AsyncMock()
        with (
            patch(
                "deepthought.storage.graph.connection.Neo4jConnectionManager",
                return_value=manager,
            ),
            patch("deepthought.query.service.GraphQueryService.warm", AsyncMock()),
        ):
            low = create_server()._mcp_server
            async with low.lifespan(low) as first:
                first._plan_sessions["plan-1"] = {"id": "plan-1"}
            async with low.lifespan(low) as second:
                self.assertIsNot(second, first)
                self.assertIn("plan-1", second._plan_sessions)


class CodegenTests(unittest.TestCase):
    def test_a_grpc_method_names_its_generated_service_code(self):
        from deepthought.planning.session import _codegen_names

        names = _codegen_names({"name": "v1.Ledger/Transfer"})
        self.assertEqual(names["service"], "Ledger")
        self.assertEqual(names["stream"], "Ledger_Transfer")
        self.assertIsNone(_codegen_names({"name": "GET /x"}))

    def test_a_long_list_of_places_is_listed_not_edited_one_by_one(self):
        from deepthought.planning.session import _LIST_PAST, _next

        def site(i):
            return {"name": f"f{i}", "file": f"a/f{i}.go", "edits": {"e1"}}

        many = [site(i) for i in range(_LIST_PAST + 1)]
        said = _next(many, many, None)
        self.assertTrue(said.startswith(f"{_LIST_PAST + 1} places must change"))
        self.assertIn("put every line in the plan", said)
        self.assertIn("targets=[...]", said)

    def test_unlinked_calls_are_added_in_one_call(self):
        from deepthought.planning.session import _next

        state = {
            "unseen": {
                "ambiguous_calls_naming_it": [],
                "unlinked_calls_by_name": {"helper": 3},
            }
        }
        said = _next([], [], state)
        self.assertIn("Grep for calls named helper", said)
        self.assertIn("one addPlanEdit call with targets=[...]", said)

    def test_the_grep_step_moves_on_once_given(self):
        from deepthought.planning.session import _session_next

        names = {f"call{i}": 1 for i in range(6)}
        session = {
            "edits": {
                "e1": {
                    "root": {"name": "store"},
                    "unseen": {
                        "ambiguous_calls_naming_it": 0,
                        "unlinked_calls_by_name": names,
                    },
                }
            }
        }
        first = _session_next(session, [], [])
        self.assertIn("call0, call1, call2, call3", first)
        second = _session_next(session, [], [])
        self.assertIn("call4, call5", second)
        self.assertNotIn("call0", second)
        third = _session_next(session, [], [])
        self.assertFalse(third.startswith("Grep"), third)

    def test_a_title_names_where_a_top_down_plan_starts(self):
        from deepthought.planning.session import _start_answer, _title_words

        self.assertEqual(
            _title_words("Migrate the ledger from Thrift to gRPC"),
            ["grpc", "ledger", "thrift"],
        )
        self.assertIsNone(_start_answer([], []))
        start = _start_answer(
            [
                {
                    "kind": "GrpcMethod",
                    "owner": "Ledger",
                    "file": "api/ledger.proto",
                    "n": 16,
                    "first": "Ledger/GetBalance",
                }
            ],
            [{"name": "github.com/apache/thrift", "users": 458}],
        )
        self.assertEqual(
            start["contracts"],
            ["api/ledger.proto Ledger: 16 gRPC methods, e.g. Ledger/GetBalance"],
        )
        self.assertEqual(start["libraries"], ["github.com/apache/thrift: used by 458"])
        self.assertTrue(
            start["next"].startswith(
                'addPlanEdit(op="replace", target="Ledger/GetBalance"'
            )
        )

    def test_the_libraries_the_title_names_are_recalled_once_groups_are_done(self):
        from deepthought.planning.session import _LIST_PAST, _session_next

        def edit(root):
            return {
                "root": root,
                "unseen": {
                    "ambiguous_calls_naming_it": 0,
                    "unlinked_calls_by_name": {},
                },
            }

        session = {
            "start": [
                {"owner": "Orders", "says": "2 gRPC method(s) of Orders"},
                {"owner": "orders", "says": "1 table(s) of orders"},
                {"package": "rpclib", "says": "library rpclib (used by 40)"},
                {"package": "httplib", "says": "library httplib (used by 9)"},
            ],
            "edits": {"e1": edit({"name": "Orders/Get", "service": "Orders"})},
        }
        # A contract group is still open: the step stays on the places.
        many = [
            {"name": f"f{i}", "file": f"a/f{i}.go", "edits": {"e1"}}
            for i in range(_LIST_PAST + 1)
        ]
        said = _session_next(session, many, [])
        self.assertTrue(said.startswith(f"{_LIST_PAST + 1} places"), said)
        session["edits"]["e2"] = edit({"name": "orders", "table": "orders"})
        session["edits"]["e3"] = edit({"name": "httplib"})
        said = _session_next(session, [], [])
        self.assertTrue(said.startswith("The plan title also names library rpclib"))
        self.assertNotIn("httplib", said)
        self.assertIn("targets=[...]", said)
        self.assertIn("Then: Nothing open", said)
        # Given once.
        self.assertTrue(_session_next(session, [], []).startswith("Nothing open"))

    def test_a_group_pastes_its_own_places_and_a_long_plan_pastes_by_file(self):
        from deepthought.query import answer_format as fmt
        from deepthought.planning import session as plan_session

        places = [
            fmt.Place(f"{c}/f{i}.go", i + 1, f"F{i}", "calls", component=c)
            for c, n in (("sdk", 4), ("server", 3))
            for i in range(n)
        ]
        own = plan_session._paste(places, "plan-1", group="server")
        self.assertTrue(own.startswith("3 places."), own)
        self.assertNotIn("sdk/", own)
        old = plan_session.PASTE
        plan_session.PASTE = 2
        try:
            capped = plan_session._paste(places, "plan-1")
        finally:
            plan_session.PASTE = old
        self.assertTrue(capped.startswith("7 places in 7 files."), capped)
        self.assertIn("\nsdk/f0.go: F0 (1)", capped)


def lines(grouped):
    """Every place line of a grouped answer."""
    return [line for g in grouped["by_component"] for line in g["places"]]


def names_in(grouped):
    """The place names of a grouped answer, in order."""
    return [line.split(" ", 1)[1].split(":")[0] for line in lines(grouped)]


if __name__ == "__main__":
    unittest.main()
