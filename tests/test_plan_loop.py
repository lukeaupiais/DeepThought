"""Plans refined in rounds and kept in the graph like commits."""

import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4
from unittest import mock

import test_plan_check
from test_plan_check import READY, SOURCES
from deepthought.query import blast_radius
from deepthought.planning import (
    loop as plan_loop,
    session as plan_session,
    statements as plan_statements,
)
from deepthought.common import call_budget
from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool
from deepthought.analysis.engine.write_coordinator import WriteCoordinator

# Why a test's shape step changes every user.
BREAK = "every user must change"


def asked(answer):
    """The questions an answer asks next, those keeping the plan from green
    and the others, one line each."""
    now = answer.get("answer_now") or {}
    return "\n".join(list(now.get("first") or ()) + list(now.get("also") or ()))


SHOP = {
    "pyproject.toml": '[project]\nname = "shop"\n',
    "db/schema.sql": "CREATE TABLE accounts (id int, email text);\n",
    "app/api.py": "import sqlite3\n"
    "import requests\n"
    "from fastapi import FastAPI\n"
    "\n"
    "app = FastAPI()\n"
    "\n"
    "def load(conn, key):\n"
    '    return conn.execute("SELECT email FROM accounts WHERE id = ?", (key,))\n'
    "\n"
    "def can_view(user, key):\n"
    "    if user != key:\n"
    "        raise PermissionError(key)\n"
    "\n"
    '@app.get("/account")\n'
    "def show(user: int, key: int):\n"
    "    can_view(user, key)\n"
    '    conn = sqlite3.connect("shop.db")\n'
    "    return load(conn, key)\n"
    "\n"
    '@app.post("/mail")\n'
    "def mail(payload: dict):\n"
    "    return payload\n"
    "\n"
    '@app.post("/share")\n'
    "def share(user: int, key: int):\n"
    "    can_view(user, key)\n"
    '    conn = sqlite3.connect("shop.db")\n'
    "    account = load(conn, key)\n"
    '    requests.post("http://shop/mail", json={"to": account})\n'
    "\n"
    "def digest():\n"
    '    conn = sqlite3.connect("shop.db")\n'
    "    account = load(conn, 1)\n"
    '    requests.post("http://shop/mail", json={"to": account})\n',
}


# The check answers yes or no; the code that loads the account passes a
# "no" on as a failure it returns, which its callers test.
PASSED_ON = {
    **SHOP,
    "app/api.py": "import sqlite3\n"
    "import requests\n"
    "from fastapi import FastAPI, HTTPException\n"
    "\n"
    "app = FastAPI()\n"
    "\n"
    "def load(conn, key):\n"
    '    return conn.execute("SELECT email FROM accounts WHERE id = ?", (key,))\n'
    "\n"
    "def can_view(user, key):\n"
    "    return user == key\n"
    "\n"
    "def load_if_allowed(user, key):\n"
    "    if not can_view(user, key):\n"
    '        return None, "forbidden"\n'
    '    conn = sqlite3.connect("shop.db")\n'
    "    return load(conn, key), None\n"
    "\n"
    '@app.get("/account")\n'
    "def show(user: int, key: int):\n"
    "    account, error = load_if_allowed(user, key)\n"
    "    if error is not None:\n"
    "        raise HTTPException(403)\n"
    '    conn = sqlite3.connect("shop.db")\n'
    "    return load(conn, key)\n"
    "\n"
    '@app.post("/share")\n'
    "def share(user: int, key: int):\n"
    "    _, error = load_if_allowed(user, key)\n"
    "    if error:\n"
    "        raise HTTPException(403, error)\n"
    '    conn = sqlite3.connect("shop.db")\n'
    "    account = load(conn, key)\n"
    '    requests.post("http://shop/mail", json={"to": account})\n'
    "\n"
    '@app.post("/mail")\n'
    "def mail(payload: dict):\n"
    "    return payload\n"
    "\n"
    "def digest():\n"
    '    conn = sqlite3.connect("shop.db")\n'
    "    account = load(conn, 1)\n"
    '    requests.post("http://shop/mail", json={"to": account})\n',
}


@unittest.skipUnless(
    READY and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j and the python extra",
)
class PlanLoopTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_plan_check.PlanCheckTests.asyncSetUp
    remove = test_plan_check.PlanCheckTests.remove
    write = test_plan_check.PlanCheckTests.write

    async def plan_nodes(self, plan, query):
        async with self.manager.driver.session(database=self.manager.database) as s:
            return await (await s.run(query, plan=plan)).data()

    async def open(self):
        repo, snapshot, names = await self.write(SOURCES)
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Make helper take a flag",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        return plan, names

    @unittest.skipUnless(
        os.environ.get("DEEPTHOUGHT_NEO4J_SINGLE_SNAPSHOT_TEST") == "1",
        "Raw Cypher needs a database holding only this test's snapshot",
    )
    async def test_raw_cypher_still_works_once_a_plan_is_kept(self):
        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": BREAK,
                }
            ],
        )
        exported = await plan_loop.export_plan(self.service, plan)
        repo, snapshot = exported["repo"], exported["snapshot"]
        query = "MATCH (n:Symbol) RETURN count(n) > 0 AS any"
        raw = await self.service.query_cypher(
            query, {}, repo, snapshot_id=snapshot, allow_database_scope=True
        )
        self.assertEqual(raw["items"], [{"any": True}])
        # A plan of another repository in the same database still blocks it.
        other = "plan-other-" + plan
        await self.plan_nodes(
            other,
            "CREATE (:Layer {layer_id: $plan, repo_url: 'elsewhere'})",
        )
        self.addAsyncCleanup(
            self.plan_nodes, other, "MATCH (n) WHERE n.layer_id = $plan DETACH DELETE n"
        )
        with self.assertRaises(ValueError):
            await self.service.query_cypher(
                query, {}, repo, snapshot_id=snapshot, allow_database_scope=True
            )

    async def test_the_viewer_reads_a_graph_plan_without_writing(self):
        from deepthought.apps.viewer.maps.system import SystemViews

        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": BREAK,
                }
            ],
        )
        await plan_loop.edit_plan(
            self.service, plan=plan, decide=["app.py"]
        )
        exported = await plan_loop.export_plan(self.service, plan)
        repo, snapshot = exported["repo"], exported["snapshot"]
        count = "MATCH (n) WHERE n.layer_id STARTS WITH $plan RETURN count(n) AS n"
        before = await self.plan_nodes(plan, count)

        views = SystemViews(self.manager.driver, database=self.manager.database)
        listed = await views.graph_plans(repo)
        self.assertEqual([p["name"] for p in listed], [f"graph:{plan}"])
        self.assertEqual(listed[0]["branch"], "draft")
        self.assertEqual(listed[0]["title"], "Make helper take a flag")
        drawn = await views.plan(repo, snapshot, f"graph:{plan}")
        roles = {(p["file"], p["role"]) for p in drawn["places"]}
        self.assertIn(("app.py", "change"), roles)
        self.assertEqual(len(drawn["places"]), len(exported["places"]), drawn["places"])
        summary, marked, lines = await views._plan_marks(
            repo, snapshot, f"graph:{plan}"
        )
        # A change_signature step proposes one modified piece of code.
        self.assertEqual(summary["planned"], {"added": 0, "removed": 0, "changed": 1})
        self.assertEqual(lines, [])
        self.assertGreaterEqual(len(marked), len(drawn["places"]))
        # Proposed code is drawn where it goes: by the file it is about, by
        # the first file under a folder, or by the file declaring a name.
        anchored = await views._anchor_overlay(
            repo,
            snapshot,
            [
                {
                    "step": "e1",
                    "op": "add",
                    "uses": [],
                    "name": "n",
                    "target": "app.py",
                    "node": None,
                    "links": [],
                },
                {
                    "step": "e2",
                    "op": "add",
                    "uses": [],
                    "name": "m",
                    "target": names["helper"],
                    "node": None,
                    "links": [],
                },
                {
                    "step": "e3",
                    "op": "add",
                    "uses": [],
                    "name": "z",
                    "target": "nowhere/",
                    "node": None,
                    "links": [],
                },
            ],
        )
        self.assertEqual(anchored[0]["anchor"], "app.py")
        self.assertIsNotNone(anchored[1]["anchor"])
        self.assertIsNone(anchored[2]["anchor"])
        self.assertEqual(summary["source"], "graph")
        self.assertEqual(sum(summary["places"].values()), len(drawn["places"]))
        self.assertFalse(summary["other_snapshot"])
        with self.assertRaises(ValueError):
            await views.plan(repo, snapshot, "graph:plan-missing")
        # Reading wrote nothing.
        self.assertEqual(await self.plan_nodes(plan, count), before)

    async def test_a_draft_answer_is_checked_against_the_plan(self):
        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": BREAK,
                }
            ],
        )
        draft = (
            "- `base.py:5` `helper` takes a flag; `Base.run` passes it.\n"
            "- app.py:3 `use()` passes the flag, and `top()` too.\n"
            "- app.py: `top` not affected.\n"
        )
        checked = await plan_loop.check_plan(self.service, plan, answer=draft)
        self.assertEqual(checked["answer_not_in_plan"], ["app.py: top (6)"])
        self.assertIn("add a step", checked["answer_check"])
        clean = await plan_loop.check_plan(
            self.service, plan, answer="- app.py:3 `use()` passes the flag.\n"
        )
        self.assertEqual(clean["answer_not_in_plan"], "none")
        self.assertNotIn("answer_check", clean)
        # A type named without the members the plan changes in it.
        typed = await plan_loop.check_plan(
            self.service, plan, answer="- base.py:4 `Base` passes the flag.\n"
        )
        self.assertEqual(typed["answer_members"], ["base.py: Base: run"], typed)
        self.assertIn("Name each member", typed["answer_check"])
        named = await plan_loop.check_plan(
            self.service, plan, answer="- base.py:4 `Base.run` passes the flag.\n"
        )
        self.assertNotIn("answer_members", named)

    async def test_a_draft_answer_is_told_what_of_the_plan_it_leaves_out(self):
        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": BREAK,
                }
            ],
        )
        # The callers the changed signature forces stay must changes; an
        # answer naming only the changed declaration leaves them out.
        only = await plan_loop.check_plan(
            self.service, plan, answer="- `base.py:5` `helper` takes a flag.\n"
        )
        self.assertTrue(only["answer_omits"], only)
        self.assertIn("Name each with why", only["answer_check"])
        omitted = {
            n
            for line in only["answer_omits"]
            for n in line.split(": ", 1)[1].split(", ")
        }
        whole = await plan_loop.check_plan(
            self.service,
            plan,
            answer="- `base.py:5` `helper` takes a flag.\n"
            + "".join(
                f"- {line.split(': ', 1)[0]}: "
                + ", ".join(f"`{n}`" for n in line.split(": ", 1)[1].split(", "))
                + " pass it.\n"
                for line in only["answer_omits"]
            ),
        )
        self.assertNotIn("answer_omits", whole, omitted)

    async def test_the_places_a_draft_names_go_into_the_plan(self):
        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": BREAK,
                }
            ],
        )
        out = await plan_loop.check_plan(
            self.service,
            plan,
            answer="- `base.py:5` `helper` takes a flag.\n"
            "- app.py:3 `use()` passes the flag.\n",
            report=True,
        )
        self.assertIn("answer_recorded", out)
        # A report names the plan-written answer; it is given when asked.
        self.assertNotIn("final_answer", out)
        self.assertIn("final_answer", out["more_parts"])
        out = await plan_loop.check_plan(
            self.service,
            plan,
            answer="- `base.py:5` `helper` takes a flag.\n"
            "- app.py:3 `use()` passes the flag.\n",
            report=True,
            parts=["final_answer"],
        )
        exported = await plan_loop.export_plan(self.service, plan)
        use = [p for p in exported["places"] if p["name"].endswith("use")]
        self.assertTrue(use and use[0]["decided"], use)
        self.assertEqual(use[0]["verdict"], "change")
        self.assertIn("passes the flag", use[0]["reason"])
        # The final answer comes from the plan: the step's target and the
        # recorded caller, each with its reason.
        final = out["final_answer"]
        self.assertIn("`base.py`", final)
        self.assertIn("passes the flag", final)

    async def test_a_later_draft_sends_only_the_files_it_changes(self):
        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": BREAK,
                }
            ],
        )
        draft = (
            "## Changes\n"
            "- `base.py:5` `helper` takes a flag.\n"
            "- app.py:3 `use()` passes the flag, and `top()` too.\n"
        )
        first = await plan_loop.check_plan(self.service, plan, answer=draft)
        self.assertEqual(first["answer_not_in_plan"], ["app.py: top (6)"])
        self.assertNotIn("answer_kept", first)
        # Only app.py changed: base.py's line is kept and checked with it.
        fixed = await plan_loop.check_plan(
            self.service, plan, answer="- app.py:3 `use()` passes the flag.\n"
        )
        self.assertEqual(fixed["answer_not_in_plan"], "none")
        self.assertIn("1 line(s)", fixed["answer_kept"])
        # A draft naming no file checks the kept draft again.
        again = await plan_loop.check_plan(self.service, plan, answer="same")
        self.assertEqual(again["answer_not_in_plan"], "none")
        self.assertIn("2 line(s)", again["answer_kept"])
        # The kept base.py line still counts: naming the type alone there.
        typed = await plan_loop.check_plan(
            self.service, plan, answer="- base.py:4 `Base` passes the flag.\n"
        )
        self.assertEqual(typed["answer_members"], ["base.py: Base: run"], typed)
        back = await plan_loop.check_plan(
            self.service, plan, answer="- app.py:3 `use()` and `top()` pass it.\n"
        )
        self.assertIn("app.py: top (6)", back["answer_not_in_plan"])
        self.assertEqual(back["answer_members"], ["base.py: Base: run"], back)

    async def test_a_shape_step_suggests_the_edits_it_forces(self):
        # A changed signature breaks every resolved caller: each is a
        # suggested edit, in the plan without a decision, as a refactoring
        # tool updates every reference.
        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": "every caller must pass the flag",
                }
            ],
        )
        exported = await plan_loop.export_plan(self.service, plan)
        use = [p for p in exported["places"] if p["name"].endswith("use")]
        self.assertEqual(use[0]["auto"], "suggested", use)
        self.assertEqual(use[0]["verdict"], "change", use)
        self.assertEqual(use[0]["tier"], "exact", use)
        self.assertFalse(use[0]["decided"])
        answer = plan_loop.final_answer(exported)
        self.assertIn("`use`", answer.split("## Reached")[0], answer)
        self.assertIn("must change with", answer)
        check = await plan_loop.check_plan(self.service, plan)
        self.assertIn("suggested edit(s)", check["summary"], check)
        self.assertNotIn("app.py:4", json.dumps(check.get("open") or ""))
        # Words on a proven break are recorded beside it; the break stays a
        # fact of the plan: a compatible header or a narrower step takes it
        # out.
        said = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=[use[0]["place"]],
            reason="the new parameter has a default",
        )
        self.assertNotIn("not_decided", said, said)
        exported = await plan_loop.export_plan(self.service, plan)
        answer = plan_loop.final_answer(exported)
        self.assertIn("`use`", answer, answer)

    async def test_generated_code_is_regenerated_not_a_suggested_edit(self):
        # Code a generator writes changes when it is regenerated from its
        # source: a caller there is reached, but not suggested for editing,
        # and the answer leaves it out as it leaves out tests.
        repo, snapshot, names = await self.write(
            {
                **test_plan_check.SOURCES,
                "gen/stubs_pb2.py": "# Generated by the protocol buffer "
                "compiler.  DO NOT EDIT!\nfrom base import helper\n\n\n"
                "def call():\n    return helper()\n",
            }
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Make helper take a flag",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": "every caller must pass the flag",
                }
            ],
        )
        exported = await plan_loop.export_plan(self.service, plan)
        by_name = {p["name"].rsplit(".", 1)[-1]: p for p in exported["places"]}
        self.assertEqual(by_name["use"]["auto"], "suggested")
        self.assertTrue(by_name["call"]["generated"], by_name["call"])
        self.assertIsNone(by_name["call"]["auto"])
        answer = plan_loop.final_answer(exported)
        self.assertIn("`use`", answer)
        self.assertNotIn("stubs_pb2", answer)

    async def test_suggested_edits_in_every_focus_language(self):
        # The same rule in Go, TypeScript, JavaScript and Python: the
        # callers an indexer resolves to a changed signature are suggested
        # edits; a caller of something else is not in the plan.
        cases = {
            "go": {
                "go.mod": "module example.com/shop\n\ngo 1.22\n",
                "store/store.go": "package store\n\n"
                "func Load(id int) int { return id }\n\n"
                "func Other() int { return 0 }\n",
                "web/web.go": "package web\n\n"
                'import "example.com/shop/store"\n\n'
                "func Show() int { return store.Load(1) }\n\n"
                "func Count() int { return store.Other() }\n",
            },
            "typescript": {
                "package.json": '{"name": "shop", "version": "1.0.0"}\n',
                "tsconfig.json": '{"compilerOptions": {"strict": true}}\n',
                "src/store.ts": "export function load(id: number): number {\n"
                "  return id;\n}\n\n"
                "export function other(): number {\n  return 0;\n}\n",
                "src/web.ts": 'import { load, other } from "./store";\n\n'
                "export function show(): number {\n  return load(1);\n}\n\n"
                "export function count(): number {\n  return other();\n}\n",
            },
            "javascript": {
                "package.json": '{"name": "shop", "version": "1.0.0", "type": "module"}\n',
                "src/store.js": "export function load(id) {\n  return id;\n}\n\n"
                "export function other() {\n  return 0;\n}\n",
                "src/web.js": 'import { load, other } from "./store.js";\n\n'
                "export function show() {\n  return load(1);\n}\n\n"
                "export function count() {\n  return other();\n}\n",
            },
            "python": {
                "pyproject.toml": '[project]\nname = "shop"\n',
                "shop/store.py": "def load(key):\n    return key\n\n\n"
                "def other():\n    return 0\n",
                "shop/web.py": "from shop.store import load, other\n\n\n"
                "def show():\n    return load(1)\n\n\n"
                "def count():\n    return other()\n",
            },
        }
        for language, files in cases.items():
            with self.subTest(language=language):
                repo, snapshot, names = await self.write(files)
                opened = await plan_loop.edit_plan(
                    self.service,
                    intent="Load takes a context",
                    repo_url=repo,
                    snapshot_id=snapshot,
                )
                plan = opened["plan"]
                self.addAsyncCleanup(
                    self.plan_nodes,
                    plan,
                    "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
                )
                store = next(f for f in files if "store" in f)
                await plan_loop.edit_plan(
                    self.service,
                    plan=plan,
                    steps=[
                        {
                            "op": "change_signature",
                            "callers": "change",
                            "reason": BREAK,
                            "target": (
                                f"{store}:1" if language != "go" else f"{store}:3"
                            ),
                        }
                    ],
                )
                exported = await plan_loop.export_plan(self.service, plan)
                by_name = {
                    p["name"].rsplit(".", 1)[-1].lower(): p for p in exported["places"]
                }
                self.assertEqual(
                    by_name["show"]["auto"], "suggested", exported["places"]
                )
                self.assertEqual(by_name["show"]["verdict"], "change")
                self.assertNotIn("count", by_name, exported["places"])

    async def test_a_changed_constructor_suggests_its_instantiations(self):
        # A constructor's new signature changes every place that builds its
        # class, whether the indexer links the instantiation to the
        # constructor or to the class.
        cases = {
            "python": (
                {
                    "pyproject.toml": '[project]\nname = "shop"\n',
                    "shop/cart.py": "class Cart:\n"
                    "    def __init__(self, owner):\n"
                    "        self.owner = owner\n",
                    "shop/web.py": "from shop.cart import Cart\n\n\n"
                    "def start():\n    return Cart('me')\n\n\n"
                    "def other():\n    return 0\n",
                },
                "shop/cart.py:2",
            ),
            "typescript": (
                {
                    "package.json": '{"name": "shop", "version": "1.0.0"}\n',
                    "tsconfig.json": '{"compilerOptions": {"strict": true}}\n',
                    "src/cart.ts": "export class Cart {\n"
                    "  owner: string;\n"
                    "  constructor(owner: string) {\n"
                    "    this.owner = owner;\n  }\n}\n",
                    "src/web.ts": 'import { Cart } from "./cart";\n\n'
                    'export function start(): Cart {\n  return new Cart("me");\n}\n\n'
                    "export function other(): number {\n  return 0;\n}\n",
                },
                "src/cart.ts:3",
            ),
        }
        for language, (files, target) in cases.items():
            with self.subTest(language=language):
                repo, snapshot, _ = await self.write(files)
                opened = await plan_loop.edit_plan(
                    self.service,
                    intent="A cart needs its currency",
                    repo_url=repo,
                    snapshot_id=snapshot,
                )
                plan = opened["plan"]
                self.addAsyncCleanup(
                    self.plan_nodes,
                    plan,
                    "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
                )
                await plan_loop.edit_plan(
                    self.service,
                    plan=plan,
                    steps=[
                        {
                            "op": "change_signature",
                            "target": target,
                            "callers": "change",
                            "reason": BREAK,
                        }
                    ],
                )
                exported = await plan_loop.export_plan(self.service, plan)
                by_name = {
                    p["name"].rsplit(".", 1)[-1].lower(): p for p in exported["places"]
                }
                self.assertEqual(
                    by_name["start"]["auto"], "suggested", exported["places"]
                )
                self.assertNotIn("other", by_name, exported["places"])

    async def test_a_member_added_to_a_record_forces_its_member_by_member_copies(
        self,
    ):
        # Code that copies a record entry by entry carries only the members
        # it names: a member added to the record must be named there too.
        cases = {
            "typescript": (
                {
                    "package.json": '{"name": "views", "version": "1.0.0"}\n',
                    "tsconfig.json": '{"compilerOptions": {"strict": true}}\n',
                    "src/filter.ts": "export interface Filter {\n"
                    "  id: string;\n  value: string;\n  operand: string;\n}\n",
                    "src/save.ts": 'import { Filter } from "./filter";\n\n'
                    "export function toInput(f: Filter) {\n"
                    "  return { id: f.id, value: f.value, operand: f.operand };\n}\n\n"
                    "export function label(f: Filter): string {\n"
                    "  return f.value;\n}\n",
                },
                "src/filter.ts:1",
            ),
            "python": (
                {
                    "views/__init__.py": "",
                    "views/filter.py": "class Filter:\n"
                    "    def __init__(self, id: str, value: str):\n"
                    "        self.id = id\n        self.value = value\n",
                    "views/save.py": "from views.filter import Filter\n\n\n"
                    "def to_input(f: Filter):\n"
                    "    return {'id': f.id, 'value': f.value}\n\n\n"
                    "def label(f: Filter) -> str:\n    return f.value\n",
                },
                "views/filter.py:1",
            ),
        }
        for language, (files, target) in cases.items():
            with self.subTest(language=language):
                repo, snapshot, _ = await self.write(files)
                opened = await plan_loop.edit_plan(
                    self.service,
                    intent="Filters remember a target field",
                    repo_url=repo,
                    snapshot_id=snapshot,
                )
                plan = opened["plan"]
                self.addAsyncCleanup(
                    self.plan_nodes,
                    plan,
                    "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
                )
                await plan_loop.edit_plan(
                    self.service,
                    plan=plan,
                    steps=[
                        {"op": "add", "name": "target", "target": target, "uses": []}
                    ],
                )
                exported = await plan_loop.export_plan(self.service, plan)
                by_name = {
                    p["name"].rsplit(".", 1)[-1].lower(): p for p in exported["places"]
                }
                copier = by_name.get("toinput") or by_name.get("to_input")
                self.assertIsNotNone(copier, exported["places"])
                self.assertEqual(copier["kind"], "forced", copier)
                self.assertNotEqual(
                    by_name.get("label", {}).get("kind"), "forced", exported
                )

    async def test_a_member_added_to_a_record_reaches_the_records_copied_from_it(
        self,
    ):
        # A copy of a record into another record carries a new member only
        # when the other record holds it too, so the code copying that one
        # member by member must change as well.
        cases = {
            "typescript": (
                {
                    "package.json": '{"name": "views", "version": "1.0.0"}\n',
                    "tsconfig.json": '{"compilerOptions": {"strict": true}}\n',
                    "src/filter.ts": "export interface Filter {\n"
                    "  id: string;\n  value: string;\n}\n\n"
                    "export interface Saved {\n  id: string;\n  value: string;\n}\n",
                    "src/save.ts": 'import { Filter, Saved } from "./filter";\n\n'
                    "export function toSaved(f: Filter): Saved {\n"
                    "  return { id: f.id, value: f.value };\n}\n\n"
                    "export function persist(s: Saved) {\n"
                    "  return { input: { id: s.id, value: s.value } };\n}\n\n"
                    "export function label(s: Saved): string {\n"
                    "  return s.value;\n}\n",
                },
                "src/filter.ts:1",
            ),
            "go": (
                {
                    "go.mod": "module example.com/views\n\ngo 1.22\n",
                    "filter/filter.go": "package filter\n\ntype Filter struct {\n"
                    "\tID    string\n\tValue string\n}\n\n"
                    "type Saved struct {\n\tID    string\n\tValue string\n}\n",
                    "save/save.go": "package save\n\n"
                    'import "example.com/views/filter"\n\n'
                    "func ToSaved(f filter.Filter) filter.Saved {\n"
                    "\treturn filter.Saved{ID: f.ID, Value: f.Value}\n}\n\n"
                    "func Persist(s filter.Saved) map[string]string {\n"
                    '\treturn map[string]string{"id": s.ID, "value": s.Value}\n}\n\n'
                    "func Label(s filter.Saved) string {\n\treturn s.Value\n}\n",
                },
                "filter/filter.go:3",
            ),
        }
        for language, (files, target) in cases.items():
            with self.subTest(language=language):
                repo, snapshot, _ = await self.write(files)
                opened = await plan_loop.edit_plan(
                    self.service,
                    intent="Filters remember a target field",
                    repo_url=repo,
                    snapshot_id=snapshot,
                )
                plan = opened["plan"]
                self.addAsyncCleanup(
                    self.plan_nodes,
                    plan,
                    "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
                )
                await plan_loop.edit_plan(
                    self.service,
                    plan=plan,
                    steps=[
                        {"op": "add", "name": "target", "target": target, "uses": []}
                    ],
                )
                exported = await plan_loop.export_plan(self.service, plan)
                by_name = {
                    p["name"].rsplit(".", 1)[-1].lower(): p for p in exported["places"]
                }
                for name in ("tosaved", "persist"):
                    self.assertEqual(
                        by_name.get(name, {}).get("kind"), "forced", exported["places"]
                    )
                self.assertNotEqual(
                    by_name.get("label", {}).get("kind"), "forced", exported
                )

    async def test_the_final_answer_is_given_whole_once_then_only_what_is_new(self):
        # The plan's answer is handed in from the plan: the agent reads it to
        # check it, so a later report gives only its new lines.
        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": BREAK,
                }
            ],
        )
        first = await plan_loop.check_plan(
            self.service, plan=plan, report=True, parts=["final_answer"]
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["top"]}],
        )
        again = await plan_loop.check_plan(
            self.service, plan=plan, report=True, parts=["final_answer"]
        )
        self.assertIn("Since this part was last given", again["final_answer"], again)
        self.assertLess(len(again["final_answer"]), len(first["final_answer"]) + 200)

    async def test_clients_of_a_handler_a_step_forces_to_change_are_retested(self):
        # A helper's signature changes, so the route handler calling it must
        # change; the client of that route, in another service, observes the
        # handler's change and is re-tested.
        files = {
            "orders/limits.py": "def page(size):\n    return size\n",
            "orders/main.py": "from fastapi import FastAPI\n"
            "from limits import page\n\n"
            "app = FastAPI()\n\n"
            '@app.get("/api/items")\n'
            "def items():\n"
            "    return page(10)\n",
            "web/clients.py": "import requests\n\n"
            "def fetch():\n"
            '    return requests.get("http://orders/api/items")\n',
        }
        repo, snapshot, _ = await self.write(files, contracts=True)
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Pages take a default size",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": "orders/limits.py:1",
                    "signature": "def page(size, default)",
                    "callers": "change",
                    "uses": [],
                }
            ],
        )
        exported = await plan_loop.export_plan(self.service, plan)
        by_name = {p["name"].rsplit(".", 1)[-1]: p for p in exported["places"]}
        self.assertEqual(by_name.get("items", {}).get("kind"), "forced", exported)
        self.assertIn("fetch", by_name, exported["places"])
        self.assertNotEqual(by_name["fetch"].get("kind"), "forced", by_name["fetch"])

    async def test_a_type_header_listing_a_new_member_adds_it(self):
        # A step on a type that gives its header with a member the type does
        # not hold adds that member, whatever the step calls itself: the code
        # copying the type member by member must change with it.
        cases = {
            "typescript alias": (
                {
                    "package.json": '{"name": "views", "version": "1.0.0"}\n',
                    "tsconfig.json": '{"compilerOptions": {"strict": true}}\n',
                    "src/filter.ts": "export type Filter = {\n"
                    "  id: string;\n  value: string;\n  operand: string;\n};\n",
                    "src/save.ts": 'import { Filter } from "./filter";\n\n'
                    "export function toInput(f: Filter) {\n"
                    "  return { id: f.id, value: f.value, operand: f.operand };\n}\n\n"
                    "export function label(f: Filter): string {\n"
                    "  return f.value;\n}\n",
                },
                "src/filter.ts:1",
                "export type Filter = { id: string; value: string; "
                "operand: string; target?: string };",
            ),
            "go struct": (
                {
                    "go.mod": "module example.com/views\n\ngo 1.22\n",
                    "filter/filter.go": "package filter\n\ntype Filter struct {\n"
                    "\tID    string\n\tValue string\n}\n",
                    "save/save.go": "package save\n\n"
                    'import "example.com/views/filter"\n\n'
                    "func ToInput(f filter.Filter) filter.Filter {\n"
                    "\treturn filter.Filter{ID: f.ID, Value: f.Value}\n}\n\n"
                    "func Label(f filter.Filter) string {\n\treturn f.Value\n}\n",
                },
                "filter/filter.go:3",
                "type Filter struct {\n\tID string\n\tValue string\n\tTarget string\n}",
            ),
            "python dataclass": (
                {
                    "views/__init__.py": "",
                    "views/filter.py": "from dataclasses import dataclass\n\n\n"
                    "@dataclass\nclass Filter:\n    id: str\n    value: str\n",
                    "views/save.py": "from views.filter import Filter\n\n\n"
                    "def toinput(f: Filter):\n"
                    "    return {'id': f.id, 'value': f.value}\n\n\n"
                    "def label(f: Filter) -> str:\n    return f.value\n",
                },
                "views/filter.py:5",
                "class Filter:\n    id: str\n    value: str\n    target: str = ''",
            ),
        }
        for language, (files, target, header) in cases.items():
            with self.subTest(language=language):
                repo, snapshot, _ = await self.write(files)
                opened = await plan_loop.edit_plan(
                    self.service,
                    intent="Filters remember a target field",
                    repo_url=repo,
                    snapshot_id=snapshot,
                )
                plan = opened["plan"]
                self.addAsyncCleanup(
                    self.plan_nodes,
                    plan,
                    "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
                )
                answer = await plan_loop.edit_plan(
                    self.service,
                    plan=plan,
                    steps=[
                        {
                            "op": "change_behaviour",
                            "target": target,
                            "signature": header,
                            "uses": [],
                            "note": "carry the target field",
                        }
                    ],
                )
                self.assertIn(
                    "added as new members", " ".join(answer.get("shape", [])), answer
                )
                exported = await plan_loop.export_plan(self.service, plan)
                by_name = {
                    p["name"].rsplit(".", 1)[-1].lower(): p for p in exported["places"]
                }
                copier = by_name.get("toinput")
                self.assertIsNotNone(copier, exported["places"])
                self.assertEqual(copier["kind"], "forced", copier)
                self.assertNotEqual(
                    by_name.get("label", {}).get("kind"), "forced", exported
                )

    async def test_a_file_step_splits_into_its_reshaped_parts_and_the_rest(self):
        # A step on a file's parts gives each part's header: the parts whose
        # header changes become a signature step, the rest stay behaviour.
        files = {
            "package.json": '{"name": "shop", "version": "1.0.0"}\n',
            "tsconfig.json": '{"compilerOptions": {"strict": true}}\n',
            "src/store.ts": "export function load(id: number): number {\n  return id;\n}\n\n"
            "export function other(): number {\n  return 0;\n}\n",
            "src/web.ts": 'import { load, other } from "./store";\n\n'
            "export function show(): number {\n  return load(1);\n}\n\n"
            "export function count(): number {\n  return other();\n}\n",
        }
        repo, snapshot, _ = await self.write(files)
        plan = (
            await plan_loop.edit_plan(
                self.service,
                intent="Load takes a context",
                repo_url=repo,
                snapshot_id=snapshot,
            )
        )["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": "src/store.ts",
                    "parts": ["load", "other"],
                    "signatures": {
                        "load": "export function load(ctx: string, id: number): number",
                        "other": "export function other(): number",
                    },
                    "uses": [],
                    "callers": "change",
                }
            ],
        )
        self.assertNotIn("not_added", answer, answer)
        exported = await plan_loop.export_plan(self.service, plan)
        kinds = sorted(
            (st.get("aspect"), tuple(st.get("parts") or ())) for st in exported["steps"]
        )
        self.assertEqual(
            kinds,
            [("behaviour", ("other",)), ("signature", ("load",))],
            exported["steps"],
        )
        by_name = {p["name"].lower(): p for p in exported["places"]}
        self.assertEqual(by_name["show"]["auto"], "suggested", exported["places"])
        self.assertNotEqual(by_name.get("count", {}).get("auto"), "suggested")

    async def test_a_part_named_by_its_owner_asks_only_for_that_header(self):
        # A part named with its owner (Impl.Load) is that declaration only:
        # an interface method of the same name in the file is not asked for.
        files = {
            "go.mod": "module example.com/shop\n\ngo 1.22\n",
            "store/store.go": "package store\n\n"
            "type Loader interface {\n\tLoad(id int) int\n}\n\n"
            "type Impl struct{}\n\n"
            "func (s Impl) Load(id int) int { return id }\n",
            "web/web.go": 'package web\n\nimport "example.com/shop/store"\n\n'
            "func Show(l store.Loader) int { return l.Load(1) }\n\n"
            "func Direct() int { return store.Impl{}.Load(2) }\n",
        }
        repo, snapshot, _ = await self.write(files)
        plan = (
            await plan_loop.edit_plan(
                self.service, intent="Load logs", repo_url=repo, snapshot_id=snapshot
            )
        )["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": "store/store.go",
                    "parts": ["Impl.Load"],
                    "signatures": {"Impl.Load": "func (s Impl) Load(id int) int"},
                    "uses": [],
                }
            ],
        )
        self.assertNotIn("not_added", answer, answer)
        self.assertTrue(any("shape stays" in line for line in answer["shape"]), answer)

    async def test_a_same_header_on_code_reached_only_through_an_interface_stays(
        self,
    ):
        # Nobody calls the method directly; the interface call reaches it.
        # A signature step giving the header it already has (here with the
        # result named) changes nothing for that call: no follow-on edit.
        files = {
            "go.mod": "module example.com/shop\n\ngo 1.22\n",
            "store/store.go": "package store\n\n"
            "type Loader interface {\n\tLoad(id int) (int, error)\n}\n\n"
            "type Impl struct{}\n\n"
            "func (s Impl) Load(id int) (int, error) { return id, nil }\n",
            "web/web.go": 'package web\n\nimport "example.com/shop/store"\n\n'
            "func Show(l store.Loader) int { n, _ := l.Load(1); return n }\n",
        }
        repo, snapshot, _ = await self.write(files)
        plan = (
            await plan_loop.edit_plan(
                self.service, intent="Load logs", repo_url=repo, snapshot_id=snapshot
            )
        )["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": "store/store.go",
                    "parts": ["Impl.Load"],
                    "signatures": {
                        "Impl.Load": "func (s Impl) Load(id int) (n int, err error)"
                    },
                    "callers": "change",
                    "uses": [],
                }
            ],
        )
        self.assertNotIn("not_added", answer, answer)
        self.assertNotIn("added", answer, answer)
        self.assertTrue(any("shape stays" in line for line in answer["shape"]), answer)

    async def test_a_javascript_value_passed_on_is_not_a_follow_on_edit(self):
        # A JavaScript function value has no signature: the export line
        # keeps its text when the header changes; the caller breaks.
        files = {
            "package.json": '{"name": "shop", "version": "1.0.0"}\n',
            "src/token.js": "const make = (id, ttl) => `${id}:${ttl}`;\n\n"
            "module.exports = { make };\n",
            "src/auth.js": 'const token = require("./token");\n\n'
            "const login = (id) => token.make(id, 60);\n\n"
            "module.exports = { login };\n",
        }
        repo, snapshot, _ = await self.write(files)
        plan = (
            await plan_loop.edit_plan(
                self.service,
                intent="Tokens have a type",
                repo_url=repo,
                snapshot_id=snapshot,
            )
        )["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": "src/token.js:1",
                    "signature": "const make = (id, ttl, type) =>",
                    "callers": "change",
                    "reason": BREAK,
                    "uses": [],
                }
            ],
        )
        exported = await plan_loop.export_plan(self.service, plan)
        suggested = {
            (p["file"], p["line"])
            for p in exported["places"]
            if p.get("auto") == "suggested"
        }
        self.assertIn(("src/auth.js", 3), suggested, exported["places"])
        self.assertNotIn(("src/token.js", 3), suggested, exported["places"])

    async def test_a_python_value_passed_on_is_not_a_follow_on_edit(self):
        # A Python function value is passed on unchecked: the handler table
        # keeps its text when the header changes; the caller breaks.
        files = {
            "pyproject.toml": '[project]\nname = "shop"\n',
            "shop/__init__.py": "",
            "shop/tok.py": "def make(key, ttl):\n    return f'{key}:{ttl}'\n\n\n"
            "MAKERS = {'plain': make}\n",
            "shop/auth.py": "from shop.tok import make\n\n\n"
            "def login(key):\n    return make(key, 60)\n",
        }
        repo, snapshot, _ = await self.write(files)
        plan = (
            await plan_loop.edit_plan(
                self.service,
                intent="Tokens have a type",
                repo_url=repo,
                snapshot_id=snapshot,
            )
        )["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": "shop/tok.py:1",
                    "signature": "def make(key, ttl, kind):",
                    "callers": "change",
                    "reason": BREAK,
                    "uses": [],
                }
            ],
        )
        exported = await plan_loop.export_plan(self.service, plan)
        suggested = {
            (p["file"], p["line"])
            for p in exported["places"]
            if p.get("auto") == "suggested"
        }
        self.assertIn(("shop/auth.py", 5), suggested, exported["places"])
        self.assertFalse(
            [s for s in suggested if s[0] == "shop/tok.py"], exported["places"]
        )

    async def test_a_signature_step_on_a_whole_type_names_its_members(self):
        # A type's shape is its members: a signature step naming a type
        # whole is refused with its members listed; naming the member that
        # changes forces only that member's users.
        files = {
            "go.mod": "module example.com/shop\n\ngo 1.22\n",
            "store/store.go": "package store\n\n"
            "type Cart struct {\n\tOwner string\n\tTotal int\n}\n",
            "web/web.go": 'package web\n\nimport "example.com/shop/store"\n\n'
            "func Who(c store.Cart) string { return c.Owner }\n\n"
            "func Sum(c store.Cart) int { return c.Total }\n",
        }
        repo, snapshot, _ = await self.write(files)
        plan = (
            await plan_loop.edit_plan(
                self.service,
                intent="Totals in cents",
                repo_url=repo,
                snapshot_id=snapshot,
            )
        )["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        whole = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "callers": "change",
                    "reason": BREAK,
                    "target": "store/store.go",
                    "parts": ["Cart"],
                }
            ],
        )
        self.assertIn("not_added", whole, whole)
        self.assertIn("Total", whole["not_added"][0]["says"])
        member = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "callers": "change",
                    "reason": BREAK,
                    "target": "store/store.go:3",
                    "parts": ["Total"],
                }
            ],
        )
        self.assertNotIn("not_added", member, member)
        exported = await plan_loop.export_plan(self.service, plan)
        by_name = {p["name"].lower(): p for p in exported["places"]}
        self.assertEqual(by_name["sum"]["auto"], "suggested", exported["places"])
        self.assertNotEqual(by_name.get("who", {}).get("auto"), "suggested")
        # A part the type does not hold yet is a member the change adds:
        # it becomes an add step instead of a refusal.
        grown = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": "store/store.go:3",
                    "parts": ["Owner", "Currency?: string"],
                }
            ],
        )
        self.assertNotIn("not_added", grown, grown)
        self.assertIn("Currency added as new member", grown["says"])
        steps = (await plan_loop.export_plan(self.service, plan))["steps"]
        self.assertTrue(
            any(s["op"] == "add" and s.get("name") == "Currency" for s in steps),
            steps,
        )
        # A step naming a folder is told the files in it to name.
        folder = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": "store"}],
        )
        said = folder["not_added"][0]
        self.assertIn("store is a folder of 1 file(s)", said["says"], said)
        self.assertEqual(said["did_you_mean"], ["store/store.go"], said)

    async def test_the_engine_decides_a_steps_shape_from_its_header(self):
        # A behaviour step on code used through its signature gives the
        # header it ends with; the engine compares it with the graph's and
        # decides: a changed header makes the users suggested edits, an
        # unchanged or compatible one keeps them re-tests. The same in
        # every focus language.
        cases = {
            "go": (
                {
                    "go.mod": "module example.com/shop\n\ngo 1.22\n",
                    "store/store.go": "package store\n\nfunc Load(id int) int { return id }\n",
                    "web/web.go": 'package web\n\nimport "example.com/shop/store"\n\n'
                    "func Show() int { return store.Load(1) }\n",
                },
                "store/store.go:3",
                "func Load(id int) int",
                "func Load(ctx string, id int) int",
                "func Load(id int, opts ...string) int",
            ),
            "typescript": (
                {
                    "package.json": '{"name": "shop", "version": "1.0.0"}\n',
                    "tsconfig.json": '{"compilerOptions": {"strict": true}}\n',
                    "src/store.ts": "export function load(id: number): number {\n  return id;\n}\n",
                    "src/web.ts": 'import { load } from "./store";\n\n'
                    "export function show(): number {\n  return load(1);\n}\n",
                },
                "src/store.ts:1",
                "export function load(id: number): number",
                "export function load(ctx: string, id: number): number",
                "export function load(id: number, ctx?: string): number",
            ),
            "javascript": (
                {
                    "package.json": '{"name": "shop", "version": "1.0.0", "type": "module"}\n',
                    "src/store.js": "export function load(id) {\n  return id;\n}\n",
                    "src/web.js": 'import { load } from "./store.js";\n\n'
                    "export function show() {\n  return load(1);\n}\n",
                },
                "src/store.js:1",
                "export function load(id)",
                "export function load(ctx, id)",
                "export function load(id, n = 1)",
            ),
            "python": (
                {
                    "pyproject.toml": '[project]\nname = "shop"\n',
                    "shop/store.py": "def load(key):\n    return key\n",
                    "shop/web.py": "from shop.store import load\n\n\n"
                    "def show():\n    return load(1)\n",
                },
                "shop/store.py:1",
                "def load(key):",
                "def load(ctx, key):",
                "def load(key, timeout=5):",
            ),
        }
        for language, (files, target, same, changed, compatible) in cases.items():
            with self.subTest(language=language):
                repo, snapshot, _ = await self.write(files)
                plans = []
                for _ in range(6):
                    opened = await plan_loop.edit_plan(
                        self.service,
                        intent="Load takes a context",
                        repo_url=repo,
                        snapshot_id=snapshot,
                    )
                    plans.append(opened["plan"])
                    self.addAsyncCleanup(
                        self.plan_nodes,
                        opened["plan"],
                        "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
                    )
                step = {"op": "change_behaviour", "target": target}
                # No header: the declaration keeps the one it has, so the
                # step is a behaviour change and nothing is refused.
                bare = await plan_loop.edit_plan(
                    self.service, plan=plans[0], steps=[step]
                )
                self.assertNotIn("not_added", bare, bare)
                self.assertIn("kept as they are", " ".join(bare["shape"]), bare)
                # A header that breaks users without saying how to treat
                # them: refused, with the break counted and the narrower
                # ways offered.
                asked = await plan_loop.edit_plan(
                    self.service,
                    plan=plans[4],
                    steps=[{**step, "signature": changed, "uses": []}],
                )
                self.assertIn("not_added", asked, asked)
                says = asked["not_added"][0]["says"]
                self.assertIn("1 user(s) in 1 file(s)", says)
                self.assertIn("beside", says)
                # Beside: the old one stays for its users, the new header
                # is added under a new name.
                renamed = changed.replace("oad(", "oadWith(", 1)
                kept = await plan_loop.edit_plan(
                    self.service,
                    plan=plans[5],
                    steps=[
                        {
                            **step,
                            "signature": renamed,
                            "uses": [],
                            "callers": "beside",
                        }
                    ],
                )
                self.assertNotIn("not_added", kept, kept)
                exported = await plan_loop.export_plan(self.service, plans[5])
                self.assertIn(
                    ("add", renamed.split("(")[0].split()[-1]),
                    [(st["op"], st.get("name")) for st in exported["steps"]],
                    exported["steps"],
                )
                self.assertTrue(
                    all(p.get("auto") != "suggested" for p in exported["places"]),
                    exported["places"],
                )
                for plan, header, suggested in (
                    (plans[1], changed, True),
                    (plans[2], same, False),
                    (plans[3], compatible, False),
                ):
                    answer = await plan_loop.edit_plan(
                        self.service,
                        plan=plan,
                        steps=[
                            {
                                **step,
                                "signature": header,
                                "uses": [],
                                "callers": "change",
                            }
                        ],
                    )
                    self.assertNotIn("not_added", answer, answer)
                    self.assertIn("shape", answer, answer)
                    exported = await plan_loop.export_plan(self.service, plan)
                    show = [
                        p
                        for p in exported["places"]
                        if p["name"].lower().endswith("show")
                    ]
                    if suggested:
                        self.assertEqual(
                            show[0]["auto"], "suggested", exported["places"]
                        )
                    else:
                        self.assertTrue(
                            all(p.get("auto") != "suggested" for p in show),
                            exported["places"],
                        )

    async def test_a_step_needing_what_its_code_does_not_reach_is_a_shape_change(
        self,
    ):
        # A step whose shape stays but whose new behaviour uses code held by
        # a type the declaration does not reach today (not its owner, not in
        # its signature, not a field it holds, not used there yet) is a
        # likely shape change when the code holds that type on its users'
        # owners (as a service is): its owner's constructor takes it, or
        # (no constructor) its users hand it over. Code it reaches already
        # asks for nothing. The same in every typed focus language.
        cases = {
            "go": (
                {
                    "go.mod": "module example.com/shop\n\ngo 1.22\n",
                    "store/store.go": "package store\n\n"
                    "type Store struct{}\n\n"
                    "func (s *Store) Get(id int) int { return id }\n\n"
                    "type Audit struct{}\n\n"
                    "func (a *Audit) Log(x int) {}\n\n"
                    "func Total(s *Store, id int) int { return s.Get(id) }\n\n"
                    "type Billing struct{ a *Audit }\n\n"
                    "func (b *Billing) Pay() { b.a.Log(1) }\n",
                    "web/web.go": 'package web\n\nimport "example.com/shop/store"\n\n'
                    "func Show(s *store.Store) int { return store.Total(s, 1) }\n",
                },
                "store/store.go:11",
                "func Total(s *Store, id int) int",
                "Store.Get",
                "Audit.Log",
                None,
            ),
            "typescript": (
                {
                    "package.json": '{"name": "shop", "version": "1.0.0"}\n',
                    "tsconfig.json": '{"compilerOptions": {"strict": true}}\n',
                    "src/store.ts": "export class Repo {\n"
                    "  get(id: number): number {\n    return id;\n  }\n}\n\n"
                    "export class Audit {\n"
                    "  log(x: number): void {}\n}\n\n"
                    "export class Orders {\n"
                    "  constructor(private readonly repo: Repo) {}\n\n"
                    "  total(id: number): number {\n"
                    "    return this.repo.get(id);\n  }\n}\n\n"
                    "export class Billing {\n"
                    "  constructor(private readonly audit: Audit) {}\n\n"
                    "  pay(): void {\n    this.audit.log(1);\n  }\n}\n",
                    "src/web.ts": 'import { Orders } from "./store";\n\n'
                    "export function show(o: Orders): number {\n"
                    "  return o.total(1);\n}\n",
                },
                "src/store.ts:14",
                "total(id: number): number",
                "Repo.get",
                "Audit.log",
                "constructor",
            ),
            "javascript": (
                {
                    "package.json": '{"name": "shop", "version": "1.0.0", "type": "module"}\n',
                    "src/store.js": "export class Repo {\n"
                    "  get(id) {\n    return id;\n  }\n}\n\n"
                    "export class Audit {\n"
                    "  log(x) {}\n}\n\n"
                    "export class Billing {\n"
                    "  /** @param {Audit} audit */\n"
                    "  constructor(audit) {\n    /** @type {Audit} */\n"
                    "    this.audit = audit;\n  }\n\n"
                    "  pay() {\n    this.audit.log(1);\n  }\n}\n\n"
                    "export class Orders {\n"
                    "  constructor() {}\n\n"
                    "  total(id) {\n"
                    "    return new Repo().get(id);\n  }\n}\n",
                    "src/web.js": 'import { Orders } from "./store.js";\n\n'
                    "export function show() {\n"
                    "  return new Orders().total(1);\n}\n",
                },
                "src/store.js:26",
                "total(id)",
                "Repo.get",
                "Audit.log",
                "constructor",
            ),
            "python": (
                {
                    "pyproject.toml": '[project]\nname = "shop"\n',
                    "shop/store.py": "class Repo:\n"
                    "    def get(self, key):\n        return key\n\n\n"
                    "class Audit:\n"
                    "    def log(self, x):\n        return None\n\n\n"
                    "class Orders:\n"
                    "    def __init__(self, repo: Repo):\n        self.repo = repo\n\n"
                    "    def total(self, key):\n"
                    "        return self.repo.get(key)\n\n\n"
                    "class Billing:\n"
                    "    def __init__(self, audit: Audit):\n        self.audit = audit\n\n"
                    "    def pay(self):\n        return self.audit.log(1)\n",
                    "shop/web.py": "from shop.store import Orders, Repo\n\n\n"
                    "def show():\n    return Orders(Repo()).total(1)\n",
                },
                "shop/store.py:15",
                "def total(self, key):",
                "Repo.get",
                "Audit.log",
                "__init__",
            ),
        }
        for language, (files, target, header, reached, missing, ctor) in cases.items():
            with self.subTest(language=language):
                repo, snapshot, _ = await self.write(files)
                plans = []
                for _ in range(2):
                    opened = await plan_loop.edit_plan(
                        self.service,
                        intent="Audit totals",
                        repo_url=repo,
                        snapshot_id=snapshot,
                    )
                    plans.append(opened["plan"])
                    self.addAsyncCleanup(
                        self.plan_nodes,
                        opened["plan"],
                        "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
                    )
                step = {"op": "change_behaviour", "target": target, "signature": header}
                fine = await plan_loop.edit_plan(
                    self.service, plan=plans[0], steps=[{**step, "uses": [reached]}]
                )
                self.assertNotIn("not_added", fine, fine)
                self.assertFalse(
                    any("needs" in line for line in fine.get("shape", [])), fine
                )
                needs = await plan_loop.edit_plan(
                    self.service, plan=plans[1], steps=[{**step, "uses": [missing]}]
                )
                self.assertNotIn("not_added", needs, needs)
                if language == "javascript":
                    # Untyped fields: the graph cannot tell how the code
                    # holds a type, so the step is never flagged.
                    self.assertFalse(
                        any("needs" in line for line in needs.get("shape", [])),
                        needs,
                    )
                    continue
                self.assertTrue(
                    any("needs" in line for line in needs.get("shape", [])), needs
                )
                exported = await plan_loop.export_plan(self.service, plans[1])
                sig = [
                    st for st in exported["steps"] if st.get("aspect") == "signature"
                ]
                self.assertTrue(sig, exported["steps"])
                if ctor:
                    self.assertEqual(sig[0].get("parts"), [ctor], exported["steps"])
                else:
                    show = [
                        p
                        for p in exported["places"]
                        if p["name"].lower().endswith("show")
                    ]
                    self.assertEqual(show[0]["auto"], "suggested", exported["places"])

    async def test_a_contract_changed_with_its_other_side_left_alone(self):
        repo, snapshot, names = await self.write(
            test_plan_check.SERVICES, contracts=True
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Retire the item endpoint",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service, plan=plan, steps=[{"op": "remove", "target": names["item"]}]
        )
        report = await plan_loop.check_plan(self.service, plan, report=True, full=True)
        lines = report.get("contracts_changed") or []
        self.assertTrue(
            any("not in the plan" in c and "fetch" in c for c in lines), report
        )

    async def test_a_reloaded_plan_reads_its_intent_again(self):
        plan, names = await self.open()
        plan_loop._plans(self.service).clear()
        record = await plan_loop._load(self.service, plan)
        session = plan_session._sessions(self.service)[record["session_id"]]
        # The replayed session keeps the intent, so what the intent names
        # (start items, libraries no step covers) survives a reload.
        self.assertEqual(session["title"], "Make helper take a flag")

    async def test_the_plan_reads_as_its_answer(self):
        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": BREAK,
                }
            ],
        )
        text = plan_loop.places_text(await plan_loop.export_plan(self.service, plan))
        changes, _, still_open = text.partition("## Places still open")
        self.assertIn("## Places the plan changes", changes, text)
        self.assertIn("helper", changes, text)
        self.assertIn("app.py", text, text)

    async def test_a_person_merges_a_plan_from_the_viewer(self):
        from deepthought.apps.viewer.maps.system import SystemViews

        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": BREAK,
                }
            ],
        )
        repo = (await plan_loop.export_plan(self.service, plan))["repo"]
        name = f"graph:{plan}"
        reader = SystemViews(self.manager.driver, database=self.manager.database)
        history = await reader.plan_history(repo, name)
        self.assertEqual(len(history["unmerged"]["steps_added"]), 1, history)
        self.assertFalse(history["can_merge"])
        with self.assertRaises(PermissionError):
            await reader.merge_plan(repo, name, "Ana")

        views = SystemViews(
            self.manager.driver, database=self.manager.database, merging=True
        )
        with self.assertRaises(ValueError):
            await views.merge_plan(repo, "graph:plan-none", "Ana")
        merged = await views.merge_plan(repo, name, "Ana")
        self.assertEqual(merged["merged_by"], "Ana")
        history = await views.plan_history(repo, name)
        self.assertEqual(history["unmerged"]["steps_added"], [])
        listed = await views.graph_plans(repo)
        self.assertEqual(listed[0]["branch"], "main")

    async def test_what_a_class_holds_changes_with_the_proposed_code(self):
        repo, snapshot, names = await self.write(
            {
                "store.py": "class Store:\n    def get(self, key):\n        return key\n",
                "clock.py": "class Clock:\n    def now(self):\n        return 1\n",
                "service.py": "from store import Store\n\nclass Service:\n"
                "    def __init__(self, store: Store):\n        self.store = store\n\n"
                "    def read(self, key):\n        return self.store.get(key)\n",
            }
        )
        opened = await plan_loop.edit_plan(
            self.service, intent="Stamp reads", repo_url=repo, snapshot_id=snapshot
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        # Calling into a type the class already takes changes nothing it holds.
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "link",
                    "target": names["Service.read"],
                    "to": names["Store.get"],
                    "kind": "calls",
                }
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True, full=True)
        self.assertNotIn("holds no", json.dumps(report))
        # A type it holds no way to reach: the class must take one.
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "link",
                    "target": names["Service.read"],
                    "to": names["Clock.now"],
                    "kind": "calls",
                }
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True, full=True)
        self.assertIn("Service holds no Clock", json.dumps(report), report)
        # Removing a field's only reader leaves it read by nothing.
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "remove", "target": names["Service.read"]}],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True, full=True)
        # A later report gives the lines added since the last one.
        self.assertIn(
            "Service.store [must change: Service.store is read by nothing",
            json.dumps(report["open"]),
            report,
        )
        self.assertTrue(answer)

    async def test_changing_a_check_lists_where_its_data_leaves_without_it(self):
        repo, snapshot, names = await self.write(
            SHOP,
            contracts=True,
            data=True,
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Tighten who may view an account",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["can_view"]}],
        )
        # The digest job mails the account without the check: changing who
        # may view an account leaves that way out uncovered. Share mails it
        # after the check, so it is not one of them.
        reached = asked(answer)
        self.assertIn(
            "app/api.py:34 digest [skips the changed check]: reads accounts "
            "without can_view and sends it in a request to POST /mail",
            reached,
        )
        self.assertNotIn("share [skips", reached)
        # What keeps the plan from green comes first: the routes handing
        # outside input to the changed check (unchecked_inputs). Ways out
        # of the data are asked to judge after them.
        self.assertIn("unchecked_inputs", answer["next"])
        self.assertIn("unchecked_inputs", answer["green"])
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=["app/api.py:34"],
        )
        self.assertNotIn("skips the changed check", answer.get("next", ""))

    async def test_code_passing_on_a_checks_denial_is_a_check_too(self):
        repo, snapshot, names = await self.write(PASSED_ON, contracts=True, data=True)
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Tighten who may load an account",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["load_if_allowed"]}],
        )
        reached = asked(answer)
        self.assertIn("digest [skips the changed check]", reached)

    async def test_data_too_slow_to_follow_is_said_on_the_step_not_failed(self):
        repo, snapshot, names = await self.write(SHOP, contracts=True, data=True)
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Tighten who may view an account",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )

        class TimedOut(Exception):
            code = "Neo.ClientError.Transaction.TransactionTimedOutClientConfiguration"

        async def slow(*args, **kwargs):
            raise TimedOut()

        with mock.patch.object(blast_radius, "_goes_out", slow):
            answer = await plan_loop.edit_plan(
                self.service,
                plan=plan,
                steps=[{"op": "change_behaviour", "target": names["can_view"]}],
            )
        self.assertNotIn("not_added", answer)
        self.assertIn("accounts goes could not be read in time", answer["says"])
        exported = await plan_loop.export_plan(self.service, plan)
        self.assertEqual(len(exported["steps"]), 1, exported["steps"])

    async def test_a_walk_timed_out_is_read_again_under_the_longer_limit(self):
        tries = []

        class TimedOut(Exception):
            code = "Neo.ClientError.Transaction.TransactionTimedOutClientConfiguration"

        async def walk(service, subject, repo_url, *, snapshot_id, timeout, **options):
            tries.append(timeout)
            if timeout < 100:
                raise TimedOut()
            return {"says": "read"}

        with mock.patch.object(blast_radius, "_blast_radius", walk):
            answer = await blast_radius.blast_radius(
                None, "x", "repo", snapshot_id="s", timeout=30
            )
        self.assertEqual(answer, {"says": "read"})
        # The second try has what is left of the call's time.
        self.assertEqual(tries[0], 30)
        self.assertTrue(200 < tries[1] <= call_budget.BUDGET, tries)

    async def test_a_calls_reads_share_one_deadline(self):
        # Reads after the call's time ran out are not started: they end as
        # a timeout the call answers around, before a client drops it.
        with call_budget.started(budget=60):
            self.assertLessEqual(call_budget.limit(300), 60)
            self.assertEqual(call_budget.limit(30), 30)
            with call_budget.started():  # an inner call keeps the outer deadline
                self.assertLessEqual(call_budget.limit(300), 60)
        self.assertEqual(call_budget.limit(300), 300)
        with call_budget.started(budget=1):
            with self.assertRaises(call_budget.OutOfTime) as raised:
                call_budget.limit(30)
            self.assertTrue(plan_session._timed_out(raised.exception))

    async def test_a_step_naming_a_check_among_a_files_parts_opens_its_exits(self):
        repo, snapshot, names = await self.write(SHOP, contracts=True, data=True)
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Tighten who may view an account",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": "app/api.py",
                    "parts": ["can_view", "load"],
                }
            ],
        )
        reached = asked(answer)
        self.assertIn("app/api.py:34 digest [skips the changed check]", reached)
        self.assertIn("places read the data it checks without it", answer["says"])

    async def test_a_new_behaviour_asks_other_callers_of_its_few_callees(self):
        # A route that ends a session starts recording an event. Two other
        # places end sessions too (a worker, a cleanup); one already records
        # it. Those ending sessions without recording are asked whether
        # the same change belongs there; a helper everyone calls is no job.
        # The route may end the session through a helper of its own.
        helpers = "".join(f"def use_{i}():\n    log()\n\n" for i in range(6))
        direct = (
            "from app.sessions import end_session, log\n"
            "\n"
            "def close(key):\n"
            "    log()\n"
            "    return end_session(key)\n"
        )
        through = (
            "from app.gateway import finish\n"
            "from app.sessions import log\n"
            "\n"
            "def close(key):\n"
            "    log()\n"
            "    return finish(key)\n"
        )
        for routes in (direct, through):
            repo, snapshot, names = await self.write(
                {
                    "pyproject.toml": '[project]\nname = "shop"\n',
                    "app/sessions.py": "def end_session(key):\n"
                    "    return key\n"
                    "\n"
                    "def track(event):\n"
                    "    return event\n"
                    "\n"
                    "def log():\n"
                    "    return 1\n",
                    "app/gateway.py": "from app.sessions import end_session\n"
                    "\n"
                    "def finish(key):\n"
                    "    return end_session(key)\n",
                    "app/routes.py": routes,
                    "app/worker.py": "from app.sessions import end_session\n"
                    "\n"
                    "def expire(key):\n"
                    "    return end_session(key)\n",
                    "app/cleanup.py": "from app.sessions import end_session, track\n"
                    "\n"
                    "def sweep(key):\n"
                    "    track('ended')\n"
                    "    return end_session(key)\n",
                    "app/other.py": "from app.sessions import log\n\n" + helpers,
                }
            )
            opened = await plan_loop.edit_plan(
                self.service,
                intent="Record an event when a session ends",
                repo_url=repo,
                snapshot_id=snapshot,
            )
            plan = opened["plan"]
            self.addAsyncCleanup(
                self.plan_nodes,
                plan,
                "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
            )
            await plan_loop.edit_plan(
                self.service,
                plan=plan,
                steps=[
                    {
                        "op": "change_behaviour",
                        "target": names["close"],
                        "uses": ["track"],
                    }
                ],
            )
            report = await plan_loop.check_plan(self.service, plan, report=True)
            same = "\n".join(report.get("same_work") or ())
            self.assertIn("expire [same change here?]", same)
            self.assertNotIn("sweep", same)
            self.assertNotIn("use_1", same)

    async def test_the_opening_names_entry_points_reading_child_rows_alone(self):
        # Notes point at an account by a foreign key. One route reads notes
        # by the key alone; another loads the account first. The opening on
        # accounts names only the first: a rule on an account never runs
        # there unless something carries it.
        repo, snapshot, _ = await self.write(
            {
                "pyproject.toml": '[project]\nname = "shop"\n',
                "db/schema.sql": "CREATE TABLE accounts (id int PRIMARY KEY, "
                "name text);\n"
                "CREATE TABLE notes (id int PRIMARY KEY, body text, "
                "account_id int REFERENCES accounts(id));\n",
                "app/api.py": "import sqlite3\n"
                "from fastapi import FastAPI\n"
                "\n"
                "app = FastAPI()\n"
                "\n"
                "def load(conn, key):\n"
                "    return conn.execute(\n"
                '        "SELECT id, name FROM accounts WHERE id = ?", (key,)\n'
                "    ).fetchone()\n"
                "\n"
                '@app.get("/notes")\n'
                "def notes(key: int):\n"
                '    conn = sqlite3.connect("shop.db")\n'
                "    return conn.execute(\n"
                '        "SELECT body FROM notes WHERE account_id = ?", (key,)\n'
                "    ).fetchall()\n"
                "\n"
                '@app.get("/page")\n'
                "def page(key: int):\n"
                '    conn = sqlite3.connect("shop.db")\n'
                "    account = load(conn, key)\n"
                "    rows = conn.execute(\n"
                '        "SELECT body FROM notes WHERE account_id = ?", (key,)\n'
                "    ).fetchall()\n"
                "    return {'account': account, 'notes': rows}\n",
            },
            contracts=True,
            data=True,
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Accounts can be closed; nobody may see a closed account",
            repo_url=repo,
            snapshot_id=snapshot,
            about=["accounts"],
        )
        self.addAsyncCleanup(
            self.plan_nodes,
            opened["plan"],
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        picture = "\n".join(opened["picture"])
        self.assertIn("child rows read without accounts", picture, picture)
        line = picture.split("child rows read without accounts")[1]
        self.assertIn("notes by account_id: 1  GET /notes", line, picture)
        self.assertNotIn("/page", line, picture)

    async def test_a_check_added_on_rows_asks_about_reads_of_rows_pointing_at_them(
        self,
    ):
        # Notes point at an account by a foreign key. A step adds a check to
        # loading an account; the handler that lists an account's notes by
        # the key never loads the account, so the check never runs there.
        repo, snapshot, names = await self.write(
            {
                "pyproject.toml": '[project]\nname = "shop"\n',
                "db/schema.sql": "CREATE TABLE accounts (id int PRIMARY KEY, "
                "email text, name text);\n"
                "CREATE TABLE notes (id int PRIMARY KEY, body text, "
                "account_id int REFERENCES accounts(id));\n",
                "app/api.py": "import sqlite3\n"
                "from fastapi import FastAPI\n"
                "\n"
                "app = FastAPI()\n"
                "\n"
                "def load(conn, key):\n"
                "    return conn.execute(\n"
                '        "SELECT id, email, name FROM accounts WHERE id = ?", (key,)\n'
                "    ).fetchone()\n"
                "\n"
                '@app.get("/account")\n'
                "def show(key: int):\n"
                '    conn = sqlite3.connect("shop.db")\n'
                "    return {'account': load(conn, key)}\n"
                "\n"
                '@app.get("/notes")\n'
                "def notes(key: int):\n"
                '    conn = sqlite3.connect("shop.db")\n'
                "    rows = conn.execute(\n"
                '        "SELECT body FROM notes WHERE account_id = ?", (key,)\n'
                "    ).fetchall()\n"
                "    return {'notes': rows}\n"
                "\n"
                "def notes_of(conn, owner):\n"
                "    return conn.execute(\n"
                '        "SELECT body FROM notes WHERE account_id = ?", (owner,)\n'
                "    ).fetchall()\n"
                "\n"
                '@app.get("/feed")\n'
                "def feed(key: int):\n"
                '    conn = sqlite3.connect("shop.db")\n'
                "    return {'feed': notes_of(conn, key)}\n"
                "\n"
                "def every_note():\n"
                '    conn = sqlite3.connect("shop.db")\n'
                '    return conn.execute("SELECT body, account_id FROM notes").fetchall()\n'
                "\n"
                '@app.get("/all")\n'
                "def all_notes():\n"
                "    return {'notes': every_note()}\n"
                "\n"
                "def recent_notes(conn, limit):\n"
                "    return conn.execute(\n"
                '        "SELECT body, account_id FROM notes ORDER BY id DESC"\n'
                "    ).fetchmany(10)\n"
                "\n"
                '@app.get("/recent")\n'
                "def recent(key: int):\n"
                '    conn = sqlite3.connect("shop.db")\n'
                "    return {'notes': recent_notes(conn, key)}\n",
            },
            contracts=True,
            data=True,
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Check view access before loading an account",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        # Without a statement the loader is no check: nothing is asked.
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["load"]}],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertNotIn("skips_check", report)
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Check view access before loading an account",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        stepped = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": names["load"],
                    "exactly": [{"kind": "failure", "why": "refuses other users"}],
                }
            ],
        )
        # Every answer opens with whether the plan is green and the open
        # questions to answer next.
        self.assertEqual(list(stepped)[:3], ["plan", "green", "answer_now"])
        # Both routes give the key to code reading the same rows: one
        # question.
        self.assertEqual(stepped["answer_now"]["open"], 1)
        plain = await plan_loop.check_plan(self.service, plan)
        self.assertEqual(plain["answer_now"]["open"], 1)
        self.assertIn("skips_check", plain["next"])
        report = await plan_loop.check_plan(self.service, plan, report=True)
        # A report lists the questions whole in their own part; the
        # questions to answer now name each by its id and places.
        self.assertEqual(
            [line.split(":")[0] for line in report["answer_now"]["first"]],
            [line.split(":")[0] for line in report["skips_check"]],
        )
        self.assertTrue(
            all(" api.py:" in line for line in report["answer_now"]["first"])
        )
        asked = "\n".join(report.get("skips_check") or ())
        self.assertIn("input from GET /notes, GET /feed reaches", asked)
        self.assertIn("reading rows by notes.account_id", asked)
        self.assertIn("without load", asked)
        # A key handed on to code reading by it is asked where it comes in.
        self.assertIn("notes_of", asked)
        # Reading every row, by no key anyone gives, is not.
        self.assertNotIn("/all", asked)
        # Given a parameter, but its read takes none: all rows, not rows by
        # a key from outside.
        self.assertNotIn("/recent", asked)
        self.assertNotIn(" show", asked)
        self.assertIn("skips_check", report["green"])
        # Asked again in the next report, until answered.
        again = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertTrue(again.get("skips_check"), again)
        # Each reader is traced once: the plan read again for a later step
        # or a decision takes the traces it made.
        traces = mock.AsyncMock(wraps=plan_loop.st.origins)
        with mock.patch.object(plan_loop.st, "origins", traces):
            await plan_loop.edit_plan(
                self.service,
                plan=plan,
                steps=[{"op": "change_behaviour", "target": names["every_note"]}],
            )
            for line in report["skips_check"]:
                await plan_loop.edit_plan(
                    self.service,
                    plan=plan,
                    decide=[line.split(":")[0]],
                    reason=f"the route checks the account first ({line.split(':')[0]})",
                )
        self.assertEqual(traces.await_count, 0)
        report = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertNotIn("skips_check", report)
        self.assertNotIn("skips_check", report["green"])
        # Nothing keeps the plan from green; questions that do not may
        # still be asked.
        self.assertFalse(report.get("answer_now", {}).get("first"), report)
        # However many places there are, the places reaching the same rows
        # stay one question, never none.
        with mock.patch.object(plan_loop, "PEERS_ASKED", 1):
            opened = await plan_loop.edit_plan(
                self.service,
                intent="Check view access before loading an account",
                repo_url=repo,
                snapshot_id=snapshot,
            )
            plan = opened["plan"]
            self.addAsyncCleanup(
                self.plan_nodes,
                plan,
                "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
            )
            await plan_loop.edit_plan(
                self.service,
                plan=plan,
                steps=[
                    {
                        "op": "change_behaviour",
                        "target": names["load"],
                        "exactly": [{"kind": "failure", "why": "refuses other users"}],
                    }
                ],
            )
            report = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertEqual(len(report.get("skips_check") or ()), 1, report)
        self.assertIn("2 place(s) to decide", report["skips_check"][0])
        # Named by the rows read, not by where one of the readers sits.
        self.assertIn("reading rows by notes.account_id", report["skips_check"][0])
        self.assertIn("skips_check", report["green"])

    async def test_steps_guarding_the_same_rows_ask_about_their_children_once(
        self,
    ):
        # Two loaders of an account each get a check. Notes point at
        # accounts: the notes read past both are one question, not one a
        # step.
        repo, snapshot, names = await self.write(
            {
                "pyproject.toml": '[project]\nname = "shop"\n',
                "db/schema.sql": "CREATE TABLE accounts (id int PRIMARY KEY, "
                "email text);\n"
                "CREATE TABLE notes (id int PRIMARY KEY, body text, "
                "account_id int REFERENCES accounts(id));\n",
                "app/api.py": "import sqlite3\n"
                "from fastapi import FastAPI\n"
                "\n"
                "app = FastAPI()\n"
                "\n"
                "def load(conn, key):\n"
                "    return conn.execute(\n"
                '        "SELECT id, email FROM accounts WHERE id = ?", (key,)\n'
                "    ).fetchone()\n"
                "\n"
                "def owner(conn, key):\n"
                "    return conn.execute(\n"
                '        "SELECT id FROM accounts WHERE id = ?", (key,)\n'
                "    ).fetchone()\n"
                "\n"
                "def notes_of(conn, account):\n"
                "    return conn.execute(\n"
                '        "SELECT body FROM notes WHERE account_id = ?", (account,)\n'
                "    ).fetchall()\n"
                "\n"
                '@app.get("/feed")\n'
                "def feed(key: int):\n"
                '    conn = sqlite3.connect("shop.db")\n'
                "    owner(conn, key)\n"
                "    return {'feed': notes_of(conn, key)}\n"
                "\n"
                '@app.get("/notes")\n'
                "def notes(key: int):\n"
                '    conn = sqlite3.connect("shop.db")\n'
                "    return {'notes': notes_of(conn, key)}\n",
            },
            contracts=True,
            data=True,
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Check view access before loading an account",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        checked = [{"kind": "failure", "why": "refuses other users"}]
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {"op": "change_behaviour", "target": names["load"], "exactly": checked}
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        asked = "\n".join(report.get("skips_check") or ())
        self.assertIn("GET /feed", asked)
        self.assertIn("GET /notes", asked)
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {"op": "change_behaviour", "target": names["owner"], "exactly": checked}
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertEqual(len(report.get("skips_check") or ()), 1, report)
        asked = report["skips_check"][0]
        # A route calling one guarding step on its way is still asked: a
        # call it makes only on some paths leaves the others unchecked.
        self.assertIn("GET /notes", asked)
        self.assertIn("GET /feed", asked)
        self.assertIn("without load or owner", asked)

    async def test_a_check_added_on_rows_asks_about_writes_of_rows_pointing_at_them(
        self,
    ):
        # A route adds a note under the account a request names, never
        # loading the account: the check a step adds there does not run.
        # A script adding notes under an account its own code picks is no
        # input from outside.
        repo, snapshot, names = await self.write(
            {
                "pyproject.toml": '[project]\nname = "shop"\n',
                "db/schema.sql": "CREATE TABLE accounts (id int PRIMARY KEY, "
                "email text);\n"
                "CREATE TABLE notes (id int PRIMARY KEY, body text, "
                "account_id int REFERENCES accounts(id));\n",
                "app/api.py": "import sqlite3\n"
                "from fastapi import FastAPI\n"
                "\n"
                "app = FastAPI()\n"
                "\n"
                "def load(conn, key):\n"
                "    return conn.execute(\n"
                '        "SELECT id, email FROM accounts WHERE id = ?", (key,)\n'
                "    ).fetchone()\n"
                "\n"
                '@app.get("/account")\n'
                "def show(key: int):\n"
                '    conn = sqlite3.connect("shop.db")\n'
                "    return {'account': load(conn, key)}\n"
                "\n"
                "def add_note(conn, owner, body):\n"
                "    conn.execute(\n"
                '        "INSERT INTO notes (body, account_id) VALUES (?, ?)", (body, owner)\n'
                "    )\n"
                "\n"
                '@app.post("/notes")\n'
                "def post_note(key: int, body: str):\n"
                '    conn = sqlite3.connect("shop.db")\n'
                "    add_note(conn, key, body)\n"
                "    return {}\n",
                "app/seed.py": "import sqlite3\n"
                "from app.api import add_note\n"
                "\n"
                "def seed():\n"
                '    add_note(sqlite3.connect("shop.db"), 1, "welcome")\n',
            },
            contracts=True,
            data=True,
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Check view access before loading an account",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": names["load"],
                    "exactly": [{"kind": "failure", "why": "refuses other users"}],
                }
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        asked = "\n".join(report.get("skips_check") or ())
        self.assertIn("input from POST /notes reaches add_note", asked)
        self.assertIn("reading or writing rows by notes.account_id", asked)
        self.assertIn("post_note", asked)
        self.assertNotIn("seed", asked)
        # The check moves into new code wrapping the loader: the notes are
        # still written without it, and the question stays open, asked of
        # the step that replaced the first.
        (first,) = plan_loop._steps(await plan_loop._load(self.service, plan))
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "add",
                    "target": "app/api.py",
                    "name": "load_checked",
                    "replaces": [first],
                    "uses": ["load"],
                    "without": "callers keep passing the same key",
                    "note": "refuse other users, then load the account",
                }
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        asked = "\n".join(report.get("skips_check") or ())
        self.assertIn("reading or writing rows by notes.account_id", asked)
        self.assertIn("without load_checked", asked)
        # A replacement building on other code leaves the question behind.
        (second,) = plan_loop._steps(await plan_loop._load(self.service, plan))
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "add",
                    "target": "app/api.py",
                    "name": "audit",
                    "replaces": [second],
                    "uses": [],
                    "note": "log each account shown",
                }
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertNotIn("skips_check", report)

    async def test_a_reply_says_what_the_call_changed_and_takes_words(self):
        # Each reply covers the call it answers: the step it made and what
        # that reaches, not the goal or the other steps again. A question
        # is answered by its name, in the agent's own words, and recorded
        # whatever they say; the report is the plan on one screen.
        repo, snapshot, names = await self.write(
            {
                "pyproject.toml": '[project]\nname = "shop"\n',
                "db/schema.sql": "CREATE TABLE notes (id int, body text);\n",
                "app/api.py": "import sqlite3\n"
                "from fastapi import FastAPI\n"
                "\n"
                "app = FastAPI()\n"
                "\n"
                "def validate(body):\n"
                "    if len(body) > 100:\n"
                "        raise ValueError(body)\n"
                "\n"
                "def save(body):\n"
                '    conn = sqlite3.connect("shop.db")\n'
                '    conn.execute("INSERT INTO notes (body) VALUES (?)", (body,))\n'
                "\n"
                '@app.post("/notes")\n'
                "def create(body: str):\n"
                "    validate(body)\n"
                "    save(body)\n"
                "\n"
                '@app.put("/notes")\n'
                "def update(body: str):\n"
                "    validate(body)\n"
                "    save(body)\n",
            },
            contracts=True,
            data=True,
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Allow longer notes",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        first = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["validate"]}],
        )
        text = await plan_loop.round_text(self.service, plan, first)
        self.assertNotIn("GOAL", text)
        self.assertIn("this call: e1", text)
        self.assertIn("QUESTIONS", text)
        self.assertIn("inputs to validate:", text)
        for form in ("verdict", "covered_by", "checked_by", "green", "by this id"):
            self.assertNotIn(form, text)
        second = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["save"]}],
        )
        text = await plan_loop.round_text(self.service, plan, second)
        self.assertIn("this call: e2", text)
        self.assertNotIn("  e1  ", text)
        # Words, no verdict: recorded, never refused, though the place
        # loses the only check on its path.
        said = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=["inputs to validate"],
            reason="longer notes are the goal; the column is text",
        )
        self.assertNotIn("not_decided", said, said)
        self.assertIn("longer notes are the goal", said["recorded"][0])
        report = await plan_loop.report_text(self.service, plan)
        self.assertIn("GOAL  Allow longer notes", report)
        self.assertIn("STEPS  2", report)
        self.assertIn("DECIDED", report)
        self.assertIn("you said (longer notes are the goal", report)
        self.assertNotIn("inputs to validate", report.split("DECIDED")[0])

    async def test_the_check_s_own_name_answers_its_question_and_others_are_notes(self):
        # A step changes a check two routes rely on. The agent answers by
        # the check's name, not the question's handle: that settles the
        # question. Words about a name the plan reaches nothing by are kept
        # as a note, not refused.
        repo, snapshot, names = await self.write(
            {
                "pyproject.toml": '[project]\nname = "shop"\n',
                "db/schema.sql": "CREATE TABLE notes (id int, body text);\n",
                "app/api.py": "import sqlite3\n"
                "from fastapi import FastAPI\n"
                "\n"
                "app = FastAPI()\n"
                "\n"
                "def validate(body):\n"
                "    if len(body) > 100:\n"
                "        raise ValueError(body)\n"
                "\n"
                "def save(body):\n"
                '    conn = sqlite3.connect("shop.db")\n'
                '    conn.execute("INSERT INTO notes (body) VALUES (?)", (body,))\n'
                "\n"
                '@app.post("/notes")\n'
                "def create(body: str):\n"
                "    validate(body)\n"
                "    save(body)\n"
                "\n"
                '@app.put("/notes")\n'
                "def update(body: str):\n"
                "    validate(body)\n"
                "    save(body)\n",
            },
            contracts=True,
            data=True,
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Allow longer notes",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        first = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["validate"]}],
        )
        self.assertIn("inputs to validate:", await plan_loop.round_text(self.service, plan, first))
        said = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=["validate"],
            reason="longer notes are the goal",
        )
        text = await plan_loop.round_text(self.service, plan, said)
        self.assertNotIn("inputs to validate:", text)
        report = await plan_loop.report_text(self.service, plan)
        self.assertNotIn("inputs to validate", report.split("DECIDED")[0])
        note = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=["export_notes"],
            reason="exports stay as they are",
        )
        self.assertNotIn("not_found", note, note)
        self.assertIn("exports stay as they are", note["recorded"][0])
        self.assertIn("reaches nothing by export_notes", note["says"])
        report = await plan_loop.report_text(self.service, plan)
        self.assertIn("export_notes", report.split("DECIDED")[1])
        bare = await plan_loop.edit_plan(self.service, plan=plan, decide=["nowhere_at_all"])
        self.assertIn("give your reason", bare["not_found"][0])

    async def test_a_check_a_step_changes_asks_where_outside_input_reaches_it(self):
        # Two routes hand what a request carries to a check, then store it;
        # a third stores without it. A step changes the check and says
        # nothing about failures: every route that relies on it is asked,
        # in one question for the step, and a step only reaching it is no
        # answer.
        repo, snapshot, names = await self.write(
            {
                "pyproject.toml": '[project]\nname = "shop"\n',
                "db/schema.sql": "CREATE TABLE notes (id int, body text);\n",
                "app/api.py": "import sqlite3\n"
                "from fastapi import FastAPI\n"
                "\n"
                "app = FastAPI()\n"
                "\n"
                "def validate(body):\n"
                "    if len(body) > 100:\n"
                "        raise ValueError(body)\n"
                "\n"
                "def require_text(body):\n"
                "    if not body.strip():\n"
                "        raise ValueError(body)\n"
                "\n"
                "def save(body):\n"
                '    conn = sqlite3.connect("shop.db")\n'
                '    conn.execute("INSERT INTO notes (body) VALUES (?)", (body,))\n'
                "\n"
                "def keep(body):\n"
                "    require_text(body)\n"
                "    validate(body)\n"
                "    save(body)\n"
                "\n"
                '@app.post("/notes")\n'
                "def create(body: str):\n"
                "    keep(body)\n"
                "\n"
                '@app.put("/notes")\n'
                "def update(body: str):\n"
                "    keep(body)\n"
                "\n"
                '@app.post("/drafts")\n'
                "def draft(body: str):\n"
                "    save(body)\n"
                "\n"
                '@app.patch("/notes")\n'
                "def patch(body: str):\n"
                "    require_text(body)\n"
                "    validate(body)\n"
                "    save(body)\n",
            },
            contracts=True,
            data=True,
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Let notes reference uploaded files",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["validate"]}],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        asked = "\n".join(report.get("unchecked_inputs") or ())
        self.assertIn(" create: ", asked)
        self.assertIn(" update: ", asked)
        self.assertNotIn(" draft: ", asked)
        self.assertIn("takes input from POST /notes", asked)
        self.assertIn("stores it after validate(body)", asked)
        self.assertIn("unchecked_inputs", report["green"])
        # The routes past the one changed check are one question to answer,
        # asked whole in the answer that first asks it.
        grouped = [
            line
            for line in answer["answer_now"]["first"]
            if line.startswith("inputs to validate:")
        ]
        self.assertEqual(len(grouped), 1, answer["answer_now"])
        self.assertIn(" create", grouped[0])
        self.assertIn("3 place(s) take outside input", grouped[0])
        anchor = next(
            line.split(" ")[0]
            for line in report["unchecked_inputs"]
            if " create: " in line
        )
        # What the agent says is recorded in its words, never refused.
        kept = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=[anchor],
            reason="the changed check still refuses long bodies",
        )
        self.assertNotIn("not_decided", kept, kept)
        self.assertTrue(kept["recorded"], kept)
        for line in report["unchecked_inputs"]:
            decided = await plan_loop.edit_plan(
                self.service,
                plan=plan,
                decide=[line.split(" ")[0]],
                reason=f"blank bodies are still refused at {line.split(' ')[0]}",
            )
            self.assertNotIn("not_decided", decided, decided)
        report = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertNotIn("unchecked_inputs", report)
        # Removing the check says it is gone. The code calling it must
        # change; the routes past it are asked what still checks.
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Drop the note length limit",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "remove", "target": names["validate"]}],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        asked = "\n".join(report.get("unchecked_inputs") or ())
        self.assertIn("now stores it without validate(body)", asked)
        # A route calling the check itself must change, and is asked too:
        # a step on it (dropping the call) is no answer.
        self.assertIn(" patch: ", asked)
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["patch"]}],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        asked = "\n".join(report.get("unchecked_inputs") or ())
        # Still asked; named by its place, as the last report gave it whole.
        self.assertRegex(asked, r"(?m) patch(: |$)")
        anchor = next(
            line.split(" ")[0]
            for line in report["unchecked_inputs"]
            if line.split(": ")[0].endswith(" patch")
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=[anchor],
            reason="patch checks the body length itself",
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertNotIn(" patch: ", "\n".join(report.get("unchecked_inputs") or ()))

    async def test_a_refusal_reading_what_a_step_removes_goes_with_it(self):
        # A check refuses on a constant; a step removes the constant. The
        # check cannot keep that refusal: the plan says so at the check,
        # quoting it, and at each route that stores what it was given.
        repo, snapshot, names = await self.write(
            {
                "pyproject.toml": '[project]\nname = "shop"\n',
                "db/schema.sql": "CREATE TABLE notes (id int, body text);\n",
                "app/api.py": "import sqlite3\n"
                "from fastapi import FastAPI\n"
                "\n"
                "app = FastAPI()\n"
                "\n"
                "BODY_LIMIT = 100\n"
                "\n"
                "def validate(body):\n"
                "    if not body:\n"
                "        raise ValueError(body)\n"
                "    if len(body) > BODY_LIMIT:\n"
                "        raise ValueError(body)\n"
                "\n"
                "def save(body):\n"
                '    conn = sqlite3.connect("shop.db")\n'
                '    conn.execute("INSERT INTO notes (body) VALUES (?)", (body,))\n'
                "\n"
                '@app.post("/notes")\n'
                "def create(body: str):\n"
                "    validate(body)\n"
                "    save(body)\n",
            },
            contracts=True,
            data=True,
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Notes have no length limit",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "remove", "target": names["BODY_LIMIT"]}],
        )
        text = await plan_loop.round_text(self.service, plan, {}, whole=True)
        line = next(x for x in text.splitlines() if x.strip().startswith("validate "))
        self.assertIn("len(body) > BODY_LIMIT", line, text)
        self.assertIn("reading what the step removes", line, text)
        self.assertNotIn("not body", line, text)
        report = await plan_loop.check_plan(self.service, plan, report=True)
        asked = "\n".join(report.get("unchecked_inputs") or ())
        self.assertIn(" create: ", asked, report)
        self.assertIn("reading BODY_LIMIT go with it", asked)
        self.assertIn("stores it", asked)

    async def test_a_lost_refusal_says_where_the_checked_record_goes_back_out(self):
        # The check refuses on a member of a record by a constant a step
        # removes; a route returns that record. The question says the
        # record is returned by that route, with nothing refusing it.
        repo, snapshot, names = await self.write(
            {
                "pyproject.toml": '[project]\nname = "shop"\n',
                "db/schema.sql": "CREATE TABLE notes (id int, body text);\n",
                "app/api.py": "import sqlite3\n"
                "from dataclasses import dataclass\n"
                "from fastapi import FastAPI\n"
                "\n"
                "app = FastAPI()\n"
                "\n"
                "BODY_LIMIT = 100\n"
                "\n"
                "@dataclass\n"
                "class Note:\n"
                "    body: str\n"
                "\n"
                "    def check(self) -> None:\n"
                "        if len(self.body) > BODY_LIMIT:\n"
                "            raise ValueError(self.body)\n"
                "\n"
                "def save(note: Note) -> None:\n"
                '    conn = sqlite3.connect("shop.db")\n'
                '    conn.execute("INSERT INTO notes (body) VALUES (?)", (note.body,))\n'
                "\n"
                "def load() -> Note:\n"
                '    conn = sqlite3.connect("shop.db")\n'
                '    row = conn.execute("SELECT body FROM notes").fetchone()\n'
                "    return Note(row[0])\n"
                "\n"
                '@app.post("/notes")\n'
                "def create(body: str):\n"
                "    note = Note(body)\n"
                "    note.check()\n"
                "    save(note)\n"
                "\n"
                '@app.get("/notes")\n'
                "def show():\n"
                "    return load()\n",
            },
            contracts=True,
            data=True,
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Notes have no length limit",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "remove", "target": names["BODY_LIMIT"]}],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        asked = "\n".join(report.get("unchecked_inputs") or ())
        self.assertIn(" create: ", asked, report)
        self.assertIn("Note, which holds what was checked, is returned by", asked)
        self.assertIn("GET /notes", asked)

    async def test_a_wrapper_letting_a_checks_refusal_through_is_a_check(self):
        # A route runs a helper that only calls the body check: what the
        # check raises stops the helper and the route alike, so the helper
        # is a check, and removing it asks about the route. A helper that
        # catches what the check raises lets nothing through.
        repo, snapshot, names = await self.write(
            {
                "pyproject.toml": '[project]\nname = "shop"\n',
                "db/schema.sql": "CREATE TABLE notes (body text);\n",
                "app/api.py": "import sqlite3\n"
                "from fastapi import FastAPI\n"
                "\n"
                "app = FastAPI()\n"
                "\n"
                "def check_body(body):\n"
                "    if len(body) > 100:\n"
                "        raise ValueError(body)\n"
                "\n"
                "def tidy(body):\n"
                "    return body.strip()\n"
                "\n"
                "def require_body(body):\n"
                "    check_body(tidy(body))\n"
                "\n"
                "def try_body(body):\n"
                "    try:\n"
                "        check_body(body)\n"
                "    except ValueError:\n"
                "        pass\n"
                "\n"
                "def save(body):\n"
                '    conn = sqlite3.connect("shop.db")\n'
                '    conn.execute("INSERT INTO notes (body) VALUES (?)", (body,))\n'
                "\n"
                '@app.post("/notes")\n'
                "def create(body: str):\n"
                "    require_body(body)\n"
                "    save(body)\n"
                "\n"
                '@app.post("/drafts")\n'
                "def draft(body: str):\n"
                "    try_body(body)\n"
                "    save(body)\n",
            },
            contracts=True,
            data=True,
        )
        for helper, route in (("require_body", " create: "), ("try_body", None)):
            opened = await plan_loop.edit_plan(
                self.service,
                intent="Drop the note length limit",
                repo_url=repo,
                snapshot_id=snapshot,
            )
            plan = opened["plan"]
            self.addAsyncCleanup(
                self.plan_nodes,
                plan,
                "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
            )
            await plan_loop.edit_plan(
                self.service,
                plan=plan,
                steps=[{"op": "remove", "target": names[helper]}],
            )
            report = await plan_loop.check_plan(self.service, plan, report=True)
            asked = report.get("unchecked_inputs") or []
            if route:
                self.assertTrue(any(route in x for x in asked), report)
            else:
                self.assertFalse(any(" draft: " in x for x in asked), report)

    async def test_a_check_applied_to_routes_asks_each_route_when_it_goes(self):
        # A decorator refuses non-admins before two routes run; a third
        # route has none. Removing it asks the two routes it guarded, and
        # only another check applied to a route closes that route.
        repo, snapshot, names = await self.write(
            {
                "pyproject.toml": '[project]\nname = "shop"\n',
                "db/schema.sql": "CREATE TABLE notes (body text);\n",
                "app/api.py": "import functools\n"
                "import sqlite3\n"
                "from fastapi import FastAPI, Request\n"
                "\n"
                "app = FastAPI()\n"
                "\n"
                "def admin_only(handler):\n"
                "    @functools.wraps(handler)\n"
                "    def run(request: Request, body: str):\n"
                '        if request.headers.get("role") != "admin":\n'
                "            raise PermissionError()\n"
                "        return handler(request, body)\n"
                "    return run\n"
                "\n"
                "def signed_in(handler):\n"
                "    @functools.wraps(handler)\n"
                "    def run(request: Request, body: str):\n"
                '        if not request.headers.get("user"):\n'
                "            raise PermissionError()\n"
                "        return handler(request, body)\n"
                "    return run\n"
                "\n"
                "def save(body):\n"
                '    conn = sqlite3.connect("shop.db")\n'
                '    conn.execute("INSERT INTO notes (body) VALUES (?)", (body,))\n'
                "\n"
                '@app.post("/notes")\n'
                "@admin_only\n"
                "@signed_in\n"
                "def create(request: Request, body: str):\n"
                "    save(body)\n"
                "\n"
                '@app.put("/notes")\n'
                "@admin_only\n"
                "def update(request: Request, body: str):\n"
                "    save(body)\n"
                "\n"
                '@app.post("/drafts")\n'
                "def draft(request: Request, body: str):\n"
                "    save(body)\n",
            },
            contracts=True,
            data=True,
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Let every user write notes",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "remove", "target": names["admin_only"]}],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        asked = report.get("unchecked_inputs") or []
        text = "\n".join(asked)
        self.assertIn(" create: ", text, report)
        self.assertIn(" update: ", text)
        self.assertNotIn(" draft: ", text)
        anchors = {
            name: next(x for x in asked if f" {name}: " in x).split(" ")[0]
            for name in ("create", "update")
        }
        said = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=[anchors["update"]],
            reason="users still sign in",
        )
        self.assertNotIn("not_decided", said, said)
        decided = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=[anchors["create"]],
            reason="users still sign in",
        )
        self.assertNotIn("not_decided", decided, decided)

    async def test_a_check_on_its_own_object_asks_what_it_refused(self):
        # The check takes nothing but the object it is called on: routes
        # building the object from a request and saving it reach it through
        # what the object is made of. Each question says when the check
        # refuses, and once the working copy drops a refusal, which one.
        api = (
            "import sqlite3\n"
            "from fastapi import FastAPI\n"
            "\n"
            "app = FastAPI()\n"
            "\n"
            "def valid_file(name):\n"
            "    return name.isalnum()\n"
            "\n"
            "class Note:\n"
            "    def __init__(self, body, file):\n"
            "        self.body = body\n"
            "        self.file = file\n"
            "\n"
            "    def check(self):\n"
            "        if len(self.body) > 100:\n"
            "            raise ValueError(self.body)\n"
            "        if self.file:\n"
            "            if not valid_file(self.file):\n"
            "                raise ValueError(self.file)\n"
            "\n"
            "    def save(self):\n"
            "        self.check()\n"
            '        conn = sqlite3.connect("shop.db")\n'
            '        conn.execute("INSERT INTO notes (body) VALUES (?)", (self.body,))\n'
            "\n"
            '@app.post("/notes")\n'
            "def create(body: str, file: str):\n"
            "    Note(body, file).save()\n"
        )
        repo, snapshot, names = await self.write(
            {
                "pyproject.toml": '[project]\nname = "shop"\n',
                "db/schema.sql": "CREATE TABLE notes (id int, body text);\n",
                "app/api.py": api,
            },
            contracts=True,
            data=True,
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Drop attached files from notes",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": names["Note.check"],
                    "reason": "notes no longer carry a file",
                }
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        asked = "\n".join(report.get("unchecked_inputs") or ())
        self.assertIn(" create: ", asked, report)
        self.assertIn("takes input from POST /notes", asked)
        # The question quotes the refusal whose value the step names.
        self.assertIn(
            "Note.check refuses it when self.file > not valid_file(self.file), "
            "which step e1 names",
            asked,
        )
        # Answered while the check still refuses everything it did: once the
        # working copy drops a refusal, the place is asked again with it.
        first = next(x for x in report["unchecked_inputs"] if " create: " in x)
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=[first.split(" ")[0]],
            reason="the check keeps refusing long bodies and bad files",
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertNotIn(" create: ", "\n".join(report.get("unchecked_inputs") or ()))
        work = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(work, ignore_errors=True))
        Path(work, "app").mkdir()
        Path(work, "app", "api.py").write_text(
            api.replace(
                "        if self.file:\n"
                "            if not valid_file(self.file):\n"
                "                raise ValueError(self.file)\n",
                "",
            )
        )
        kept = getattr(self.service, "workspace", None)
        self.service.workspace = work
        self.addCleanup(setattr, self.service, "workspace", kept)
        report = await plan_loop.check_plan(self.service, plan, report=True)
        line = next(x for x in report["unchecked_inputs"] if " create: " in x)
        self.assertIn(
            "Note.check refused it when self.file > not valid_file(self.file), "
            "and the working copy no longer does",
            line,
        )
        self.assertNotIn("len(self.body)", line)
        decided = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=[line.split(" ")[0]],
            reason="the route checks the file name",
        )
        self.assertNotIn("not_decided", decided)

    async def test_an_edit_after_the_answer_reopens_a_check_named_by_name(self):
        # The working copy is there from the start and the step names the
        # check by name, not file:name. Answered while the check still
        # refuses everything, the place is asked again once the code being
        # written drops a refusal, with no other plan change in between.
        api = (
            "import sqlite3\n"
            "from fastapi import FastAPI\n"
            "\n"
            "app = FastAPI()\n"
            "\n"
            "def valid_file(name):\n"
            "    return name.isalnum()\n"
            "\n"
            "def check(body, file):\n"
            "    if len(body) > 100:\n"
            "        raise ValueError(body)\n"
            "    if file and not valid_file(file):\n"
            "        raise ValueError(file)\n"
            "\n"
            '@app.post("/notes")\n'
            "def create(body: str, file: str):\n"
            "    check(body, file)\n"
            '    conn = sqlite3.connect("shop.db")\n'
            '    conn.execute("INSERT INTO notes (body) VALUES (?)", (body,))\n'
        )
        repo, snapshot, names = await self.write(
            {
                "pyproject.toml": '[project]\nname = "shop"\n',
                "db/schema.sql": "CREATE TABLE notes (id int, body text);\n",
                "app/api.py": api,
            },
            contracts=True,
            data=True,
        )
        work = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(work, ignore_errors=True))
        Path(work, "app").mkdir()
        Path(work, "app", "api.py").write_text(api)
        kept = getattr(self.service, "workspace", None)
        self.service.workspace = work
        self.addCleanup(setattr, self.service, "workspace", kept)
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Drop attached files from notes",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": "check",
                    "reason": "notes no longer carry a file",
                }
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        first = next(x for x in report["unchecked_inputs"] if " create: " in x)
        decided = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=[first.split(" ")[0]],
            reason="the check keeps refusing long bodies",
        )
        self.assertNotIn("not_decided", decided)
        report = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertNotIn(" create: ", "\n".join(report.get("unchecked_inputs") or ()))
        Path(work, "app", "api.py").write_text(
            api.replace(
                "    if file and not valid_file(file):\n"
                "        raise ValueError(file)\n",
                "",
            )
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        line = next(x for x in report["unchecked_inputs"] if " create: " in x)
        self.assertIn("and the working copy no longer does", line)

    async def test_changing_code_that_only_shapes_checked_data_opens_no_exits(self):
        # A formatter both handlers run on the account, and a "check" whose
        # answer no caller looks at: neither can stop anyone, so changing
        # them changes no one's access to the data.
        repo, snapshot, names = await self.write(
            {
                "pyproject.toml": '[project]\nname = "shop"\n',
                "db/schema.sql": "CREATE TABLE accounts (id int, email text);\n",
                "app/api.py": "import sqlite3\n"
                "import requests\n"
                "from fastapi import FastAPI\n"
                "\n"
                "app = FastAPI()\n"
                "\n"
                "def load(conn, key):\n"
                '    return conn.execute("SELECT email FROM accounts WHERE id = ?", (key,))\n'
                "\n"
                "def shape(account):\n"
                '    return {"email": account}\n'
                "\n"
                "def can_view(user, key):\n"
                "    return user == key\n"
                "\n"
                "def register(conn, key):\n"
                "    if key < 0:\n"
                "        raise ValueError(key)\n"
                '    conn.execute("INSERT INTO accounts (id) VALUES (?)", (key,))\n'
                "\n"
                '@app.get("/account")\n'
                "def show(user: int, key: int):\n"
                "    can_view(user, key)\n"
                '    conn = sqlite3.connect("shop.db")\n'
                "    register(conn, key)\n"
                "    return shape(load(conn, key))\n"
                "\n"
                '@app.post("/mail")\n'
                "def mail(payload: dict):\n"
                "    return payload\n"
                "\n"
                '@app.post("/share")\n'
                "def share(user: int, key: int):\n"
                "    can_view(user, key)\n"
                '    conn = sqlite3.connect("shop.db")\n'
                "    register(conn, key)\n"
                "    account = shape(load(conn, key))\n"
                '    requests.post("http://shop/mail", json={"to": account})\n'
                "\n"
                "def digest():\n"
                '    conn = sqlite3.connect("shop.db")\n'
                "    account = load(conn, 1)\n"
                '    requests.post("http://shop/mail", json={"to": account})\n',
            },
            contracts=True,
            data=True,
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Change how an account is shown",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        # A writer that raises on bad input is not a check either.
        for target in ("shape", "can_view", "register"):
            answer = await plan_loop.edit_plan(
                self.service,
                plan=plan,
                steps=[{"op": "change_behaviour", "target": names[target]}],
            )
            reached = "\n".join(answer.get("newly_reached") or ())
            self.assertNotIn("skips the changed check", reached, target)
            self.assertNotIn("changed check guards", answer["next"], target)

    async def test_a_step_reaches_its_breaks_and_decisions_are_commits(self):
        plan, names = await self.open()
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": BREAK,
                }
            ],
        )
        self.assertIn("commit", answer)
        # Its callers must change: each is a suggested edit, in the plan.
        exported = await plan_loop.export_plan(self.service, plan)
        use = [p for p in exported["places"] if p["place"] == "app.py:4"]
        self.assertEqual(use[0]["auto"], "suggested", exported["places"])
        # A decision can be undone with a revert: a new commit, nothing erased.
        answer = await plan_loop.edit_plan(
            self.service, plan=plan, decide=["app.py:4"]
        )
        answer = await plan_loop.edit_plan(
            self.service, plan=plan, revert=answer["commit"]
        )
        self.assertNotIn("contradicted", answer)
        answer = await plan_loop.edit_plan(
            self.service, plan=plan, decide=["app.py"]
        )
        report = await plan_loop.check_plan(self.service, plan, report=True, full=True)
        self.assertIn("app.py", report["plan_places"])
        self.assertNotIn("contradicted", report)
        # A plain check lists only what changed since the last one.
        again = await plan_loop.check_plan(self.service, plan)
        self.assertNotIn("plan_places", again)
        self.assertNotIn("open", again)
        self.assertTrue(again["since_last_check"].startswith("0 newly open"), again)

        log = await plan_loop.log_plan(self.service, plan)
        self.assertEqual([c["seq"] for c in log], [1, 2, 3, 4, 5])
        rows = await self.plan_nodes(
            plan, "MATCH (l:Layer {layer_id: $plan}) RETURN size(l.log) AS n"
        )
        self.assertEqual(rows[0]["n"], 5)
        # The plan is a layer: changed copies of the code it changes.
        rows = await self.plan_nodes(
            plan,
            "MATCH (n:GraphNode {layer_id: $plan}) WHERE n.plan_verdict IS NOT NULL "
            "RETURN n.plan_verdict AS verdict, n.name AS name",
        )
        self.assertIn({"verdict": "change", "name": "use"}, rows)
        exported = await plan_loop.export_plan(self.service, plan)
        roles = {n["name"]: n["role"] for n in exported["layer"]["nodes"]}
        self.assertEqual(roles.get("use"), "changed", roles)
        rows = await self.plan_nodes(
            plan,
            "MATCH (n:GraphNode {layer_id: $plan}) WHERE n.plan_change IS NOT NULL "
            "RETURN n.name AS name",
        )
        self.assertEqual(rows, [{"name": "helper"}])

    async def test_a_plan_is_read_back_from_the_graph_and_merged_by_a_person(self):
        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": BREAK,
                }
            ],
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=["tests/test_base.py"],
        )
        before = await plan_loop.export_plan(self.service, plan)
        # A restarted server holds nothing in memory: the plan is replayed
        # from its commits.
        self.service._plan_loops.clear()
        plan_session._sessions(self.service).clear()
        after = await plan_loop.export_plan(self.service, plan)
        self.assertEqual(before["places"], after["places"])

        diff = await plan_loop.diff_plan(self.service, plan)
        self.assertEqual(len(diff["steps_added"]), 1)
        merged = await plan_loop.merge_plan(self.service, plan, "reviewer")
        self.assertEqual(merged["merged_by"], "reviewer")
        diff = await plan_loop.diff_plan(self.service, plan)
        self.assertEqual(diff["steps_added"], [])
        self.assertEqual(diff["decisions"], [])

    async def test_removing_a_step_drops_the_answers_that_went_with_it(self):
        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": BREAK,
                }
            ],
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=["app.py"],
        )
        step = (await plan_loop.export_plan(self.service, plan))["steps"][0]["id"]
        answer = await plan_loop.edit_plan(self.service, plan=plan, remove_step=step)
        # The answers about places only the removed step reached go with
        # it, in the same change, and the reply says so.
        self.assertIn(f"went with {step}", answer["forgot"][0])
        self.assertTrue(any("app.py" in line for line in answer["forgot"][1:]))
        report = await plan_loop.check_plan(self.service, plan)
        self.assertNotIn("stale", report)
        self.assertNotIn("open", report)
        self.assertFalse(
            plan_loop._decisions(await plan_loop._load(self.service, plan))
        )

    async def test_several_steps_are_removed_in_one_change(self):
        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {"op": "add", "name": "first", "target": "app.py", "uses": []},
                {"op": "add", "name": "second", "target": "app.py", "uses": []},
                {"op": "add", "name": "third", "target": "app.py", "uses": []},
            ],
        )
        ids = [
            s["id"] for s in (await plan_loop.export_plan(self.service, plan))["steps"]
        ]
        with self.assertRaisesRegex(ValueError, "no step 'e99'"):
            await plan_loop.edit_plan(
                self.service, plan=plan, remove_step=[ids[0], "e99"]
            )
        removed = await plan_loop.edit_plan(
            self.service, plan=plan, remove_step=ids[:2]
        )
        self.assertEqual(removed["says"], f"Removed steps {ids[0]}, {ids[1]}.")
        left = (await plan_loop.export_plan(self.service, plan))["steps"]
        self.assertEqual([s["id"] for s in left], ids[2:])
        # A removal and new steps in one call are recorded one after the
        # other, removal first.
        both = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            remove_step=[ids[2]],
            steps=[{"op": "add", "name": "fourth", "target": "app.py", "uses": []}],
        )
        self.assertIn(f"Removed step {ids[2]}", both["says"])
        left = (await plan_loop.export_plan(self.service, plan))["steps"]
        self.assertEqual(len(left), 1)
        self.assertNotEqual(left[0]["id"], ids[2])

    async def snapshot_of(self, repo, files):
        """Index ``files`` as a newer snapshot of ``repo``: the code after the
        change."""
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            output = await TreeSitterTool(directory).analyze(repo)
        snapshot = output.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([output], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        return snapshot

    async def test_the_plan_proposes_code_beside_the_graph_and_is_checked(self):
        plan, names = await self.open()
        # New code that calls existing code.
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "add",
                    "uses": [],
                    "name": "helper_v2",
                    "target": "base.py",
                    "links": ["CALLS " + names["helper"]],
                }
            ],
        )
        self.assertIn("add 1", answer["proposed_code"], answer)
        self.assertNotIn("overlay_conflicts", answer)
        # Removing what the new code calls is flagged.
        answer = await plan_loop.edit_plan(
            self.service, plan=plan, steps=[{"op": "remove", "target": names["helper"]}]
        )
        self.assertTrue(
            any(
                "which step" in c and "removes" in c
                for c in answer["overlay_conflicts"]
            ),
            answer,
        )
        # A link to remove that the code does not have is flagged; one it has
        # is not.
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {"op": "unlink", "target": names["use"], "to": names["helper"]},
                {"op": "unlink", "target": names["top"], "to": names["helper"]},
            ],
        )
        missing = [c for c in answer["overlay_conflicts"] if "in the code" in c]
        self.assertEqual(len(missing), 1, answer)
        self.assertIn("top", missing[0])
        # Shorthands are modify moves.
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "rename", "target": names["use"], "replacement": "use_v2"}],
        )
        overlay = (await plan_loop.export_plan(self.service, plan))["overlay"]
        self.assertEqual(
            [(e["op"], e.get("aspect")) for e in overlay],
            [
                ("add", None),
                ("remove", None),
                ("unlink", None),
                ("unlink", None),
                ("modify", "name"),
            ],
        )
        # The overlay is in the graph, linked to the code it changes; the code
        # graph itself is untouched.
        rows = await self.plan_nodes(
            plan,
            "MATCH (n:GraphNode {layer_id: $plan}) "
            "RETURN n.name AS name, coalesce(n.deleted, false) AS deleted "
            "ORDER BY name",
        )
        self.assertIn({"name": "helper", "deleted": True}, rows)
        self.assertIn({"name": "helper_v2", "deleted": False}, rows)
        report = await plan_loop.check_plan(self.service, plan, report=True, full=True)
        self.assertTrue(any("add helper_v2" in line for line in report["overlay"]))

    async def test_the_merge_gate_compares_new_code_with_the_proposal(self):
        repo, snapshot, names = await self.write(SOURCES)
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Rename helper and add a checker",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {"op": "rename", "target": names["helper"], "replacement": "compute"},
                {"op": "add", "name": "check", "target": "base.py", "uses": []},
                {"op": "remove", "target": names["top"]},
            ],
        )
        after = dict(SOURCES)
        after["base.py"] = after["base.py"].replace("helper", "compute") + (
            "\ndef check():\n    return compute()\n\ndef extra():\n    return 2\n"
        )
        after["app.py"] = after["app.py"].replace("helper", "compute")
        after["tests/test_base.py"] = after["tests/test_base.py"].replace(
            "helper", "compute"
        )
        later = await self.snapshot_of(repo, after)
        gate = await plan_loop.conform_plan(self.service, plan, later)
        status = {
            g["change"].split(":", 1)[1].strip().split()[0]: g["status"]
            for g in gate["changes"]
        }
        self.assertEqual(status, {"~": "done", "+": "done", "\u2212": "missing"}, gate)
        self.assertTrue(any("extra" in line for line in gate["unplanned_added"]), gate)

    async def test_a_second_step_adding_the_same_declaration_keeps_the_plan(self):
        repo, snapshot, names = await self.write(SOURCES)
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Add a check",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "add", "name": "check", "target": "base.py", "uses": []}],
        )
        # Another step adds it again: the layer's proposed node is rewritten,
        # not created a second time.
        again = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "add", "name": "check", "target": "app.py", "uses": []}],
        )
        self.assertNotIn("error", again)
        removed = await plan_loop.edit_plan(self.service, plan=plan, remove_step="e1")
        self.assertNotIn("error", removed)

    async def test_decisions_follow_their_code_to_a_newer_snapshot(self):
        repo, snapshot, names = await self.write(SOURCES)
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Make helper take a flag",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": BREAK,
                }
            ],
        )
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=["app.py", "base.py", "tests/test_base.py"],
        )
        self.assertEqual(answer["open_count"], 0, answer)
        # The same code, three lines lower: decisions move with it.
        later = await self.snapshot_of(
            repo, {p: "# moved\n# down\n# three\n" + c for p, c in SOURCES.items()}
        )
        report = await plan_loop.check_plan(
            self.service, plan, snapshot_id=later, report=True, full=True
        )
        self.assertNotIn("stale", report)
        self.assertTrue(report["moved"], report)
        self.assertNotIn("open", report)

    async def test_decisions_follow_renamed_code_and_flag_changed_code(self):
        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": BREAK,
                }
            ],
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=["app.py", "base.py", "tests/test_base.py"],
        )
        record = await plan_loop._load(self.service, plan)
        repo = record["repo_url"]
        # use() renamed and moved to another file, its text otherwise the
        # same: its decision follows it.
        renamed = dict(SOURCES)
        renamed["app.py"] = (
            "from base import Base, helper\n"
            "from tools import use_helper\n"
            "\n"
            "def top():\n"
            "    return use_helper()\n"
            "\n"
            "top()\n"
        )
        renamed["tools.py"] = (
            "from base import helper\n\n# moved here\n\n"
            "def use_helper():\n"
            "        return helper()\n"
        )
        later = await self.snapshot_of(repo, renamed)
        report = await plan_loop.check_plan(
            self.service, plan, snapshot_id=later, report=True, full=True
        )
        moved = report.get("moved") or []
        self.assertTrue(
            any("tools.py" in m and "use renamed use_helper" in m for m in moved),
            report,
        )
        self.assertFalse(
            any("tools.py" in s for s in report.get("stale", [])),
            report,
        )
        # use() kept its name and place but its text changed: the decision
        # stays and is flagged.
        changed = dict(SOURCES)
        changed["app.py"] = SOURCES["app.py"].replace(
            "    return helper()\n", "    return helper() + 1\n"
        )
        later = await self.snapshot_of(repo, changed)
        report = await plan_loop.check_plan(
            self.service, plan, snapshot_id=later, report=True, full=True
        )
        stale = report.get("stale") or []
        self.assertTrue(
            any(
                s.startswith("app.py:")
                and s.endswith("code changed since the decision (said)")
                for s in stale
            ),
            stale,
        )
        self.assertFalse(any(s.startswith("base.py") for s in stale), stale)

    async def test_a_decision_does_not_follow_to_a_twin_that_already_existed(self):
        twin = dict(SOURCES)
        twin["app.py"] = (
            "from base import Base, helper\n"
            "\n"
            "def also():\n"
            "    return helper()\n"
            "\n"
            "def use():\n"
            "    return helper()\n"
            "\n"
            "def top():\n"
            "    return use() + also()\n"
            "\n"
            "top()\n"
        )
        repo, snapshot, names = await self.write(twin)
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Make helper take a flag",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": BREAK,
                }
            ],
        )
        answer = await plan_loop.edit_plan(
            self.service, plan=plan, decide="app.py:7"
        )
        self.assertNotIn("not_found", answer)
        # use() is deleted; also() has the same text but was there already,
        # so the decision about use() does not move to it.
        gone = dict(twin)
        gone["app.py"] = (
            "from base import Base, helper\n"
            "\n"
            "def also():\n"
            "    return helper()\n"
            "\n"
            "# one\n# two\n# three\n# four\n"
            "def top():\n"
            "    return also()\n"
            "\n"
            "top()\n"
        )
        later = await self.snapshot_of(repo, gone)
        report = await plan_loop.check_plan(
            self.service, plan, snapshot_id=later, report=True, full=True
        )
        self.assertFalse(report.get("moved"), report)
        self.assertIn("app.py:7: no longer reached by the plan", report["stale"])
        # The same deletion where also() is new code: that is where use()
        # went (renamed), so the decision follows.
        record = await plan_loop._load(self.service, plan)
        record["twins"] = set()
        reached = plan_loop._reached(record)
        prints = record["current_prints"]
        followed = plan_loop._follow(reached, plan_loop._recorded(record), prints)
        self.assertTrue(
            any(d.get("renamed_from") == "use" for d in followed.values()), followed
        )

    async def test_a_step_follows_its_renamed_target(self):
        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": BREAK,
                }
            ],
        )
        await plan_loop.edit_plan(
            self.service, plan=plan, decide=["app.py", "base.py"]
        )
        before = await plan_loop.check_plan(self.service, plan, report=True, full=True)
        record = await plan_loop._load(self.service, plan)
        # helper renamed to compute everywhere, its code otherwise the same.
        renamed = {
            path: text.replace("helper", "compute") for path, text in SOURCES.items()
        }
        later = await self.snapshot_of(record["repo_url"], renamed)
        report = await plan_loop.check_plan(
            self.service, plan, snapshot_id=later, report=True, full=True
        )
        moved = report.get("moved") or []
        self.assertTrue(
            any(m.startswith("step e1: ") and "compute" in m for m in moved), report
        )
        # The step still reaches the callers, and their decisions hold.
        self.assertEqual(
            len(report["plan_places"].splitlines()),
            len(before["plan_places"].splitlines()),
            report,
        )
        self.assertFalse(
            [s for s in report.get("stale", []) if "no longer reached" in s], report
        )

    async def test_impact_is_shown_not_cleared_and_shrinking_says_what_it_drops(self):
        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": BREAK,
                }
            ],
        )
        # Code inside what a step targets is that step's own work.
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "modify",
                    "aspect": "behaviour",
                    "target": "base.py",
                    "parts": ["Base", "helper"],
                }
            ],
        )
        exported = await plan_loop.export_plan(self.service, plan)
        run = next(p for p in exported["places"] if p["name"].endswith("Base.run"))
        self.assertEqual(run["verdict"], "covered", run)
        # Removing a step says which places leave the plan, with their links.
        answer = await plan_loop.edit_plan(self.service, plan=plan, remove_step="e1")
        dropped = answer["dropped_from_plan"]
        self.assertIn("Removing e1 takes", dropped[0])
        self.assertTrue(any("app.py:4 use" in d for d in dropped[1:]), dropped)
        self.assertIn("1 drop to re-test", dropped[0])
        # What helper's users do with its changed behaviour is listed to
        # check, grouped by the step that reaches them.
        # A question an earlier answer asked whole is named by its id, the
        # end of what it asks and its places when asked again.
        plan_loop._plans(self.service)[plan].pop("asked_lines", None)
        check = await plan_loop.check_plan(self.service, plan)
        lines = [r for r in check["answer_now"]["also"] if "app.py" in r]
        self.assertTrue(lines, check)
        self.assertRegex(lines[0], r"^s[0-9a-f]{8}: grouped: ")
        again = await plan_loop.check_plan(self.service, plan)
        short = [r for r in again["answer_now"]["also"] if "app.py" in r]
        self.assertRegex(short[0], r"^s[0-9a-f]{8}: .*, to decide: app\.py:")
        self.assertLess(len(short[0]), len(lines[0]))

    async def test_a_step_too_slow_to_read_is_refused_alone(self):
        plan, names = await self.open()
        real = plan_session._read_edit
        tries = []

        class TimedOut(Exception):
            code = "Neo.ClientError.Transaction.TransactionTimedOutClientConfiguration"

        async def slow(service, edit, repo_url, snapshot_id, timeout):
            tries.append((edit["target"], timeout))
            if "top" in (edit.get("parts") or ()):
                raise TimedOut()
            return await real(service, edit, repo_url, snapshot_id, timeout)

        with mock.patch.object(plan_session, "_read_edit", slow):
            answer = await plan_loop.edit_plan(
                self.service,
                plan=plan,
                steps=[
                    {
                        "op": "modify",
                        "aspect": "behaviour",
                        "target": "app.py",
                        "parts": ["top"],
                    },
                    {
                        "op": "change_signature",
                        "target": names["helper"],
                        "callers": "change",
                        "reason": BREAK,
                    },
                ],
            )
        refused = answer["not_added"][0]
        self.assertIn("could not be read in the time a read has", refused["error"])
        self.assertEqual(refused["target"], "app.py")
        exported = await plan_loop.export_plan(self.service, plan)
        self.assertEqual(len(exported["steps"]), 1, exported["steps"])
        # The slow step is read once, and every read has the slow-step limit,
        # not what is left of the call's time.
        self.assertEqual([t for t, _ in tries].count("app.py"), 1, tries)
        self.assertTrue(all(t >= 300 for _, t in tries), tries)

    async def test_a_read_longer_than_the_call_goes_on_for_the_next_call(self):
        plan, names = await self.open()
        real = plan_session._read_edit
        gate = asyncio.Event()
        reads = []

        async def held(service, edit, repo_url, snapshot_id, timeout):
            reads.append(edit["target"])
            await gate.wait()
            return await real(service, edit, repo_url, snapshot_id, timeout)

        step = {
            "op": "change_signature",
            "target": names["helper"],
            "callers": "change",
            "reason": BREAK,
        }
        with mock.patch.object(plan_session, "_read_edit", held):
            with call_budget.started(budget=3):
                answer = await plan_loop.edit_plan(
                    self.service, plan=plan, steps=[step]
                )
            refused = answer["not_added"][0]
            self.assertIn("still being read", refused["error"])
            exported = await plan_loop.export_plan(self.service, plan)
            self.assertFalse(exported["steps"], exported)
            # The read went on after the call; the step sent again takes it.
            gate.set()
            await asyncio.sleep(0)
            answer = await plan_loop.edit_plan(self.service, plan=plan, steps=[step])
        self.assertNotIn("not_added", answer)
        exported = await plan_loop.export_plan(self.service, plan)
        self.assertEqual(len(exported["steps"]), 1, exported["steps"])
        self.assertEqual(reads, [names["helper"]])

    async def test_a_call_keeps_time_after_its_reads(self):
        # Waiting on a step's read leaves the call time for what the plan
        # reads around it: a read past that goes on for the next call.
        plan, names = await self.open()
        real = plan_session._read_edit

        async def slow(service, edit, repo_url, snapshot_id, timeout):
            await asyncio.sleep(3)
            return await real(service, edit, repo_url, snapshot_id, timeout)

        step = {
            "op": "change_signature",
            "target": names["helper"],
            "callers": "change",
            "reason": BREAK,
        }
        with mock.patch.object(plan_session, "_read_edit", slow):
            with call_budget.started(budget=4):
                answer = await plan_loop.edit_plan(
                    self.service, plan=plan, steps=[step]
                )
            self.assertIn("still being read", answer["not_added"][0]["error"])
            await asyncio.sleep(3)
            answer = await plan_loop.edit_plan(self.service, plan=plan, steps=[step])
        self.assertNotIn("not_added", answer)

    async def test_a_change_answers_at_once_and_lands_in_the_next_answer(self):
        plan, names = await self.open()
        real = plan_session._read_edit

        async def slow(service, edit, repo_url, snapshot_id, timeout):
            await asyncio.sleep(1)
            return await real(service, edit, repo_url, snapshot_id, timeout)

        step = {
            "op": "change_signature",
            "target": names["helper"],
            "callers": "change",
            "reason": BREAK,
        }
        with (
            mock.patch.object(plan_session, "_read_edit", slow),
            mock.patch.object(plan_loop, "ANSWER_WAIT", 0.1),
        ):
            answer = await plan_loop.edit_plan_soon(
                self.service, plan=plan, steps=[step]
            )
            self.assertEqual(answer["reading"], 1, answer)
            self.assertIn("recorded in the background", answer["says"])
            # A second change is recorded after the first.
            again = await plan_loop.edit_plan_soon(
                self.service,
                plan=plan,
                steps=[{"op": "change_behaviour", "target": names["use"]}],
            )
            self.assertEqual(again["reading"], 2, again)
            # Behind: told plainly to stop sending and wait.
            self.assertIn("stop sending changes", again["says"])
            self.assertIn("Wait", again["next"])
            checked = await plan_loop.check_plan_soon(self.service, plan)
        self.assertNotIn("reading", checked)
        self.assertEqual(len(checked["landed"]), 2, checked)
        exported = await plan_loop.export_plan(self.service, plan)
        self.assertEqual(
            [s["target"] for s in exported["steps"]],
            [names["helper"], names["use"]],
        )
        # Said once: the next answer carries nothing landed.
        checked = await plan_loop.check_plan_soon(self.service, plan)
        self.assertNotIn("landed", checked)
        # A change recorded within the wait answers as it always did.
        answer = await plan_loop.edit_plan_soon(
            self.service, plan=plan, remove_step="e2"
        )
        self.assertNotIn("reading", answer)
        self.assertNotIn("landed", answer)
        # A check while a change is still being recorded says to wait, with
        # no older answer to work on as if it were the plan's.
        last = await plan_loop.check_plan_soon(self.service, plan)
        with (
            mock.patch.object(plan_session, "_read_edit", slow),
            mock.patch.object(plan_loop, "ANSWER_WAIT", 0.1),
        ):
            await plan_loop.edit_plan_soon(
                self.service,
                plan=plan,
                steps=[{"op": "change_behaviour", "target": names["use"]}],
            )
            with mock.patch.object(call_budget, "limit", lambda *a: 30.2):
                meanwhile = await plan_loop.check_plan_soon(self.service, plan)
            self.assertEqual(meanwhile["reading"], 1, meanwhile)
            self.assertIn("1 change(s) still being recorded", meanwhile["says"])
            self.assertIn("Wait", meanwhile["next"])
            self.assertNotIn("summary", meanwhile)
            self.assertIn("summary", last)
            # Then the change lands as before.
            checked = await plan_loop.check_plan_soon(self.service, plan)
        self.assertNotIn("reading", checked)

    async def test_a_file_step_reaches_from_the_declarations_it_names(self):
        whole, names = await self.open()
        # A file named whole is a step on the file as a whole, by its path
        # or by the qualified name the graph's answers give it.
        repo = names["top"].split("::", 1)[0]
        for target in ("app.py", f"{repo}::app.py::file"):
            answer = await plan_loop.edit_plan(
                self.service,
                plan=whole,
                steps=[{"op": "modify", "aspect": "behaviour", "target": target}],
            )
            self.assertNotIn("not_added", answer, answer)
        plan, names = await self.open()
        # Naming a part holds that declaration only; the rest of the file is
        # reached through its links (top calls use, so it must change).
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "modify",
                    "aspect": "signature",
                    "target": "app.py",
                    "parts": ["use"],
                    "callers": "change",
                }
            ],
        )
        held = answer["held"]
        self.assertTrue(held[0].startswith("e1 holds 1 declaration(s): app.py:"), held)
        self.assertIn("use", held[0])
        self.assertNotIn("top", held[0])
        exported = await plan_loop.export_plan(self.service, plan)
        top = next(p for p in exported["places"] if p["name"].endswith("top"))
        self.assertNotEqual(top.get("inside"), ["e1"], top)
        # The report lists what changes by reason, each reason once. A
        # step's reason gives its files: plan_places names the places in
        # them with the step's id.
        report = await plan_loop.check_plan(self.service, plan, report=True, full=True)
        self.assertIn(["app.py"], list(report["changes"].values()), report["changes"])
        self.assertIn("use [planned in e1]", report["plan_places"], report)

    async def test_a_class_step_holds_the_members_that_use_what_it_names(self):
        repo, snapshot, names = await self.write(
            {
                "store.py": "class Store:\n"
                "    def find(self, key):\n"
                "        return self.load(key)\n"
                "\n"
                "    def load(self, key):\n"
                "        return key\n"
                "\n"
                "    def size(self):\n"
                "        return 0\n",
            }
        )
        opened = await plan_loop.edit_plan(
            self.service, intent="Change load", repo_url=repo, snapshot_id=snapshot
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "modify",
                    "aspect": "signature",
                    "target": names["Store"],
                    "parts": ["load"],
                    "callers": "change",
                }
            ],
        )
        held = " ".join(answer.get("held") or [])
        self.assertIn("load", held, answer)
        self.assertNotIn("size", held)

    async def test_a_step_on_a_schema_file_reaches_what_serves_it(self):
        # The .proto declares the RPC; the servicer handles it. Changing the
        # file changes the RPC, so its handler is a place of the plan.
        repo, snapshot, names = await self.write(
            {
                "demo.proto": 'syntax = "proto3";\n'
                "package shop;\n"
                "service EmailService {\n"
                "  rpc Send(SendRequest) returns (SendReply) {}\n"
                "}\n"
                "message SendRequest { string to = 1; }\n"
                "message SendReply { bool ok = 1; }\n",
                "email_server.py": "import demo_pb2_grpc\n\n\n"
                "class Email(demo_pb2_grpc.EmailServiceServicer):\n"
                "    def Send(self, request, context):\n"
                "        pass\n",
                "other.py": "def unrelated():\n    return 1\n",
            },
            contracts=True,
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Change the email RPC",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "modify",
                    "aspect": "signature",
                    "target": "demo.proto",
                    "parts": ["EmailService"],
                }
            ],
        )
        exported = await plan_loop.export_plan(self.service, plan)
        reached = {p["file"]: p for p in exported["places"]}
        self.assertIn("email_server.py", reached, exported["places"])
        self.assertNotIn("other.py", reached)

    async def test_plan_places_tag_the_declarations_a_step_names(self):
        repo, snapshot, names = await self.write(
            {
                "client.py": "def is_error(e):\n    return bool(e)\n\n\n"
                "def run_id(e):\n    return e.id if is_error(e) else None\n\n\n"
                "def helper(x):\n    return run_id(x)\n\n\n"
                "def other():\n    return 1\n",
                "main.py": "from client import helper\n\n\n"
                "def go(x):\n    return helper(x)\n",
            }
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Change error helpers",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": "client.py",
                    "parts": ["is_error", "run_id"],
                }
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True, full=True)
        line = next(
            x for x in report["plan_places"].splitlines() if x.startswith("client.py")
        )
        # The two declarations the step names say so; the file's other code
        # is not tagged as planned.
        self.assertIn("is_error [planned in e1] (1)", line, line)
        self.assertIn("run_id [planned in e1] (5)", line, line)
        self.assertNotIn("helper [planned", line, line)
        self.assertNotIn("other [planned", line, line)

    async def test_a_report_names_its_long_parts_and_lists_them_on_request(self):
        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["helper"]}],
        )
        full = await plan_loop.check_plan(self.service, plan, report=True, full=True)
        short = await plan_loop.check_plan(self.service, plan, report=True)
        # What the answer is written from was given whole by the last
        # report and has not changed, so it is named, not repeated; the
        # changes by reason are listed on request, asked for before the
        # answer.
        self.assertNotIn("plan_places", short)
        self.assertNotIn("changes", short)
        self.assertIn("plan_places (", short["more_parts"])
        self.assertIn("changes (", short["more_parts"])
        self.assertEqual(short["summary"], full["summary"])
        again = await plan_loop.check_plan(
            self.service, plan, report=True, parts=["changes"]
        )
        # Given whole by the full report and unchanged since: asked for
        # again, it says so instead of repeating its entries.
        self.assertIn("0 entr(ies) gone, 0 new", again["changes"]["since_last_given"])
        self.assertNotIn("modify behaviour", again["changes"])
        self.assertNotIn("steps", short)
        self.assertNotIn("open", short)
        self.assertIn("steps (1 line(s))", short["more_parts"])
        asked = await plan_loop.check_plan(
            self.service, plan, report=True, parts=["open", "steps", "nothing"]
        )
        # The full report gave open whole and nothing changed since: asked
        # for again, it says so instead of repeating its lines.
        self.assertIn("0 line(s) gone, 0 new", asked["open"])
        self.assertNotIn("app.py", asked["open"])
        self.assertEqual(asked["parts_not_in_report"], ["nothing"])

    async def test_a_report_asks_about_groups_reached_outside_the_plans_files(self):
        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["helper"]}],
        )
        out = await plan_loop.check_plan(
            self.service, plan, report=True, parts=["final_answer"]
        )
        # The caller in another file is reached but no one is asked about it
        # place by place: the report asks once for its impact group, and the
        # answer leaves it out until a decision says it changes.
        (line,) = out["group_questions"]
        self.assertIn("app.py:4 use [re-test]: calls helper", line)
        self.assertNotIn("`use`", out["final_answer"])
        self.assertIn("group_questions lists", out["next"])
        self.assertIn("1 more to judge", out["summary"])
        group = line.split(":", 1)[0]
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=[
                {
                    "places": [group],
                    "reason": "passes the flag on to its callers",
                }
            ],
        )
        again = await plan_loop.check_plan(
            self.service, plan, report=True, parts=["final_answer"]
        )
        self.assertNotIn("group_questions", again)
        self.assertIn("`use`: passes the flag on", again["final_answer"])

    async def test_the_engine_writes_the_answer_and_the_agent_changes_the_plan(self):
        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": BREAK,
                }
            ],
        )
        out = await plan_loop.check_plan(self.service, plan, report=True)
        # Every report names the answer written from the plan, and gives
        # its text whole when asked for, as often as asked; the places it
        # is written from are listed only when asked for.
        self.assertNotIn("final_answer", out)
        self.assertIn("final_answer (", out["more_parts"])
        for _ in range(2):
            given = await plan_loop.check_plan(
                self.service, plan, report=True, parts=["final_answer"]
            )
            self.assertTrue(given["final_answer"].startswith("# "), given)
        self.assertNotIn("plan_places", out)
        self.assertIn("plan_places (", out["more_parts"])
        # It says how much the engine settled and how much the agent did.
        self.assertIn("Settled by the engine: 4; by your decisions: 0", out["summary"])
        if not out.get("open") and not out.get("contradicted"):
            self.assertEqual(out["next"], plan_loop._ANSWER_NEXT)
        asked = await plan_loop.check_plan(
            self.service, plan, report=True, parts=["plan_places"]
        )
        self.assertIn("plan_places", asked)


class OneCallTests(unittest.TestCase):
    """Fewer, shorter answers: several decisions per call, reports that do
    not repeat what an earlier report gave."""

    def test_a_question_asked_before_is_named_short(self):
        service = type("S", (), {})()
        plan_loop._plans(service)["p"] = {}
        line = (
            "api/a.go:19 API.post: step e2 changes check, a check on what it is given"
        )
        group = "s1: grouped: step e1 changes what it uses: 2 place(s) to decide: a.go:3, b.go:4"
        reply = {
            "plan": "p",
            "answer_now": {"open": 2, "first": [line, group], "how": "Answer by id."},
        }
        first = plan_loop._lead(reply, service)["answer_now"]
        self.assertEqual(first["first"], [line, group])
        self.assertEqual(first["how"], "Answer by id.")
        again = plan_loop._lead(json.loads(json.dumps(reply)), service)["answer_now"]
        self.assertEqual(
            again["first"],
            [
                "api/a.go:19 API.post",
                "s1: grouped: step e1 changes what it uses, to decide: a.go:3, b.go:4",
            ],
        )
        self.assertNotEqual(again.get("how"), "Answer by id.")
        # A report names the owed questions it gave before short, and gives
        # the new ones whole.
        record = {"last_report": {}, "last_lines": {"no_input": [line]}}
        new_line = "api/b.go:7 API.get: passes no input the new behaviour needs"
        shown = plan_loop._report_parts(
            {"green": "not yet", "no_input": [line, new_line]}, False, [], record
        )
        self.assertEqual(shown["no_input"], ["api/a.go:19 API.post", new_line])
        # A question keeping the plan from green is given whole every time.
        shown = plan_loop._report_parts(
            {
                "green": "not yet",
                "answer_now": {"open": 1, "first": [line]},
                "no_input": [line, new_line],
            },
            False,
            [],
            record,
        )
        self.assertEqual(shown["no_input"], [line, "api/b.go:7 API.get"])
        self.assertEqual(shown["answer_now"]["first"], ["api/a.go:19 API.post"])
        # Named short by a report, a question is not cut to a bare id when the
        # same reply names it again.
        record = plan_loop._plans(service)["p"]
        named = plan_loop._report_parts(
            {"green": "not yet", "plan": "p", "answer_now": {"first": [group]}},
            False,
            [],
            record,
        )
        for _ in range(3):
            again = plan_loop._lead(json.loads(json.dumps(named)), service)
            self.assertEqual(
                again["answer_now"]["first"],
                [
                    "s1: grouped: step e1 changes what it uses, to decide: a.go:3, b.go:4"
                ],
            )

    def test_a_group_question_named_short_keeps_what_it_asks(self):
        line = (
            "s9: exact: step e1 makes load guard the rows it loads: input from "
            "POST /a, POST /b and 3 more reaches A.get, B.list and 4 more, "
            "reading rows by notes.owner_id by it, without load: 2 place(s) to "
            "decide: a.py:3 a, b.go:9 b"
        )
        self.assertEqual(
            plan_loop._owed_short(line),
            "s9: reading rows by notes.owner_id by it, without load, "
            "to decide: a.py:3 a, b.go:9 b",
        )

    def test_a_question_cut_to_length_keeps_what_it_asks(self):
        line = (
            "s9: exact: step e1 makes load guard the rows it loads: input from "
            + ", ".join(f"POST /r{i}" for i in range(12))
            + " and 30 more reaches A.get, B.list and 4 more, reading rows by "
            "notes.owner_id by it, without load: 2 place(s) to decide: a.py:3 a, "
            "b.go:9 b"
        )
        cut = plan_loop._ask_line(line)
        self.assertLessEqual(len(cut), plan_loop._ASK_CHARS)
        self.assertTrue(cut.startswith("s9: exact: step e1 makes load"), cut)
        self.assertIn(
            " ... reading rows by notes.owner_id by it, without load, to decide: "
            "a.py:3 a, b.go:9 b",
            cut,
        )
        self.assertEqual(
            plan_loop._owed_short(cut),
            "s9: reading rows by notes.owner_id by it, without load, "
            "to decide: a.py:3 a, b.go:9 b",
        )

    def test_a_part_given_whole_is_told_from_its_new_lines(self):
        lines = [f"s{i}: pkg/a{i}.go:{i}" for i in range(10)]
        self.assertTrue(plan_loop.whole_part("open", lines))
        again = plan_loop._report_parts(
            {"open": lines[:9] + ["s99: pkg/z.go:1"]},
            False,
            ["open"],
            {"last_report": {}, "last_lines": {"open": lines}},
        )["open"]
        self.assertFalse(plan_loop.whole_part("open", again))
        # What one call changed is never the plan as it is now.
        self.assertFalse(plan_loop.whole_part("newly_reached", lines))

    def test_the_answer_names_members_a_removing_step_covers(self):
        # Members of code a step removes are covered by that step: it
        # changes them, so the answer names each with the step's line.
        # Code a step merely holds is left to the step's own line.
        exported = {
            "steps": [{"id": "e1", "op": "remove", "note": "drop the old store"}],
            "places": [
                {
                    "file": "store.go",
                    "line": 3,
                    "name": "Store",
                    "kind": "step",
                    "auto": "step",
                    "verdict": "change",
                    "decided": False,
                    "steps": ["e1"],
                },
                {
                    "file": "store.go",
                    "line": 9,
                    "name": "Store.Get",
                    "kind": "member",
                    "auto": None,
                    "verdict": "covered",
                    "decided": True,
                    "reason": "removed with it",
                    "steps": ["e1"],
                },
                {
                    "file": "store.go",
                    "line": 20,
                    "name": "helper",
                    "kind": "step",
                    "auto": "covered",
                    "verdict": "covered",
                    "decided": False,
                    "steps": ["e1"],
                },
            ],
        }
        answer = plan_loop.final_answer(exported)
        self.assertIn("`Store.Get` (9)", answer)
        self.assertIn("drop the old store", answer)
        self.assertNotIn("`helper`", answer)

    def test_the_final_answer_names_each_place_with_its_own_step(self):
        # Several steps reach the same places (the same query in two back
        # ends): each place is named with the step that targets it, a place
        # also given without a line is named once, and a step adding code no
        # place holds yet is listed with its own line.
        def place(file, line, name, step_ids, auto="step"):
            return {
                "file": file,
                "line": line,
                "name": name,
                "kind": "step" if line else "stated",
                "auto": auto,
                "verdict": "change",
                "decided": False,
                "steps": step_ids,
            }

        exported = {
            "intent": "Pin items",
            "steps": [
                {
                    "id": "e1",
                    "op": "modify",
                    "target": "A.Get",
                    "note": "select a.pinned",
                },
                {
                    "id": "e2",
                    "op": "modify",
                    "target": "B.Get",
                    "note": "select pinned",
                },
                {
                    "id": "e3",
                    "op": "add",
                    "kind": "migration",
                    "name": "0005_pinned.sql",
                    "note": "add the pinned column",
                },
            ],
            "places": [
                place("a.go", 10, "A.Get", ["e1"]),
                place("b.go", 20, "B.Get", ["e1", "e2"]),
                place("b.go", None, "B.Get", ["e1", "e2"]),
            ],
        }
        answer = plan_loop.final_answer(exported)
        self.assertIn("`A.Get` (10): select a.pinned", answer)
        self.assertIn("`B.Get` (20): select pinned", answer)
        self.assertNotIn("`B.Get`: ", answer)
        self.assertEqual(answer.count("select a.pinned"), 1, answer)
        self.assertIn("- add migration 0005_pinned.sql: add the pinned column", answer)

    def test_group_lines_write_the_folder_once(self):
        from deepthought.query import answer_format as fmt

        def row(file, line, name, statements):
            return {
                "place": fmt.Place(file=file, line=line, name=name, mechanism=""),
                "kind": "stated",
                "group": "s1" if statements == {"calls"} else "s2",
                "group_label": "step e1 ...",
                "statements": statements,
            }

        rows = [
            row("pkg/peer/p.go", 1, "Peer", {"peers"}),
            row("pkg/api/a.go", 3, "A", {"calls"}),
            row("pkg/api/b.go", 7, "B", {"calls"}),
        ]
        lines = plan_loop._stated_lines(rows)
        # What the change reaches comes before code that only shares a use.
        self.assertTrue(lines[0].startswith("s1:"))
        self.assertIn("a.go:3 A", lines[0])
        self.assertNotIn("pkg/api/a.go", lines[0])

    def test_a_short_path_in_two_folders_names_neither(self):
        from deepthought.query import answer_format as fmt

        def row(file):
            return {
                "place": fmt.Place(file=file, line=5, name="f", mechanism=""),
                "kind": "stated",
            }

        reached = {"a": row("x/index.ts"), "b": row("y/index.ts")}
        self.assertEqual(plan_loop._resolve("index.ts:5", reached, None), [])
        self.assertEqual(plan_loop._resolve("x/index.ts:5", reached, None), ["a"])
        self.assertIn(
            "x/index.ts, y/index.ts", plan_loop._not_found("index.ts:5", reached)
        )

    def test_later_reports_give_only_new_blind_spots(self):
        record = {}
        first = {f"a.ts:{i}": "named like the changed code" for i in range(10)}
        shown = plan_loop._report_parts({"blind_spots": first}, False, None, record)
        self.assertEqual(shown["blind_spots"], first)
        later = {**first, "b.ts:3": "named like the changed code"}
        shown = plan_loop._report_parts({"blind_spots": later}, False, None, record)
        self.assertIn("b.ts:3", json.dumps(shown["blind_spots"]))
        self.assertNotIn("a.ts:4", json.dumps(shown["blind_spots"]))

    def test_a_call_with_several_kinds_of_change_is_split_in_order(self):
        calls = plan_loop._one_change_each(
            {
                "plan": "p",
                "decide": ["a.py:3"],
                "reason": "r",
                "steps": [{"op": "add"}],
                "remove_step": ["e1"],
            }
        )
        self.assertEqual(
            [sorted(k for k in c if k != "plan") for c in calls],
            [["remove_step"], ["steps"], ["decide", "reason"]],
        )
        self.assertEqual(len(plan_loop._one_change_each({"steps": [1]})), 1)

    def test_tests_name_each_file_once(self):
        found = [
            "t/a_test.go::TestOne",
            "t/a_test.go::TestTwo",
            "t/b_test.go::TestX",
            "t/c.go::Y",
        ]
        self.assertEqual(
            plan_loop._tests_line(found),
            "t/a_test.go:: TestOne, TestTwo; t/b_test.go:: TestX ...",
        )

    def test_places_skipping_a_check_say_what_they_share_once(self):
        from deepthought.query import answer_format as fmt

        def exit_row(file, line, name, lead, way):
            return {
                "place": fmt.Place(file=file, line=line, name=name, mechanism=""),
                "kind": "exit",
                "lead": lead,
                "way": way,
                "why": f"{lead} and {way}",
            }

        lead = "reads Orders without Store.authorize"
        rows = [
            exit_row("a.py", 3, "export", lead, "answers GET /export with it"),
            exit_row("b.py", 9, "push", lead, "sends it to the queue"),
            exit_row(
                "c.py", 4, "dump", "reads Users without Store.authorize", "logs it"
            ),
        ]
        lines = plan_loop._exit_lines(rows)
        self.assertEqual(
            lines[0],
            "2 place(s) below reads Orders without Store.authorize (they skip "
            "the changed check) and send it out:",
        )
        self.assertEqual(
            lines[1],
            "a.py:3 export [skips the changed check]: answers GET /export with it",
        )
        self.assertNotIn("Orders", lines[2])
        # A place alone with what it reads keeps its whole reason.
        self.assertIn("reads Users without Store.authorize and logs it", lines[3])
        self.assertEqual(len(lines), 4)

    def test_a_place_says_what_it_does_with_its_calls(self):
        line = plan_loop._does_line(
            [
                ("repo::pkg::Store.canRead", "answer:stops", "used"),
                ("repo::pkg::Store.load", "failure:stops", "assigned"),
                ("repo::pkg::Store.kind", "answer", "used"),
                ("repo::pkg::render", None, "returned"),
                ("repo::pkg::log", None, "dropped"),
                ("repo::pkg::Store.canRead", "answer:stops", "used"),
            ]
        )
        # An error check says nothing about the place: nearly every call
        # that can fail has one.
        self.assertEqual(
            line,
            "does: checks Store.canRead before going on; branches on "
            "Store.kind; returns render",
        )
        self.assertIsNone(plan_loop._does_line([("repo::pkg::log", None, "dropped")]))

    def test_changes_give_each_reason_once_with_what_it_changes(self):
        from types import SimpleNamespace as P

        def row(file, name, steps):
            place = P(file=file, name=name, test=False, mechanism="")
            return {"place": place, "auto": True, "kind": "step", "steps": steps}

        move = {
            "note": "Move the transport to the new client",
            "op": "modify",
            "aspect": "behaviour",
        }
        reached = {
            "a1": row("a.go", "A", {"e1"}),
            "a2": row("a.go", "B", {"e1", "e2"}),
            "b1": row("b.go", "C", {"e2"}),
        }
        reached["c1"] = {**row("c.go", "D", set()), "auto": False, "kind": "retest"}
        decided = {"c1": {"verdict": "change", "reason": "D reads the new field"}}
        changes = plan_loop._change_list(reached, decided, {"e1": move, "e2": move})
        why = "Move the transport to the new client (modify behaviour)"
        # Two steps with the same words give one reason, written once, with
        # the files only: plan_places names each place with its step's id.
        # A decision's reason names its places.
        self.assertEqual(
            changes, {why: ["a.go, b.go"], "D reads the new field": ["c.go: D"]}
        )

    def test_a_report_lists_long_parts_when_asked(self):
        out = {
            "plan": "p",
            "summary": "s",
            "steps": ["e1: a", "e2: b"],
            "open": "1 place\na.go: A",
            "plan_places": "2 places\na.go: A\nb.go: B",
            "changes": ["a.go: A: why"],
            "contradicted": ["x"],
        }
        shown = plan_loop._report_parts(dict(out), False, None)
        for key in ("plan", "summary", "contradicted"):
            self.assertEqual(shown[key], out[key])
        for key in ("steps", "open", "changes", "plan_places"):
            self.assertNotIn(key, shown)
        self.assertIn(
            "steps (2 line(s)), open (2 line(s)), plan_places (3 line(s)), "
            "changes (1 line(s))",
            shown["more_parts"],
        )
        asked = plan_loop._report_parts(dict(out), False, ["open"])
        self.assertEqual(asked["open"], out["open"])
        self.assertIn("steps (2 line(s))", asked["more_parts"])
        self.assertEqual(plan_loop._report_parts(dict(out), True, None), out)

    def test_a_report_names_what_its_last_report_gave_unchanged(self):
        record = {}
        out = {"plan": "p", "group_questions": "1 place\na.go: A", "next": "n"}
        first = plan_loop._report_parts(dict(out), False, None, record)
        self.assertEqual(first["group_questions"], out["group_questions"])
        second = plan_loop._report_parts(dict(out), False, None, record)
        self.assertNotIn("group_questions", second)
        self.assertNotIn("next", second)
        self.assertEqual(second["plan"], "p")
        self.assertIn("group_questions (2 line(s))", second["same_as_last_report"])
        # A part that changed gives its count line and only its new lines:
        # the earlier ones are still in the conversation.
        moved = dict(out, group_questions="2 places\na.go: A\nb.go: B")
        third = plan_loop._report_parts(moved, False, None, record)
        lines = third["group_questions"].split("\n")
        self.assertEqual(lines[0], "2 places")
        self.assertIn("0 line(s) gone, 1 new", lines[1])
        self.assertEqual(lines[2:], ["b.go: B"])
        self.assertIn("next (1 line(s))", third["same_as_last_report"])
        # Mostly new: given whole.
        other = dict(out, group_questions="1 place\nc.go: C")
        fourth = plan_loop._report_parts(other, False, None, record)
        self.assertEqual(fourth["group_questions"], other["group_questions"])

    def test_a_part_asked_for_again_gives_its_new_lines(self):
        record = {}
        many = [f"f{i}.go: Name{i} [re-test] ({i})" for i in range(10)]
        out = {"plan": "p", "open": "10 places\n" + "\n".join(many)}
        first = plan_loop._report_parts(dict(out), False, ["open"], record)
        self.assertEqual(first["open"], out["open"])
        # Two places closed and one opened since: only the new line, and how
        # many earlier lines are gone.
        later = many[2:] + ["g.go: New [re-test] (3)"]
        moved = {"plan": "p", "open": "9 places\n" + "\n".join(later)}
        second = plan_loop._report_parts(dict(moved), False, ["open"], record)
        lines = second["open"].split("\n")
        self.assertEqual(lines[0], "9 places")
        self.assertIn("2 line(s) gone, 1 new", lines[1])
        self.assertEqual(lines[2:], ["g.go: New [re-test] (3)"])
        # full=true repeats nothing an earlier report gave: the unchanged
        # part is named, and a changed one gives only its new lines.
        again = plan_loop._report_parts(dict(moved), True, None, record)
        self.assertNotIn("open", again)
        self.assertIn("open (10 line(s))", again["same_as_last_report"])
        last = {"plan": "p", "open": "10 places\n" + "\n".join(later + ["h.go: H (4)"])}
        grown = plan_loop._report_parts(dict(last), True, None, record)
        self.assertIn("0 line(s) gone, 1 new", grown["open"])
        self.assertTrue(grown["open"].endswith("h.go: H (4)"))
        # With no earlier report, full=true gives every part whole.
        self.assertEqual(plan_loop._report_parts(dict(last), True, None, {}), last)

    def test_a_part_by_key_asked_again_gives_its_new_entries(self):
        record = {}
        changes = {
            f"reason {i}": [f"svc/f{i}.go: A{i}, B{i}", f"svc/g{i}.go: C{i}"]
            for i in range(6)
        }
        out = {"plan": "p", "changes": changes}
        first = plan_loop._report_parts(dict(out), False, ["changes"], record)
        self.assertEqual(first["changes"], changes)
        grown = {**changes, "reason 0": changes["reason 0"] + ["svc/h.go: H"]}
        del grown["reason 5"]
        second = plan_loop._report_parts(
            {"plan": "p", "changes": grown}, False, ["changes"], record
        )["changes"]
        self.assertIn("2 entr(ies) gone, 1 new", second["since_last_given"])
        self.assertEqual(second["reason 0"], ["svc/h.go: H"])
        self.assertEqual(set(second), {"since_last_given", "reason 0"})

    def test_several_steps_go_in_one_call(self):
        from deepthought.apps.mcp_server import plan_steps

        steps = plan_steps(
            "modify",
            ["a.go"],
            ["b.go"],
            [
                {"op": "remove", "target": "c.go:3"},
                {"target": "d.go", "parts": ["F"], "note": "own note"},
                {"op": "replace", "target": "e.go", "replacement": "f.go"},
            ],
            aspect="behaviour",
            note="shared note",
        )
        self.assertEqual(
            steps,
            [
                {
                    "op": "modify",
                    "target": "a.go",
                    "aspect": "behaviour",
                    "note": "shared note",
                },
                {
                    "op": "modify",
                    "target": "b.go",
                    "aspect": "behaviour",
                    "note": "shared note",
                },
                {"op": "remove", "target": "c.go:3"},
                {"op": "modify", "target": "d.go", "parts": ["F"], "note": "own note"},
                {"op": "replace", "target": "e.go", "to": "f.go"},
            ],
        )
        self.assertIsNone(plan_steps(None, [], None, None))
        # A single step rewording an earlier one keeps what it replaces.
        self.assertEqual(
            plan_steps("add", [], None, None, kind="column", name="t.c", replaces="e2"),
            [{"op": "add", "kind": "column", "name": "t.c", "replaces": "e2"}],
        )
        # Beside ``steps``, it is said of the steps.
        self.assertEqual(
            plan_steps(
                None, [], None, [{"op": "remove", "target": "a.go"}], replaces=["e1"]
            ),
            [{"op": "remove", "target": "a.go", "replaces": ["e1"]}],
        )
        with self.assertRaises(ValueError):
            plan_steps(None, [], None, [{"target": "x.go"}])
        with self.assertRaises(ValueError):
            plan_steps(None, ["x.go"], None, None)

    def test_step_headers_reach_the_planner(self):
        # The headers a step gives are what the engine decides its shape
        # from: they pass through as given, on a call and in steps.
        from deepthought.apps.mcp_server import plan_steps

        steps = plan_steps(
            "change_behaviour",
            ["a.go:3"],
            None,
            [
                {
                    "op": "change_behaviour",
                    "target": "b.ts",
                    "parts": ["load"],
                    "signatures": {"load": "function load(id: number): number"},
                },
                {
                    "target": "c.py:1",
                    "signature": "def load(key):",
                    "uses": ["Audit.log"],
                    "callers": {"load": "beside"},
                    "without": "reads every key",
                    "replaces": ["e3"],
                },
            ],
            signature="func Load(id int) int",
            uses=[],
            callers="change",
            reason="every caller passes it",
        )
        self.assertEqual(steps[0]["signature"], "func Load(id int) int")
        # uses [] (nothing new) is an answer, kept apart from no answer.
        self.assertEqual(steps[0]["uses"], [])
        self.assertEqual(steps[0]["callers"], "change")
        self.assertEqual(steps[0]["reason"], "every caller passes it")
        self.assertNotIn("uses", steps[1])
        self.assertEqual(steps[2]["uses"], ["Audit.log"])
        self.assertEqual(steps[2]["callers"], {"load": "beside"})
        self.assertEqual(
            steps[1]["signatures"], {"load": "function load(id: number): number"}
        )
        self.assertEqual(steps[2]["signature"], "def load(key):")
        # What its code does without a new input, and the steps it rewords.
        self.assertEqual(steps[2]["without"], "reads every key")
        self.assertEqual(steps[2]["replaces"], ["e3"])

    def test_decisions_in_one_call_are_grouped_by_reason(self):
        import asyncio
        from unittest import mock

        calls = []

        async def one(service, *, plan, decide, reason, verdict, author):
            calls.append((tuple(decide), verdict, reason))
            return {
                "plan": plan,
                "says": f"{len(decide)} place(s) decided",
                "commit": f"c{len(calls)}",
            }

        def run(decide, reason=None):
            with mock.patch.object(plan_loop, "edit_plan", one):
                return asyncio.run(
                    plan_loop._decide_each(
                        None,
                        "p",
                        decide,
                        reason=reason,
                        author="agent",
                    )
                )

        answer = run(
            [
                {"place": "a", "reason": "same"},
                {"place": "b", "reason": "same"},
                {"place": "c", "reason": "own"},
                "d",
            ],
            reason="call reason",
        )
        self.assertEqual(
            calls,
            [
                (("a", "b"), "said", "same"),
                (("c",), "said", "own"),
                (("d",), "said", "call reason"),
            ],
        )
        self.assertEqual(answer["commits"], ["c1", "c2", "c3"])
        self.assertNotIn("same_reason", answer)
        # A reason repeated word for word by several items: the answer says
        # it can be given once.
        answer = run([{"place": x, "reason": "same"} for x in ("a", "b", "c")])
        self.assertIn("3 items repeated 1 reason(s)", answer["same_reason"])
        # One reason for several places is one decision.
        calls.clear()
        run([{"places": ["a", "b"], "reason": "same"}])
        self.assertEqual(calls, [(("a", "b"), "said", "same")])


class PackageEvidenceTests(unittest.TestCase):
    """What outside packages a place uses, as each listing shows it."""

    def row(self, file, name, packages, kind="retest", inside=None):
        from deepthought.query import answer_format as fmt

        return {
            "place": fmt.Place(file=file, line=3, name=name, mechanism="calls f"),
            "kind": kind,
            "steps": {"e1"},
            "auto": "covered" if inside else None,
            "node": file + name,
            "packages": packages,
            **({"inside": inside} if inside else {}),
        }

    def test_places_and_areas_name_the_packages_they_use(self):
        grpc = {"google.golang.org/grpc": ["status", "status.Errorf", "codes.Internal"]}
        rows = [
            self.row("svc/a.go", "A", grpc),
            self.row("svc/b.go", "B", grpc),
            self.row("svc/c.go", "C", {}),
        ]
        self.assertIn("uses google.golang.org/grpc", plan_loop._evidence(rows[0]))
        for r in rows:
            r["shared"] = r["packages"]
        area = plan_loop._areas(rows)[0]
        self.assertIn(
            "library calls shared with the planned code: google.golang.org/grpc "
            "in 2 place(s): status.Errorf, codes.Internal",
            area,
        )
        held = plan_loop._held(
            {"x": self.row("svc/a.go", "A", grpc, kind="step", inside=["e1"])},
            ["e1"],
        )
        self.assertEqual(
            held,
            [
                "e1 holds 1 declaration(s): svc/a.go: A:3 (uses "
                "google.golang.org/grpc (status.Errorf, codes.Internal))"
            ],
        )

    def test_a_place_shows_the_line_where_it_uses_the_change(self):
        code = "def total(order):\n    price   = compute(order)\n    return price\n"
        self.assertEqual(
            plan_loop._code_line(code, 10, [11]), "L11: price = compute(order)"
        )
        # Lines outside the declaration or blank give nothing.
        self.assertIsNone(plan_loop._code_line(code, 10, [40]))
        self.assertIsNone(plan_loop._code_line(None, 10, [11]))
        long = "x = " + "a" * 300
        self.assertEqual(len(plan_loop._code_line(long, 1, [1])), 4 + 120)
        row = self.row("svc/a.py", "total", {})
        row["code_line"] = "L11: price = compute(order)"
        self.assertEqual(
            plan_loop._evidence(row),
            "svc/a.py:3 total [re-test]: calls f | L11: price = compute(order)",
        )

    def test_places_show_only_packages_the_planned_code_uses(self):
        grpc = {"google.golang.org/grpc": ["status.Errorf"]}
        jest = {"@types/jest": ["jest.describe"]}
        reached = {
            "s": self.row("svc/server.go", "Serve", grpc, kind="step"),
            "a": self.row("svc/a.go", "A", {**grpc, **jest}),
            "b": self.row("svc/b_test.ts", "B", jest),
        }
        plan = {"packages": {r["node"]: r["packages"] for r in reached.values()}}
        import asyncio

        asyncio.run(plan_loop._packages(plan, reached))
        self.assertEqual(reached["a"]["shared"], grpc)
        self.assertEqual(reached["b"]["shared"], {})
        self.assertNotIn("@types/jest", plan_loop._evidence(reached["a"]))
        self.assertIn("google.golang.org/grpc", plan_loop._evidence(reached["a"]))
        # Planned code still lists everything it uses.
        self.assertIn("google.golang.org/grpc", plan_loop._evidence(reached["s"]))

    def test_a_large_step_names_every_declaration_by_package(self):
        grpc = {"google.golang.org/grpc": ["status.Errorf"]}
        log = {"github.com/rs/zerolog": ["zerolog.Logger"]}
        reached = {}
        count = plan_loop._HELD_SHOWN + 30
        for i in range(count):
            used = grpc if i % 3 == 0 else log if i % 3 == 1 else {}
            if i == 1:
                used = {**grpc, **log}
            reached[str(i)] = self.row(
                "svc/big.go", f"F{i}", used, kind="step", inside=["e1"]
            )
        [text] = plan_loop._held(reached, ["e1"])
        self.assertTrue(text.startswith(f"e1 holds {count} declaration(s): "), text)
        self.assertIn(
            "use google.golang.org/grpc (status.Errorf): svc/big.go: F0:3, F1:3, F3:3",
            text,
        )
        self.assertIn(
            "use github.com/rs/zerolog (zerolog.Logger): svc/big.go: F1:3, F4:3", text
        )
        self.assertIn("use no outside package: svc/big.go: F2:3", text)
        # The last declaration is still named, nothing is cut.
        self.assertIn(f"F{count - 1}:3", text)
        self.assertNotIn("more", text)

    def test_with_nothing_blocking_the_hint_points_at_the_few_questions(self):
        rows = [self.row(f"pkg/a{i:02}/f.go", "F", {}) for i in range(12)]
        hint = plan_loop._next(rows, [])
        self.assertIn("Nothing keeps the plan from green", hint)
        self.assertIn("answer_now.also", hint)
        self.assertNotIn("pkg/a00", hint)

    def test_a_package_used_all_over_the_reach_is_not_evidence(self):
        import asyncio

        grpc = {"google.golang.org/grpc": ["status.Errorf"]}
        log = {"github.com/rs/zerolog": ["zerolog.Logger"]}
        reached = {
            "s": self.row("svc/server.go", "Serve", {**grpc, **log}, kind="step")
        }
        for i in range(20):
            reached[f"l{i}"] = self.row(f"pkg/a{i:02}/f.go", "F", log)
        reached["g"] = self.row("pkg/a00/h.go", "H", {**grpc, **log})
        plan = {"packages": {r["node"]: r["packages"] for r in reached.values()}}
        asyncio.run(plan_loop._packages(plan, reached))
        # The logger is used in every area: background. gRPC is used in one.
        self.assertEqual(reached["g"]["shared"], grpc)
        self.assertEqual(reached["l3"]["shared"], {})


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(
    READY and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j and the python extra",
)
class PlanDocumentTests(unittest.IsolatedAsyncioTestCase):
    """Decision documents: kept in the graph with the plan, stale when their
    code changes, exported as a design document."""

    asyncSetUp = PlanLoopTests.asyncSetUp
    remove = PlanLoopTests.remove
    write = PlanLoopTests.write
    plan_nodes = PlanLoopTests.plan_nodes
    open = PlanLoopTests.open
    snapshot_of = PlanLoopTests.snapshot_of

    async def test_a_document_follows_renamed_code_and_flags_removed_code(self):
        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": BREAK,
                }
            ],
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            document={"title": "use passes the flag on", "about": [names["use"]]},
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            document={"title": "top stays as it is", "about": [names["top"]]},
        )
        repo = (await plan_loop.export_plan(self.service, plan))["repo"]
        # use() renamed and moved to another module with the same code;
        # top() removed.
        renamed = dict(SOURCES)
        renamed["app.py"] = "from tools import use_helper\n\nuse_helper()\n"
        renamed["tools.py"] = (
            "from base import helper\n\n\ndef use_helper():\n    return helper()\n"
        )
        later = await self.snapshot_of(repo, renamed)
        checked = await plan_loop.check_plan(self.service, plan, snapshot_id=later)
        stale = checked.get("stale_documents") or []
        self.assertEqual(len(stale), 1, checked)
        self.assertTrue(stale[0].startswith("d2: top"), stale)
        self.assertIn("is gone from the code", stale[0])
        rows = await self.plan_nodes(
            plan,
            "MATCH (d:Decision {layer_id: $plan, decision_id: 'd1'})"
            "-[:ABOUT]->(n) RETURN DISTINCT n.name AS name",
        )
        self.assertEqual([r["name"] for r in rows], ["use_helper"], rows)

    async def test_a_document_is_linked_flagged_stale_and_exported(self):
        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_signature",
                    "target": names["helper"],
                    "callers": "change",
                    "reason": BREAK,
                }
            ],
        )
        step = (await plan_loop.export_plan(self.service, plan))["steps"][0]["id"]
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            document={
                "title": "helper takes a flag",
                "rationale": "callers need to choose the result",
                "constraints": ["no caller changes behaviour by default"],
                "acceptance": ["every caller passes the flag"],
                "about": [names["helper"], "app.py", "brand_new_thing"],
                "steps": [step],
            },
        )
        self.assertIn("Document d1 recorded", answer["says"], answer)
        self.assertEqual(len(answer["about_not_in_code"]), 1, answer)
        self.assertNotIn("document_stale", answer)
        rows = await self.plan_nodes(
            plan,
            "MATCH (d:Decision {layer_id: $plan}) "
            "OPTIONAL MATCH (d)-[:ABOUT]->(n) "
            "RETURN d.title AS title, collect(DISTINCT coalesce(n.name, n.path)) "
            "AS about, d.steps AS steps, d.stale AS stale",
        )
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["title"], "helper takes a flag")
        self.assertEqual(sorted(rows[0]["about"]), ["app.py", "helper"])
        self.assertEqual(rows[0]["steps"], [step])
        self.assertFalse(rows[0]["stale"])
        checked = await plan_loop.check_plan(self.service, plan)
        self.assertNotIn("stale_documents", checked)

        # A revision changes only the fields given and is a new version.
        await plan_loop.edit_plan(
            self.service, plan=plan, document={"id": "d1", "status": "accepted"}
        )
        doc = (await plan_loop.export_plan(self.service, plan))["documents"][0]
        self.assertEqual((doc["status"], doc["version"]), ("accepted", 2))
        self.assertEqual(doc["rationale"], "callers need to choose the result")
        with self.assertRaisesRegex(ValueError, "no document"):
            await plan_loop.edit_plan(
                self.service, plan=plan, document={"id": "d9", "status": "accepted"}
            )
        with self.assertRaisesRegex(ValueError, "no step"):
            await plan_loop.edit_plan(
                self.service, plan=plan, document={"title": "x", "steps": ["e99"]}
            )

        # Indexed again with helper only moved down the file: nothing is
        # stale.
        repo = (await plan_loop.export_plan(self.service, plan))["repo"]
        moved = dict(SOURCES)
        moved["base.py"] = "# moved down\n\n" + moved["base.py"]
        same = await self.snapshot_of(repo, moved)
        checked = await plan_loop.check_plan(self.service, plan, snapshot_id=same)
        self.assertNotIn("stale_documents", checked)

        # Indexed again after helper changed: the document is stale, and only
        # helper is named.
        changed = dict(SOURCES)
        changed["base.py"] = changed["base.py"].replace(
            "def helper():\n    return 1\n",
            "def helper():\n    return len(str(Base()))\n",
        )
        newer = await self.snapshot_of(repo, changed)
        checked = await plan_loop.check_plan(self.service, plan, snapshot_id=newer)
        self.assertEqual(len(checked["stale_documents"]), 1, checked)
        self.assertIn("helper", checked["stale_documents"][0])
        self.assertIn("changed since the decision", checked["stale_documents"][0])
        self.assertNotIn("app.py", checked["stale_documents"][0])
        # Not repeated by the next check.
        again = await plan_loop.check_plan(self.service, plan)
        self.assertNotIn("stale_documents", again)

        markdown = await plan_loop.export_markdown(self.service, plan)
        self.assertIn("### d1: helper takes a flag", markdown)
        self.assertIn("**Stale.**", markdown)
        self.assertIn("- every caller passes the flag", markdown)
        self.assertIn("## History", markdown)

        # Reverting the revision brings back version 1.
        log = await plan_loop.log_plan(self.service, plan)
        revision = [c for c in log if c["message"].startswith("revise d1")][0]
        await plan_loop.edit_plan(self.service, plan=plan, revert=revision["commit_id"])
        doc = (await plan_loop.export_plan(self.service, plan))["documents"][0]
        self.assertEqual((doc["status"], doc["version"]), ("proposed", 1))

        # After the merge the decision stays on main as history.
        await plan_loop.merge_plan(self.service, plan, "reviewer")
        rows = await self.plan_nodes(
            plan,
            "MATCH (d:Decision {layer_id: $plan + '@main'}) RETURN d.title AS title",
        )
        self.assertEqual(rows, [{"title": "helper takes a flag"}])


class ImpactGroupListingTests(unittest.TestCase):
    """Re-test places listed and decided by impact group."""

    def row(self, file, name, group=None, use=None, line=3):
        from deepthought.query import answer_format as fmt

        return {
            "place": fmt.Place(file=file, line=line, name=name, mechanism="calls f"),
            "kind": "retest",
            "steps": {"e1"},
            "auto": None,
            "node": file + name,
            **({"group": group, "group_label": "code places in api"} if group else {}),
            **({"use": use} if use else {}),
        }

    def test_grouped_places_list_by_group_and_the_rest_by_area(self):
        rows = [
            self.row("api/a.go", "A", "g00000001", "returned"),
            self.row("api/a.go", "A2", "g00000001", "returned", line=9),
            self.row("web/b.ts", "B", "g00000001", "ignored"),
            self.row("lib/c.py", "C"),
        ]
        lines = plan_loop._group_lines(rows[:3]) + plan_loop._areas(rows[3:])
        self.assertTrue(lines[0].startswith("g00000001: code places in api: 3 "))
        self.assertIn("results ignored, returned", lines[0])
        # The examples differ by file and by use first.
        self.assertIn("api/a.go:3 A", lines[0])
        self.assertIn("web/b.ts:3 B", lines[0])
        self.assertTrue(lines[1].startswith("lib: 1 re-test place(s)"), lines)

    def test_every_direct_user_of_a_step_is_named(self):
        rows = [
            {**self.row(f"web/{i}.ts", f"use{i}", "g00000001"), "group_depth": 1}
            for i in range(5)
        ] + [
            {**self.row("web/far.ts", "far", "g00000001"), "group_depth": 2},
        ]
        (line,) = plan_loop._group_lines(rows)
        named = line.split("; every direct user: ")[1]
        self.assertEqual(named.count(" use"), 5)
        self.assertNotIn("far", named)
        # Examples that already show every direct user add nothing.
        (few,) = plan_loop._group_lines(rows[:2])
        self.assertNotIn("every direct user", few)

    def test_a_group_id_decides_its_open_places(self):
        rows = {
            "api/a.go:3": self.row("api/a.go", "A", "g00000001"),
            "web/b.ts:3": self.row("web/b.ts", "B", "g00000001"),
            "lib/c.py:3": self.row("lib/c.py", "C", "g00000002"),
        }
        hit = plan_loop._resolve("g00000001", rows, set(rows))
        self.assertEqual(sorted(hit), ["api/a.go:3", "web/b.ts:3"])
        self.assertEqual(
            plan_loop._resolve("g00000001", rows, {"web/b.ts:3"}), ["web/b.ts:3"]
        )

    def test_at_most_eight_questions_blocking_ones_first(self):
        from deepthought.query import answer_format as fmt

        def row(file, kind):
            return {
                "place": fmt.Place(file=file, line=3, name="F", mechanism="calls f"),
                "kind": kind,
                "steps": {"e1"},
                "auto": None,
                "node": file,
            }

        rows = {f"m{i}.go:3": row(f"m{i}.go", "forced") for i in range(3)}
        rows |= {f"s{i:02}.go:3": row(f"s{i:02}.go", "sibling") for i in range(10)}
        now = plan_loop._answer_now(rows, {})
        self.assertEqual(now["open"], 3)
        self.assertEqual(len(now["first"]), 3)
        self.assertTrue(all("must change" in line for line in now["first"]))
        # The rest of the eight are questions that do not keep it from
        # green; the places beyond them are counted, not asked.
        self.assertEqual(len(now["also"]), 5)
        self.assertEqual(now["look_here"], 5)
        self.assertIn("5 other open place(s)", now["how"])
        # With every question answered, nothing is asked.
        decided = {a: {"verdict": "change"} for a in rows}
        self.assertIsNone(plan_loop._answer_now(rows, decided))


class ReportOpenGroupsTests(unittest.TestCase):
    def test_every_open_group_is_listed_on_request(self):
        rows = [
            ImpactGroupListingTests.row(None, f"svc/{i}.go", "F", f"g{i:08d}")
            for i in range(45)
        ]
        lines = plan_loop._group_lines(rows, cap=None)
        self.assertEqual(len(lines), 45)
        self.assertEqual(len(plan_loop._group_lines(rows)), 41)
        self.assertIn("open_groups", plan_loop._REPORT_ON_REQUEST)


# Code other files use: ``pick`` is a seam, ``_norm`` is not.
SHARED = {
    "lib.py": "def _norm(items):\n"
    "    return list(items)\n"
    "\n"
    "def pick(items, limit):\n"
    "    return _norm(items)[:limit]\n",
    "app.py": "from lib import pick\n"
    "\n"
    "def page(rows):\n"
    "    return pick(rows, 10)\n"
    "\n"
    "def outer(rows, n):\n"
    "    return pick(rows, n)\n"
    "\n"
    "def top():\n"
    "    return outer([], 3)\n",
}


@unittest.skipUnless(
    READY and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j and the python extra",
)
class StatementTests(unittest.IsolatedAsyncioTestCase):
    """A step says what exactly changes where code is shared, and the plan
    is green once every place its statements reach is decided."""

    asyncSetUp = test_plan_check.PlanCheckTests.asyncSetUp
    remove = test_plan_check.PlanCheckTests.remove
    write = test_plan_check.PlanCheckTests.write
    plan_nodes = PlanLoopTests.plan_nodes

    async def open(self):
        repo, snapshot, names = await self.write(SHARED)
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Cap how many items a page shows",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        return plan, names

    async def step(self, plan, names, **fields):
        return await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": names["pick"],
                    "signature": "def pick(items, limit)",
                    "uses": [],
                    **fields,
                }
            ],
        )

    async def test_a_reader_s_change_asks_about_readers_returning_the_same(self):
        # A step changes how one reader loads notes (to make it faster).
        # Another reads the same table and hands back the same type: the
        # same job, asked about. A writer of the table and a reader
        # returning something else are not.
        repo, snapshot, names = await self.write(
            {
                "pyproject.toml": '[project]\nname = "shop"\n',
                "db/schema.sql": "CREATE TABLE notes (id int, body text);\n",
                "app/store.py": "import sqlite3\n"
                "from dataclasses import dataclass\n"
                "\n"
                "@dataclass\n"
                "class Note:\n"
                "    id: int\n"
                "    body: str\n"
                "\n"
                "def conn():\n"
                '    return sqlite3.connect("shop.db")\n'
                "\n"
                "def list_notes() -> list[Note]:\n"
                '    rows = conn().execute("SELECT id, body FROM notes").fetchall()\n'
                "    return [Note(*r) for r in rows]\n"
                "\n"
                "def recent_notes() -> list[Note]:\n"
                '    rows = conn().execute("SELECT id, body FROM notes ORDER BY id DESC").fetchall()\n'
                "    return [Note(*r) for r in rows]\n"
                "\n"
                "def count_notes() -> int:\n"
                '    return conn().execute("SELECT count(*) FROM notes").fetchone()[0]\n'
                "\n"
                "def add_note(body: str) -> Note:\n"
                '    conn().execute("INSERT INTO notes (body) VALUES (?)", (body,))\n'
                "    return Note(0, body)\n",
            },
            contracts=True,
            data=True,
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Make listing notes faster",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        first = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["list_notes"]}],
        )
        text = await plan_loop.round_text(self.service, plan, first)
        same = text.split("SAME JOB ELSEWHERE?", 1)[1].split("\n\n", 1)[0]
        self.assertIn("recent_notes", same)
        self.assertIn("also reads notes and returns a list of Note, like list_notes", same)
        self.assertNotIn("add_note", same)
        self.assertNotIn("count_notes", same)

    async def test_query_text_reading_the_same_tables_is_the_same_job(self):
        # A step changes how one reader runs a query kept in a constant.
        # Another constant elsewhere reads the same tables, and a reader
        # returning one item uses a third: both are asked about, the
        # reader said to return one where the step's returns a list.
        repo, snapshot, names = await self.write(
            {
                "pyproject.toml": '[project]\nname = "qc"\n',
                "db/schema.sql": "CREATE TABLE notes (id int, body text, owner int);\n"
                "CREATE TABLE users (id int, name text);\n",
                "app/queries.py": 'LIST_NOTES = "SELECT n.id, n.body, u.name FROM notes n '
                'JOIN users u ON u.id = n.owner"\n'
                'ONE_NOTE = "SELECT n.id, n.body, u.name FROM notes n '
                'JOIN users u ON u.id = n.owner WHERE n.id = ?"\n',
                "app/report.py": 'RECENT = "SELECT n.id, n.body, u.name FROM notes n '
                'JOIN users u ON u.id = n.owner ORDER BY n.id DESC"\n',
                "app/store.py": "import sqlite3\n"
                "from dataclasses import dataclass\n"
                "from app.queries import LIST_NOTES, ONE_NOTE\n"
                "\n"
                "@dataclass\n"
                "class Note:\n"
                "    id: int\n"
                "    body: str\n"
                "    owner: str\n"
                "\n"
                "def conn():\n"
                '    return sqlite3.connect("qc.db")\n'
                "\n"
                "def list_notes() -> list[Note]:\n"
                "    return [Note(*r) for r in conn().execute(LIST_NOTES).fetchall()]\n"
                "\n"
                "def get_note(note_id: int) -> Note:\n"
                "    return Note(*conn().execute(ONE_NOTE, (note_id,)).fetchone())\n",
            },
            contracts=True,
            data=True,
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Make listing notes faster",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        first = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["list_notes"]}],
        )
        text = await plan_loop.round_text(self.service, plan, first)
        same = text.split("SAME JOB ELSEWHERE?", 1)[1].split("\n\n", 1)[0]
        self.assertIn("RECENT", same)
        self.assertIn("query text that also reads notes, users", same)
        self.assertIn("returns one Note; list_notes returns a list", same)
        self.assertNotIn("LIST_NOTES", same)
        self.assertNotIn("ONE_NOTE", same)

    async def test_a_new_rule_raises_the_checks_deciding_with_its_data(self):
        # A step adds a rule about when a stored password may be used.
        # The code already deciding with that password (a check whose
        # callers branch on it) is asked about; code only storing it is not.
        repo, snapshot, _ = await self.write(
            {
                "pyproject.toml": '[project]\nname = "auth"\n',
                "app/users.py": "from dataclasses import dataclass\n"
                "\n"
                "@dataclass\n"
                "class User:\n"
                "    name: str\n"
                "    password: str\n"
                "\n"
                "    def check_password(self, given: str) -> bool:\n"
                "        return self.password == given\n"
                "\n"
                "def save(user: User, store: dict) -> None:\n"
                "    store[user.name] = user.password\n",
                "app/login.py": "from app.users import User\n"
                "\n"
                "def login(user: User, given: str) -> str:\n"
                "    if not user.check_password(given):\n"
                '        raise PermissionError("no")\n'
                "    return user.name\n",
            },
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Old passwords stop working until reset",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        first = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "add",
                    "kind": "method",
                    "name": "User.password_expired",
                    "uses": ["User.password"],
                }
            ],
        )
        text = await plan_loop.round_text(self.service, plan, first)
        same = text.split("SAME JOB ELSEWHERE?", 1)[1].split("\n\n", 1)[0]
        self.assertIn("User.check_password", same)
        self.assertIn("also decides with User.password", same)
        self.assertIn("like the rule e1 adds", same)
        self.assertNotIn("save", same)
        # A test using the same code adds no rule of its own.
        tested = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "add",
                    "kind": "test",
                    "name": "test_expired",
                    "target": "tests/test_users.py",
                    "uses": ["User.password"],
                }
            ],
        )
        text = await plan_loop.round_text(self.service, plan, tested)
        self.assertNotIn("like the rule e2 adds", text)

    async def test_code_doing_the_same_work_is_a_place_to_decide(self):
        repo, snapshot, names = await self.write(
            {
                "lib.py": "def load(q):\n    return [q]\n\n"
                "def render(rows):\n    return list(rows)\n\n"
                "def trim(rows):\n    return rows[:3]\n\n"
                "def wrap(rows):\n    return {'rows': rows}\n",
                "events.py": "from lib import load, render\n\n"
                "def list_events(q):\n    return render(load(q))\n",
                "hashes.py": "from lib import load, render, trim, wrap\n\n"
                "def list_hashes(q):\n    return wrap(trim(render(load(q))))\n",
                "extra.py": "from lib import trim, wrap\n\n"
                "def tidy(q):\n    return wrap(trim(q))\n",
                "other.py": "from lib import render\n\n"
                "def show(rows):\n    return render(rows)\n",
            }
        )
        opened = await plan_loop.edit_plan(
            self.service, intent="Cap pages", repo_url=repo, snapshot_id=snapshot
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        edited = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": names["list_events"],
                    "signature": "def list_events(q)",
                    "uses": [],
                }
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        # The edit already said where the plan stands.
        self.assertEqual(edited["green"], report["green"])
        # Nothing links list_hashes to the change, but it does the same
        # work: whether the same change belongs there is open, an optional
        # question that does not keep the plan from green.
        same = report["same_work"]
        self.assertEqual(len(same), 1, same)
        self.assertIn("list_hashes", same[0])
        self.assertIn("passes its own input to load", same[0])
        self.assertIn("doing the same work", report["optional"])
        self.assertNotIn("doing the same work", report["green"])
        anchor = same[0].split(" ", 1)[0]
        decided = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=[anchor],
            reason="lists hashes, which have no pages",
        )
        self.assertEqual(decided["green"], "yes", decided)
        report = await plan_loop.check_plan(self.service, plan, report=True, full=True)
        self.assertNotIn("same_work", report, report)
        # A step repeating the change on that place does not open the
        # places doing the same work as it (tidy shares trim and wrap with
        # list_hashes only).
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": names["list_hashes"],
                    "signature": "def list_hashes(q)",
                    "uses": [],
                }
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertNotIn("same_work", report, report.get("same_work"))

    async def test_the_graph_lists_who_uses_the_shared_code_a_step_changes(self):
        plan, names = await self.open()
        answer = await self.step(plan, names)
        self.assertNotIn("not_added", answer, answer)
        exported = await plan_loop.export_plan(self.service, plan)
        stated = {p["name"] for p in exported["places"] if p.get("kind") == "stated"}
        # page and outer only return what pick gives: page is where the
        # answer leaves (nothing calls it), outer hands it on to top.
        self.assertEqual(stated, {"page", "top"}, stated)
        report = await plan_loop.check_plan(self.service, plan, report=True, full=True)
        # They are listed to check, whatever is decided: no decision is owed.
        self.assertEqual(report["green"], "yes", report["green"])
        self.assertIn("Uses what the change changes", report["final_answer"])
        # Code only its own file uses reaches no one new.
        private = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["_norm"]}],
        )
        self.assertNotIn("not_added", private, private)
        exported = await plan_loop.export_plan(self.service, plan)
        again = {p["name"] for p in exported["places"] if p.get("kind") == "stated"}
        self.assertEqual(again, {"page", "top"}, again)

    async def test_a_plan_opens_with_a_picture_and_asks_about_the_same_job(self):
        # The goal is about a field: the first reply shows who writes and
        # who reads it. A step on one writer asks about the other writer
        # (the same job, no step yet), not about the reader.
        repo, snapshot, names = await self.write(
            {
                "order.py": "class Order:\n"
                "    def __init__(self):\n"
                "        self.status = 'new'\n",
                "pay.py": "from order import Order\n"
                "\n"
                "def mark_paid(o: Order):\n"
                "    o.status = 'paid'\n",
                "refund.py": "from order import Order\n"
                "\n"
                "def mark_refunded(o: Order):\n"
                "    o.status = 'refunded'\n",
                "view.py": "from order import Order\n"
                "\n"
                "def show(o: Order):\n"
                "    return o.status\n",
            }
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Paid orders get a new status",
            repo_url=repo,
            snapshot_id=snapshot,
            about=["Order.status"],
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        picture = "\n".join(opened["picture"])
        written = picture.split("written by")[1].split("read by")[0]
        self.assertIn("mark_paid", written, picture)
        # A name the graph lacks says what it holds near it.
        near = await plan_loop.edit_plan(
            self.service,
            intent="x",
            repo_url=repo,
            snapshot_id=snapshot,
            about=["Ord"],
        )
        self.addAsyncCleanup(
            self.plan_nodes,
            near["plan"],
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        self.assertIn("near it: Order", "\n".join(near["picture"]))
        self.assertIn("mark_refunded", written, picture)
        self.assertIn("show", picture.split("read by")[1], picture)
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["mark_paid"]}],
        )
        text = await plan_loop.round_text(self.service, plan, {}, whole=True)
        same = text.split("SAME JOB ELSEWHERE?")[1].split("\n\n")[0]
        self.assertIn("mark_refunded", same, text)
        self.assertNotIn("show", same, text)
        # Nothing calls both: the agent's words are recorded with the
        # graph's fact beside them.
        said = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=["refund.py:3"],
            reason="handled",
        )
        self.assertIn("handled", said["recorded"][0], said)
        # Answered, it leaves the pile.
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=["refund.py:3"],
            reason="a refund keeps its own status",
        )
        text = await plan_loop.round_text(self.service, plan, {}, whole=True)
        self.assertNotIn("SAME JOB ELSEWHERE?", text, text)
        self.assertIn("DECIDED", text, text)
        # A DECIDE line is answered by the name it prints.
        with mock.patch.object(
            plan_loop,
            "_boundary_names",
            mock.AsyncMock(return_value={"orders": ["orders"]}),
        ):
            answer = await plan_loop.edit_plan(
                self.service,
                plan=plan,
                decide=["orders"],
                reason="the table keeps its columns",
            )
        self.assertEqual(
            answer.get("recorded"), ["orders: the table keeps its columns"]
        )
        self.assertNotIn("not_found", answer, answer)

    async def test_the_graph_starts_from_code_on_the_same_seam(self):
        # Two functions in different files write the same field and nothing
        # calls one from the other: a step on one reaches the other because
        # they share the data, not because the agent named it.
        repo, snapshot, names = await self.write(
            {
                "order.py": "class Order:\n"
                "    def __init__(self):\n"
                "        self.status = 'new'\n",
                "pay.py": "from order import Order\n"
                "\n"
                "def mark_paid(o: Order):\n"
                "    o.status = 'paid'\n",
                "refund.py": "from order import Order\n"
                "\n"
                "def mark_refunded(o: Order):\n"
                "    o.status = 'refunded'\n",
            }
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Paid orders get a new status",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["mark_paid"]}],
        )
        self.assertNotIn("not_added", answer, answer)
        exported = await plan_loop.export_plan(self.service, plan)
        seam = {
            p["name"]: p.get("how") or ""
            for p in exported["places"]
            if p.get("kind") == "stated"
        }
        self.assertIn("mark_refunded", seam, exported["places"])
        self.assertIn("writes the same data", seam["mark_refunded"])
        report = await plan_loop.check_plan(self.service, plan, report=True, full=True)
        self.assertIn("mark_refunded", report["final_answer"])

    async def test_callers_of_the_same_data_writer_share_a_seam(self):
        # Two functions in different files end an order through the same
        # data-access function and never call each other: a step on one
        # reaches the other, since both write the same rows.
        repo, snapshot, names = await self.write(
            {
                "store.py": "def end_order(db, order_id):\n"
                "    db.execute(\"UPDATE orders SET status = 'ended' WHERE id = ?\", "
                "(order_id,))\n",
                "service.py": "from store import end_order\n"
                "\n"
                "def finish(db, order_id):\n"
                "    end_order(db, order_id)\n",
                "expiry.py": "from store import end_order\n"
                "\n"
                "def expire(db, order_id):\n"
                "    end_order(db, order_id)\n",
            },
            data=True,
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Ending an order sends an event",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["finish"]}],
        )
        self.assertNotIn("not_added", answer, answer)
        exported = await plan_loop.export_plan(self.service, plan)
        seam = {
            p["name"]: p.get("how") or ""
            for p in exported["places"]
            if p.get("kind") == "stated"
        }
        self.assertIn("expire", seam, exported["places"])
        self.assertIn("writes the same data through the same call", seam["expire"])

    async def test_callers_filling_in_the_same_call_share_no_seam(self):
        # Two callers build the argument of the same function: writing the
        # fields of the type its signature names passes a value, it shares
        # no data, so a step on one caller does not reach the other.
        repo, snapshot, names = await self.write(
            {
                "package.json": '{"name": "shop", "version": "1.0.0"}\n',
                "tsconfig.json": '{"compilerOptions": {"strict": true}}\n',
                "src/send.ts": "export interface Options {\n  to: string;\n}\n\n"
                "export function send(o: Options): string {\n  return o.to;\n}\n",
                "src/a.ts": 'import { send } from "./send";\n\n'
                "export function notifyPaid(): string {\n"
                '  return send({ to: "paid" });\n}\n',
                "src/b.ts": 'import { send } from "./send";\n\n'
                "export function notifyRefunded(): string {\n"
                '  return send({ to: "refunded" });\n}\n',
            }
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Paid notices go elsewhere",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["notifyPaid"]}],
        )
        exported = await plan_loop.export_plan(self.service, plan)
        reached = {p["name"] for p in exported["places"] if p.get("kind") == "stated"}
        self.assertNotIn("notifyRefunded", reached, exported["places"])

    async def test_about_alone_looks_at_more_names_and_changes_nothing(self):
        # Asking about another name while planning answers with who calls
        # it, and leaves the plan's steps as they were.
        repo, snapshot, names = await self.write(
            {
                "service.py": "def list_items():\n    return [1, 2]\n",
                "page.py": "from service import list_items\n"
                "\n"
                "def show():\n"
                "    return len(list_items())\n",
            }
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Page through items",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["show"]}],
        )
        looked = await plan_loop.edit_plan(self.service, plan=plan, about=["list_items"])
        self.assertIn("show", "\n".join(looked["picture"]), looked)
        exported = await plan_loop.export_plan(self.service, plan)
        self.assertEqual(1, len(exported["steps"]), exported["steps"])

    async def test_a_file_name_added_to_a_folder_is_a_new_file(self):
        # A step that adds a file by name to a folder that exists creates
        # that file: it is not refused as a folder, and the step says where
        # the new file goes.
        repo, snapshot, _ = await self.write(
            {
                "service.py": "def list_items():\n    return [1, 2]\n",
                "migrations/first.py": "def up():\n    return 1\n",
            }
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Store item order",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "add",
                    "kind": "migration",
                    "name": "second.py",
                    "target": "migrations",
                    "uses": [],
                }
            ],
        )
        self.assertNotIn("not_added", answer, answer)
        exported = await plan_loop.export_plan(self.service, plan)
        self.assertIn("in new file migrations/second.py", str(exported), exported)

    async def test_adding_to_a_file_does_not_take_over_its_code(self):
        # New code added to a file changes none of what is already there:
        # the file's functions stay outside the step, so a function that is
        # to use the new code needs a step of its own, whose users the
        # graph reaches.
        repo, snapshot, names = await self.write(
            {
                "service.py": "def list_items():\n    return [1, 2]\n",
                "page.py": "from service import list_items\n"
                "\n"
                "def show():\n"
                "    return len(list_items())\n",
            }
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Page through items",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "add",
                    "name": "collect_pages",
                    "target": "service.py",
                    "uses": [],
                }
            ],
        )
        exported = await plan_loop.export_plan(self.service, plan)
        held = {
            p["name"]: p["verdict"]
            for p in exported["places"]
            if p["file"] == "service.py"
        }
        self.assertNotIn("list_items", held, exported["places"])
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["list_items"]}],
        )
        exported = await plan_loop.export_plan(self.service, plan)
        users = {p["name"] for p in exported["places"] if p.get("kind") == "stated"}
        self.assertIn("show", users, exported["places"])

    async def test_a_caller_ignoring_the_answer_still_sees_what_was_written(self):
        # Code that writes into what it is handed changes more than its
        # answer: its caller ignores the answer but reads the data after.
        repo, snapshot, names = await self.write(
            {
                "order.py": "class Order:\n"
                "    def __init__(self):\n"
                "        self.status = 'new'\n"
                "\n"
                "def mark(o: Order):\n"
                "    o.status = 'paid'\n",
                "jobs.py": "from order import Order, mark\n"
                "\n"
                "def run(o: Order):\n"
                "    mark(o)\n"
                "    return o.status\n",
            }
        )
        for exactly, kept in (([], True), ([{"kind": "range", "why": "x"}], False)):
            with self.subTest(exactly=exactly):
                opened = await plan_loop.edit_plan(
                    self.service,
                    intent="Marking changes",
                    repo_url=repo,
                    snapshot_id=snapshot,
                )
                plan = opened["plan"]
                self.addAsyncCleanup(
                    self.plan_nodes,
                    plan,
                    "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
                )
                step = {"op": "change_behaviour", "target": names["mark"]}
                if exactly:
                    step["exactly"] = exactly
                await plan_loop.edit_plan(self.service, plan=plan, steps=[step])
                exported = await plan_loop.export_plan(self.service, plan)
                reached = {
                    p["name"] for p in exported["places"] if p.get("kind") == "stated"
                }
                self.assertEqual("run" in reached, kept, exported["places"])

    async def test_new_code_reaches_the_code_already_using_what_it_uses(self):
        # A design that adds its own way of doing something leaves the old
        # way behind unless it says what it will use: the code that already
        # uses the same thing is reached, and each must be decided.
        repo, snapshot, names = await self.write(
            {
                "limits.py": "MAX_ITEMS = 100\n",
                "users.py": "from limits import MAX_ITEMS\n"
                "\n"
                "def list_users(n):\n"
                "    return min(n, MAX_ITEMS)\n",
                "shop/orders.py": "from limits import MAX_ITEMS\n"
                "\n"
                "def list_orders(n):\n"
                "    return min(n, MAX_ITEMS)\n",
                "api.py": "def serve():\n    return 1\n",
                "tests/test_users.py": "from users import list_users\n"
                "\n"
                "def test_list():\n"
                "    assert list_users(3) == 3\n",
            }
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Cap every list at a configured size",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        step = {"op": "add", "name": "cap_request", "target": "api.py"}
        refused = await plan_loop.edit_plan(self.service, plan=plan, steps=[step])
        self.assertIn("not_added", refused, refused)
        self.assertIn("uses", json.dumps(refused["not_added"]), refused)
        added = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{**step, "uses": [names["MAX_ITEMS"]]}],
        )
        self.assertNotIn("not_added", added, added)
        exported = await plan_loop.export_plan(self.service, plan)
        stated = {p["name"]: p for p in exported["places"] if p.get("kind") == "stated"}
        self.assertIn("list_users", stated, exported["places"])
        self.assertIn("list_orders", stated, exported["places"])
        self.assertIn("will use", stated["list_orders"]["how"])
        self.assertEqual(stated["list_orders"]["verdict"], "open")
        # Few places use the piece, so one answer for all of them, wherever
        # they are, is asked: optional, never keeping the plan from green.
        report = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertIn("will use", report["optional"], report)
        self.assertNotIn("will use", report["green"], report["green"])
        self.assertEqual(len(report["will_use"]), 1, report["will_use"])
        group = report["will_use"][0].split(":", 1)[0]
        # A step that only reaches them does not cover them: the answer is
        # recorded as needing no change, with that fact.
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=[group],
            reason="The new code shares the limit.",
        )
        ruled = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=[group],
            reason="Those lists cap stored rows, not requests.",
        )
        self.assertNotIn("not_decided", ruled, ruled)
        report = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertNotIn("will use", report.get("optional", ""))
        self.assertNotIn("will_use", report, report.get("will_use"))

    async def test_readers_of_data_saved_from_a_widened_member_are_asked(self):
        # A record member taking a new type: the code taking the record saves
        # that member, so code reading the saved column was written for the
        # old form and is asked; readers of other columns are not.
        repo, snapshot, names = await self.write(
            {
                "notes.py": "class Note:\n    title: str = ''\n    body: str = ''\n"
                "    tags: str = ''\n",
                "store.py": "import sqlite3\n"
                "from notes import Note\n"
                "\n"
                "def save(note: Note):\n"
                '    conn = sqlite3.connect("shop.db")\n'
                "    conn.execute(\n"
                '        "INSERT INTO notes (title, body) VALUES (?, ?)",\n'
                "        (note.title, note.body),\n"
                "    )\n",
                "feed.py": "import sqlite3\n"
                "\n"
                "def titles():\n"
                '    conn = sqlite3.connect("shop.db")\n'
                '    return conn.execute("SELECT title FROM notes").fetchall()\n',
                "export.py": "import sqlite3\n"
                "\n"
                "def bodies():\n"
                '    conn = sqlite3.connect("shop.db")\n'
                '    return conn.execute("SELECT body FROM notes").fetchall()\n',
                "web.py": "from notes import Note\n"
                "from store import save\n"
                "\n"
                "def post():\n"
                "    return save(Note())\n",
            },
            data=True,
        )
        plan = (
            await plan_loop.edit_plan(
                self.service,
                intent="Notes take rich bodies",
                repo_url=repo,
                snapshot_id=snapshot,
            )
        )["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": names["save"],
                    "signature": "def save(note: Note)",
                    "uses": [],
                    "without": "saves the plain body",
                },
                {
                    "op": "change_signature",
                    "target": names["Note"],
                    "signature": "class Note:\n    title: str = ''\n"
                    "    body: str | RichBody = ''\n    tags: str = ''\n",
                    "parts": ["body"],
                    "uses": [],
                },
                {"op": "add", "target": "store.py", "name": "RichBody", "uses": []},
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        asked = " ".join(report.get("no_input") or [])
        self.assertIn("read notes, which the step's code now saves", asked, asked)
        self.assertIn("export.py:5 bodies", asked, asked)
        self.assertIn("feed.py:5 titles", asked, asked)

        # A member the code does not save: its readers see no new form.
        plan = (
            await plan_loop.edit_plan(
                self.service,
                intent="Notes take rich tags",
                repo_url=repo,
                snapshot_id=snapshot,
            )
        )["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": names["save"],
                    "signature": "def save(note: Note)",
                    "uses": [],
                    "without": "saves the plain body",
                },
                {
                    "op": "change_signature",
                    "target": names["Note"],
                    "signature": "class Note:\n    title: str = ''\n"
                    "    body: str = ''\n    tags: str | RichTags = ''\n",
                    "parts": ["tags"],
                    "uses": [],
                },
                {"op": "add", "target": "store.py", "name": "RichTags", "uses": []},
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        asked = " ".join(report.get("no_input") or [])
        self.assertNotIn("read notes", asked, asked)

    async def test_callers_that_pass_no_new_input_are_asked(self):
        # New behaviour that depends on a new input (a parameter, or a
        # member of a record the code takes) reaches no caller that does
        # not pass it: each keeps the old behaviour, and each is asked. A
        # caller that only hands its own parameter on is not asked; its
        # callers are.
        repo, snapshot, names = await self.write(
            {
                "deps.py": "class Deps:\n    zone: str = 'UTC'\n    tz: str = ''\n",
                "build.py": "from deps import Deps\n"
                "\n"
                "def build(query: str, deps: Deps) -> str:\n"
                "    return query + deps.zone\n",
                "web.py": "from build import build\n"
                "from deps import Deps\n"
                "\n"
                "def web_view(q):\n"
                "    return build(q, Deps())\n",
                "views.py": "from build import build\n"
                "from deps import Deps\n"
                "\n"
                "def list_view(q):\n"
                "    return build(q, Deps())\n"
                "\n"
                "def item_view(q):\n"
                "    return build(q, Deps())\n",
                "jobs.py": "from build import build\n"
                "\n"
                "def run_job(q, deps):\n"
                "    return build(q, deps)\n",
                "cron.py": "from jobs import run_job\n"
                "from deps import Deps\n"
                "\n"
                "def nightly():\n"
                "    return run_job('x', Deps())\n",
                "relay.py": "from build import build\n"
                "\n"
                "def relay(q, deps):\n"
                "    return build(q, deps)\n",
                "settings.py": "from deps import Deps\n"
                "\n"
                "def current_deps():\n"
                "    return Deps()\n",
                "page.py": "from build import build\n"
                "from settings import current_deps\n"
                "\n"
                "def page(q):\n"
                "    deps = current_deps()\n"
                "    return build(q, deps)\n"
                "\n"
                "def card(q):\n"
                "    return build(q, current_deps())\n",
                "copy.py": "from build import build\n"
                "from deps import Deps\n"
                "\n"
                "def copy_view(q, deps: Deps):\n"
                "    fresh = Deps(zone=deps.zone, tz=deps.tz)\n"
                "    return build(q, fresh)\n"
                "\n"
                "def keep_view(q, deps):\n"
                "    same = Deps(**vars(deps))\n"
                "    return build(q, same)\n",
            }
        )

        async def opened():
            plan = (
                await plan_loop.edit_plan(
                    self.service,
                    intent="Filter by related fields",
                    repo_url=repo,
                    snapshot_id=snapshot,
                )
            )["plan"]
            self.addAsyncCleanup(
                self.plan_nodes,
                plan,
                "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
            )
            return plan

        # A member added to the record the changed code takes. The code being
        # written (the server's working copy) says what happens without it.
        work = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(work, ignore_errors=True))
        Path(work, "build.py").write_text(
            "from deps import Deps\n"
            "\n"
            "def build(query: str, deps: Deps) -> str:\n"
            "    if deps.resolve is None:\n"
            "        return query\n"
            "    return deps.resolve(query) + deps.zone\n"
        )
        kept = getattr(self.service, "workspace", None)
        self.service.workspace = work
        self.addCleanup(setattr, self.service, "workspace", kept)
        plan = await opened()
        stepped = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": names["build"],
                    "signature": "def build(query: str, deps: Deps) -> str",
                    "uses": [],
                },
                {"op": "add", "target": names["Deps"], "name": "resolve", "uses": []},
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        asked = " ".join(report.get("no_input") or [])
        self.assertIn("web_view", asked, report)
        self.assertIn("nightly", asked, report)
        self.assertNotIn("jobs.py:4 run_job", asked, report)
        self.assertIn("pass no resolve", asked, report)
        self.assertIn("without it, it returns query at build.py:4", asked, report)
        # A caller handing on what nothing above it gives is asked itself.
        self.assertIn("relay.py:4 relay", asked, report)
        # Callers in one file passing none alike are one question.
        together = [x for x in report["no_input"] if "list_view" in x]
        self.assertEqual(len(together), 1, report["no_input"])
        self.assertIn("item_view", together[0])
        self.assertNotIn("web_view", together[0])
        # A caller writing a new record out member by member drops the new
        # member: carrying it through is a follow-on edit the graph adds to
        # the plan, not a question; one copying the whole record over still
        # hands it on.
        self.assertNotIn("copy_view", asked, report)
        places = (
            await plan_loop.check_plan(
                self.service, plan, report=True, parts=["plan_places"]
            )
        ).get("plan_places")
        self.assertIn("copy_view [suggested edit", str(places))
        self.assertIn(
            "copy_view [suggested edit]: carry resolve through: it builds a new "
            "record without resolve",
            " ".join(stepped["added"]),
        )
        kept = [x for x in report["no_input"] if "keep_view" in x]
        self.assertTrue(kept, report["no_input"])
        self.assertIn("hand on what gives resolve", kept[0])
        # Callers taking the value from one piece of code are one question,
        # about where it comes from.
        sourced = [x for x in report["no_input"] if "from current_deps" in x]
        self.assertEqual(len(sourced), 1, report["no_input"])
        self.assertIn("page", sourced[0])
        self.assertIn("card", sourced[0])
        self.assertIn("pass no input", report["green"], report["green"])
        # The surest losses are asked first: the calls passing none, then
        # where the value comes from, then the code only handing it on.
        order = [
            next(i for i, x in enumerate(report["no_input"]) if word in x)
            for word in ("pass no resolve", "from current_deps")
        ]
        handed = [
            i for i, x in enumerate(report["no_input"]) if "which no caller gives" in x
        ]
        self.assertEqual(order, sorted(order), report["no_input"])
        self.assertTrue(all(i > order[-1] for i in handed), report["no_input"])
        # Until each is answered the change is not done, and every report
        # gives the open questions whole again.
        again = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertEqual(len(again["no_input"]), len(report["no_input"]))
        for short, whole in zip(again["no_input"], report["no_input"]):
            self.assertTrue(whole.startswith(short.split(": ", 1)[0]), short)
            self.assertTrue(whole.endswith(short.split(": ", 1)[1]), short)
        self.assertNotIn("no_input (", again.get("same_as_last_report", ""))
        for line in report["no_input"]:
            group = line.split(":", 1)[0]
            ruled = await plan_loop.edit_plan(
                self.service,
                plan=plan,
                decide=[group],
                reason=f"{line.split()[-1]} has no related fields to resolve.",
            )
            self.assertNotIn("not_decided", ruled, ruled)
        report = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertNotIn("no_input", report, report.get("no_input"))
        if report["green"] == "yes":
            self.assertNotIn("done", report)
        # Where a step changes the code the value comes from, it gives the
        # input: its takers are not asked.
        plan = await opened()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": names["build"],
                    "signature": "def build(query: str, deps: Deps) -> str",
                    "uses": [],
                },
                {"op": "add", "target": names["Deps"], "name": "resolve", "uses": []},
                {
                    "op": "change_behaviour",
                    "target": names["current_deps"],
                    "signature": "def current_deps()",
                    "uses": [],
                },
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        asked = " ".join(report.get("no_input") or [])
        self.assertNotIn("current_deps", asked, report.get("no_input"))
        self.assertIn("web_view", asked, report.get("no_input"))
        # A parameter the new header adds with a default: the default is
        # what callers leaving it out get, so no caller is asked.
        plan = await opened()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": names["build"],
                    "signature": "def build(query: str, deps: Deps, strict=False) -> str",
                    "uses": [],
                }
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertFalse(report.get("no_input"), report)
        self.assertNotIn("with no without", report["green"], report["green"])
        # A member the step adds with no default: the step owes what its
        # code does without it; once it says so, its words answer for
        # every caller leaving the input out.
        plan = await opened()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": names["build"],
                    "signature": "def build(query: str, deps: Deps) -> str",
                    "uses": [],
                },
                {"op": "add", "target": names["Deps"], "name": "resolve", "uses": []},
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertIn("web_view", " ".join(report.get("no_input") or []), report)
        self.assertIn("with no without", report["green"], report["green"])
        step_id = report["green"].split("no without: ", 1)[1].split(" ", 1)[0]
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "add",
                    "target": names["Deps"],
                    "name": "resolve",
                    "uses": [],
                    "without": "keeps the lenient parse",
                    "replaces": [step_id],
                }
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertFalse(report.get("no_input"), report)
        self.assertNotIn("with no without", report["green"], report["green"])
        self.assertNotIn(
            "says without resolve", json.dumps(report.get("answer_now") or {})
        )

        # A parameter whose type now also takes a type the plan adds: the
        # code takes what that type carries, and no caller gives it yet.
        plan = await opened()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": names["build"],
                    "signature": "def build(query: str, deps: Deps | LinkedDeps) -> str",
                    "uses": [],
                    "without": "builds the query from the zone alone",
                },
                {"op": "add", "target": "deps.py", "name": "LinkedDeps", "uses": []},
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        asked = " ".join(report.get("no_input") or [])
        self.assertIn("pass no LinkedDeps", asked, report)
        self.assertIn("web_view", asked, report)
        # A member of the record the changed code takes, written with a type
        # the plan adds: callers building the record as today give none.
        plan = await opened()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": names["build"],
                    "signature": "def build(query: str, deps: Deps) -> str",
                    "uses": [],
                    "without": "builds the query from the zone name",
                },
                {
                    "op": "change_signature",
                    "target": names["Deps"],
                    "signature": "class Deps:\n    zone: str | Zone = 'UTC'\n"
                    "    tz: str = ''\n",
                    "parts": ["zone"],
                    "uses": [],
                },
                {"op": "add", "target": "build.py", "name": "Zone", "uses": []},
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        asked = " ".join(report.get("no_input") or [])
        self.assertIn("depend on Zone", asked, report)
        self.assertIn("relay", asked, report)
        # Taking nothing more (a value of no type, a language type) asks none.
        plan = await opened()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": names["build"],
                    "signature": "def build(query: str, deps: Deps | None) -> str",
                    "uses": [],
                }
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertNotIn("no_input", report, report.get("no_input"))

    async def test_a_function_is_one_place_and_tests_that_run_it_are_apart(self):
        # A function reached on several lines is one place to decide, and a
        # test that only runs the changed code is listed with the tests,
        # not left undecided.
        repo, snapshot, names = await self.write(
            {
                "store.py": "def save(item):\n    return len(item)\n",
                "jobs.py": "from store import save\n"
                "\n"
                "def both(a, b):\n"
                "    x = save(a)\n"
                "    y = save(b)\n"
                "    return x + y\n",
                "tests/test_store.py": "from store import save\n"
                "\n"
                "def test_save():\n"
                "    assert save('ab') == 2\n",
            }
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Saving counts differently",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": names["save"],
                    "exactly": [{"kind": "range", "why": "counts bytes"}],
                }
            ],
        )
        exported = await plan_loop.export_plan(self.service, plan)
        stated = [p for p in exported["places"] if p.get("kind") == "stated"]
        both = [p for p in stated if p["name"] == "both"]
        self.assertEqual(len(both), 1, stated)
        tests = [p for p in stated if p["file"].startswith("tests/")]
        self.assertTrue(tests, stated)
        self.assertTrue(all(p["verdict"] == "test" for p in tests), tests)
        report = await plan_loop.check_plan(self.service, plan)
        self.assertNotIn("test_save", json.dumps(report.get("open") or []), report)

    async def test_the_graph_clears_code_that_ignores_the_answer(self):
        repo, snapshot, names = await self.write(
            {
                "store.py": "def save(item):\n    return len(item)\n",
                "jobs.py": "from store import save\n"
                "\n"
                "def fire(item):\n"
                "    save(item)\n"
                "\n"
                "def count(item):\n"
                "    n = save(item)\n"
                "    if n > 3:\n"
                "        print(n)\n",
            }
        )
        opened = await plan_loop.edit_plan(
            self.service, intent="Save trims items", repo_url=repo, snapshot_id=snapshot
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["save"]}],
        )
        exported = await plan_loop.export_plan(self.service, plan)
        stated = [p for p in exported["places"] if p.get("kind") == "stated"]
        self.assertEqual({p["name"] for p in stated}, {"count"}, stated)

    async def test_a_record_step_naming_no_member_reaches_its_users(self):
        repo, snapshot, names = await self.write(
            {
                "box.py": "from dataclasses import dataclass\n"
                "\n"
                "@dataclass\n"
                "class Box:\n"
                "    width: int\n"
                "    height: int\n",
                "use.py": "from box import Box\n"
                "\n"
                "def grow(b: Box) -> Box:\n"
                "    return Box(width=b.width + 1, height=b.height)\n",
            }
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Boxes get a depth",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": names["Box"],
                }
            ],
        )
        # Taken as a change to what the record holds: added, with a note on
        # how naming the member narrows what it reaches.
        self.assertNotIn("not_added", answer, answer)
        self.assertIn("names none", answer["facts"][0])
        self.assertIn("Box.newField", answer["facts"][0])
        # A header that keeps the members but widens one is a range: added,
        # and its users are listed to decide.
        widened = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": names["Box"],
                    "signature": "class Box:\n    width: int | None\n    height: int",
                }
            ],
        )
        self.assertNotIn("not_added", widened, widened)

    async def test_a_statement_lists_what_it_reaches_and_nothing_takes_it_out(self):
        plan, names = await self.open()
        answer = await self.step(
            plan, names, exactly=[{"kind": "range", "why": "results capped"}]
        )
        self.assertNotIn("not_added", answer, answer)
        exported = await plan_loop.export_plan(self.service, plan)
        stated = [p for p in exported["places"] if p.get("kind") == "stated"]
        self.assertTrue({"outer", "page"} <= {p["name"] for p in stated}, stated)
        groups = sorted({p.get("group") for p in stated if p.get("group")})
        # The agent's words settle the places it names.
        dismissed = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=[
                {
                    "places": groups
                    or [p["file"] + ":" + str(p["line"]) for p in stated],
                    "reason": "callers pass their own limit",
                }
            ],
        )
        self.assertNotIn("not_decided", dismissed, dismissed)
        report = await plan_loop.check_plan(self.service, plan, report=True, full=True)
        self.assertEqual(report["green"], "yes", report["green"])
        self.assertIn("page", report["final_answer"])

    async def test_a_refused_step_keeps_green_away_but_not_decisions(self):
        repo, snapshot, names = await self.write(
            {
                "box.py": "from dataclasses import dataclass\n"
                "\n"
                "@dataclass\n"
                "class Box:\n"
                "    width: int\n"
                "    height: int\n",
                "use.py": "from box import Box\n"
                "\n"
                "def grow(b: Box) -> Box:\n"
                "    return Box(width=b.width + 1, height=b.height)\n",
            }
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Boxes get a depth",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        refused = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "change_behaviour",
                    "target": names["grow"],
                    "exactly": [{"kind": "shape"}],
                }
            ],
        )
        self.assertIn("not_added", refused, refused)
        self.assertEqual(refused["phase"]["now"], "refine", refused)
        # Places are decided while the refused step waits.
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_behaviour", "target": names["Box"]}],
        )
        held = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=[{"places": ["use.py"], "verdict": "change", "reason": "x"}],
        )
        self.assertNotEqual(
            held.get("not_decided"), "the plan's steps are not settled yet", held
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertEqual(report["phase"]["now"], "refine", report["phase"])
        self.assertTrue(report["green"].startswith("not yet"), report["green"])
        # Withdrawing the refused step ends the refine phase.
        await plan_loop.edit_plan(self.service, plan=plan, remove_step=[names["grow"]])
        report = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertNotEqual(report["phase"]["now"], "refine", report["phase"])

    async def green_report(self, files, intent, steps):
        repo, snapshot, names = await self.write(files)
        opened = await plan_loop.edit_plan(
            self.service, intent=intent, repo_url=repo, snapshot_id=snapshot
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        answer = await plan_loop.edit_plan(self.service, plan=plan, steps=steps(names))
        self.assertNotIn("not_added", answer, answer)
        exported = await plan_loop.export_plan(self.service, plan)
        undecided = [
            p["file"] + ":" + str(p["line"])
            for p in exported["places"]
            if p.get("kind") == "stated"
        ]
        if undecided:
            await plan_loop.edit_plan(
                self.service,
                plan=plan,
                decide=[
                    {"places": undecided, "verdict": "change", "reason": "follows"}
                ],
            )
        report = await plan_loop.check_plan(
            self.service, plan, report=True, parts=["apply"]
        )
        self.assertEqual(report["green"], "yes", report["green"])
        return report

    async def test_a_green_plan_writes_an_added_member_into_each_copy(self):
        report = await self.green_report(
            {
                "package.json": '{"name": "views", "version": "1.0.0"}\n',
                "tsconfig.json": '{"compilerOptions": {"strict": true}}\n',
                "src/filter.ts": "export interface Filter {\n"
                "  id: string;\n  value: string;\n}\n",
                "src/save.ts": 'import { Filter } from "./filter";\n\n'
                "export function copy(f: Filter): Filter {\n"
                "  return {\n    id: f.id,\n    value: f.value,\n  };\n}\n",
            },
            "Filters remember a target",
            lambda names: [
                {"op": "add", "name": "target", "target": "src/filter.ts:1", "uses": []}
            ],
        )
        patch = report["apply"]["patch"]
        self.assertIn("+++ b/src/save.ts", patch)
        self.assertIn("+    target: f.target,", patch)

    async def test_a_member_added_in_a_file_reaches_the_records_copies(self):
        # The same member, written as added to the file under its record's
        # name, is the same change: the record's copies must name it too.
        report = await self.green_report(
            {
                "package.json": '{"name": "views", "version": "1.0.0"}\n',
                "tsconfig.json": '{"compilerOptions": {"strict": true}}\n',
                "src/filter.ts": "export interface Filter {\n"
                "  id: string;\n  value: string;\n}\n",
                "src/save.ts": 'import { Filter } from "./filter";\n\n'
                "export function copy(f: Filter): Filter {\n"
                "  return {\n    id: f.id,\n    value: f.value,\n  };\n}\n",
            },
            "Filters remember a target",
            lambda names: [
                {
                    "op": "add",
                    "name": "Filter.target",
                    "target": "src/filter.ts",
                    "uses": [],
                }
            ],
        )
        self.assertIn("+    target: f.target,", report["apply"]["patch"])

    async def test_a_reworded_step_keeps_what_it_breaks_and_a_removed_one_drops_it(
        self,
    ):
        repo, snapshot, names = await self.write(
            {
                "package.json": '{"name": "views", "version": "1.0.0"}\n',
                "tsconfig.json": '{"compilerOptions": {"strict": true}}\n',
                "src/filter.ts": "export interface Filter {\n"
                "  id: string;\n  value: string;\n}\n",
                "src/save.ts": 'import { Filter } from "./filter";\n\n'
                "export function copy(f: Filter): Filter {\n"
                "  return {\n    id: f.id,\n    value: f.value,\n  };\n}\n",
            }
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Filters remember a target",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {"op": "add", "name": "target", "target": "src/filter.ts:1", "uses": []}
            ],
        )
        step = next(
            iter(plan_loop._steps(await plan_loop._load(self.service, plan, "draft")))
        )
        # Rewording the step in another form keeps what it breaks, so it
        # replaces the old wording in one change.
        reworded = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "add",
                    "uses": [],
                    "name": "Filter.target",
                    "target": "src/filter.ts",
                    "replaces": [step],
                }
            ],
        )
        self.assertIn(f"replaced {step}", reworded["says"], reworded)
        steps = plan_loop._steps(await plan_loop._load(self.service, plan, "draft"))
        self.assertNotIn(step, steps)
        step = next(iter(steps))
        # Removing it is a design choice: the copies leave with it.
        removed = await plan_loop.edit_plan(self.service, plan=plan, remove_step=[step])
        self.assertNotIn("not_removed", removed, removed)
        exported = await plan_loop.export_plan(self.service, plan)
        self.assertFalse(
            [p for p in exported["places"] if p["file"] == "src/save.ts"],
            exported["places"],
        )

    async def test_a_green_plan_passes_a_new_parameter_where_callers_have_it(self):
        report = await self.green_report(
            {
                "lib.py": "def pick(items):\n    return items\n",
                "use.py": "from lib import pick\n"
                "\n"
                "def page(items, limit):\n"
                "    return pick(items)\n"
                "\n"
                "def top(items):\n"
                "    return pick(items)\n",
            },
            "Pick takes a limit",
            lambda names: [
                {
                    "op": "change_signature",
                    "target": names["pick"],
                    "signature": "def pick(items, limit)",
                    "callers": "change",
                }
            ],
        )
        applied = report["apply"]
        self.assertIn("+    return pick(items, limit)", applied["patch"])
        self.assertTrue(
            any("top" in line and "limit" in line for line in applied["left_to_you"]),
            applied,
        )

    async def test_a_green_plan_lists_the_calls_the_graph_could_not_place(self):
        repo, snapshot, names = await self.write(SHARED)
        async with self.service.driver.session(database=self.service.database) as s:
            await s.run(
                "CREATE (:UnresolvedCall {repo_url: $repo, snapshot_id: $snap, "
                "name: 'pick', callee: 'x.pick', reason: 'scip_no_occurrence', "
                "status: 'unresolved', file_path: 'far.py', line: 7}), "
                "(:UnresolvedCall {repo_url: $repo, snapshot_id: $snap, "
                "name: 'pick', callee: 'lib.pick', reason: 'scip_external', "
                "status: 'unresolved', file_path: 'lib.py', line: 3})",
                repo=repo,
                snap=snapshot,
            )
        opened = await plan_loop.edit_plan(
            self.service, intent="Cap pages", repo_url=repo, snapshot_id=snapshot
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await self.step(plan, names)
        exported = await plan_loop.export_plan(self.service, plan)
        stated = [p for p in exported["places"] if p.get("kind") == "stated"]
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=[
                {
                    "places": [p["file"] + ":" + str(p["line"]) for p in stated],
                    "reason": "callers pass their own limit",
                }
            ],
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertEqual(report["green"], "yes", report["green"])
        calls = report["blind_spots"]["unlinked_calls"]
        # The library call is placed outside the repository: not a blind spot.
        self.assertEqual(len(calls), 1, calls)
        self.assertTrue(calls[0].startswith("far.py:7"), calls)

    async def test_the_report_ranks_reached_files_history_ties_to_the_steps(self):
        repo, snapshot, names = await self.write(SHARED)
        opened = await plan_loop.edit_plan(
            self.service, intent="Cap pages", repo_url=repo, snapshot_id=snapshot
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await self.step(plan, names)
        exported = await plan_loop.export_plan(self.service, plan)
        steps = {p["file"] for p in exported["places"] if p.get("kind") == "step"}
        stated = [p for p in exported["places"] if p.get("kind") == "stated"]
        far = next(p for p in stated if p["file"] not in steps)
        async with self.service.driver.session(database=self.service.database) as s:
            await s.run(
                "MATCH (a:File {repo_url: $repo, snapshot_id: $snap}), "
                "(b:File {repo_url: $repo, snapshot_id: $snap, path: $far}) "
                "WHERE a.path IN $steps "
                "CREATE (a)-[:CHANGED_WITH {weight: 2.0, commits: 3}]->(b)",
                repo=repo,
                snap=snapshot,
                far=far["file"],
                steps=sorted(steps),
            )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        likely = report["blind_spots"]["likely_fix_places"]
        self.assertTrue(likely[0].startswith(far["file"] + ":"), likely)
        self.assertIn("(3 commits)", likely[0])

    async def test_input_reaches_callers_through_those_that_pass_it_on(self):
        plan, names = await self.open()
        await self.step(plan, names, exactly=["input"])
        exported = await plan_loop.export_plan(self.service, plan)
        stated = {p["name"] for p in exported["places"] if p.get("kind") == "stated"}
        self.assertTrue({"page", "outer"} <= stated, stated)

    async def test_a_step_cannot_say_nothing_changes(self):
        plan, names = await self.open()
        refused = await self.step(
            plan, names, exactly=[{"kind": "same", "why": "only faster"}]
        )
        self.assertIn("not_added", refused, refused)
        self.assertIn("no same", refused["not_added"][0]["says"])

    async def test_a_failure_reaches_exact_places_and_check_is_no_kind(self):
        plan, names = await self.open()
        refused = await self.step(plan, names, exactly=["check"])
        self.assertIn("not_added", refused, refused)
        self.assertIn("failure", refused["not_added"][0]["says"])
        answer = await self.step(
            plan, names, exactly=[{"kind": "failure", "why": "refuses no items"}]
        )
        self.assertNotIn("not_added", answer, answer)
        exported = await plan_loop.export_plan(self.service, plan)
        stated = [p for p in exported["places"] if p.get("kind") == "stated"]
        self.assertTrue(stated, exported["places"])
        failing = [p for p in stated if "how it fails" in p.get("group_label", "")]
        self.assertTrue(failing, stated)
        self.assertEqual({p["tier"] for p in failing}, {"exact"}, failing)
        self.assertTrue(
            all(p["group_label"].startswith("exact: ") for p in failing), failing
        )
        # outer only hands the failure on: its caller is where it lands.
        self.assertIn("top", {p["name"] for p in failing}, failing)
        self.assertNotIn("outer", {p["name"] for p in failing}, failing)

    async def test_a_grouped_place_names_the_tests_that_run_it(self):
        repo, snapshot, names = await self.write(
            {
                **SHARED,
                "tests/test_app.py": "from app import page\n"
                "\n"
                "def test_page():\n"
                "    assert page([]) == []\n",
            }
        )
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Cap how many items a page shows",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.layer_id STARTS WITH $plan DETACH DELETE n",
        )
        await self.step(plan, names, exactly=[{"kind": "range", "why": "capped"}])
        exported = await plan_loop.export_plan(self.service, plan)
        page = [p for p in exported["places"] if p["name"] == "page"]
        self.assertTrue(page, exported["places"])
        self.assertEqual(page[0]["tier"], "grouped", page)
        self.assertEqual(page[0]["tests"], ["tests/test_app.py::test_page"], page)
        self.assertIn("run by 1 test(s)", page[0]["group_label"], page)

    def test_an_effects_statement_names_the_data_it_changes(self):
        with self.assertRaises(ValueError) as caught:
            plan_statements.parse([{"kind": "effects", "why": "writes more"}])
        self.assertIn("needs data", str(caught.exception))
        (one,) = plan_statements.parse([{"kind": "effects", "data": ["orders.total"]}])
        self.assertEqual(one["data"], ["orders.total"])

    async def test_every_kind_has_a_tier(self):
        for kind in plan_statements.KINDS:
            self.assertIn(plan_statements.tier(kind), ("exact", "grouped"))
        self.assertEqual(plan_statements.tier("shape"), "exact")
        self.assertEqual(plan_statements.tier("failure"), "exact")
        for kind in ("range", "effects", "order", "users"):
            self.assertEqual(plan_statements.tier(kind), "grouped")


@unittest.skipUnless(
    os.environ.get("DEEPTHOUGHT_NEO4J_URI"), "Provision isolated Neo4j"
)
class EffectsAndOrderTests(unittest.IsolatedAsyncioTestCase):
    """A changed write reaches the code that reads what is written, and a
    changed order reaches the callers too."""

    asyncSetUp = test_plan_check.PlanCheckTests.asyncSetUp
    remove = test_plan_check.PlanCheckTests.remove

    async def test_effects_reach_readers_and_order_reaches_callers(self):
        repo = "plan-" + uuid4().hex
        self.repos.append(repo)
        scope = {"repo_url": repo, "snapshot_id": "s"}
        async with self.manager.driver.session(
            database=self.manager.database
        ) as session:
            await (
                await session.run(
                    "CREATE (save:Function $s) SET save.name = 'save', "
                    "save.file_path = 'store.py' "
                    "CREATE (orders:Table $s) SET orders.name = 'orders' "
                    "CREATE (save)-[:WRITES {line: 3}]->(orders) "
                    "CREATE (report:Function $s) SET report.name = 'report', "
                    "report.file_path = 'report.go' "
                    "CREATE (report)-[:READS {line: 8}]->(orders) "
                    "CREATE (checkout:Function $s) SET checkout.name = 'checkout', "
                    "checkout.file_path = 'shop.ts' "
                    "CREATE (checkout)-[:CALLS {line: 5}]->(save)",
                    s=scope,
                )
            ).consume()
            ids = [
                r["id"]
                async for r in await session.run(
                    "MATCH (n {repo_url: $repo, name: 'save'}) "
                    "RETURN elementId(n) AS id",
                    repo=repo,
                )
            ]
            effects = await plan_statements.reached(
                session, {"kind": "effects"}, ids, [], repo, "s"
            )
            order = await plan_statements.reached(
                session, {"kind": "order"}, ids, [], repo, "s"
            )
        self.assertEqual({r["name"] for r in effects}, {"report"})
        self.assertEqual({r["name"] for r in order}, {"report", "checkout"})

    async def test_effects_naming_data_clear_the_readers_of_other_data(self):
        repo = "plan-" + uuid4().hex
        self.repos.append(repo)
        scope = {"repo_url": repo, "snapshot_id": "s"}
        async with self.manager.driver.session(
            database=self.manager.database
        ) as session:
            await (
                await session.run(
                    "CREATE (save:Function $s) SET save.name = 'save', "
                    "save.file_path = 'store.py' "
                    "CREATE (orders:Table $s) SET orders.name = 'orders' "
                    "CREATE (audit:Table $s) SET audit.name = 'audit_log' "
                    "CREATE (save)-[:WRITES {line: 3}]->(orders) "
                    "CREATE (save)-[:WRITES {line: 4}]->(audit) "
                    "CREATE (report:Function $s) SET report.name = 'report', "
                    "report.file_path = 'report.go' "
                    "CREATE (report)-[:READS {line: 8}]->(orders) "
                    "CREATE (trail:Function $s) SET trail.name = 'trail', "
                    "trail.file_path = 'trail.ts' "
                    "CREATE (trail)-[:READS {line: 2}]->(audit)",
                    s=scope,
                )
            ).consume()
            ids = [
                r["id"]
                async for r in await session.run(
                    "MATCH (n {repo_url: $repo, name: 'save'}) "
                    "RETURN elementId(n) AS id",
                    repo=repo,
                )
            ]
            cleared = []
            effects = await plan_statements.reached(
                session,
                {"kind": "effects", "data": "audit_log"},
                ids,
                [],
                repo,
                "s",
                cleared,
            )
            unknown = await plan_statements.reached(
                session, {"kind": "effects", "data": "payments"}, ids, [], repo, "s"
            )
        self.assertEqual({r["name"] for r in effects}, {"trail"})
        self.assertEqual([r["name"] for r in cleared], ["report"])
        self.assertIn("audit_log", cleared[0]["proven"])
        # Naming data the code does not write clears nothing.
        self.assertEqual({r["name"] for r in unknown}, {"report", "trail"})


@unittest.skipUnless(
    os.environ.get("DEEPTHOUGHT_NEO4J_URI"), "Provision isolated Neo4j"
)
class MiddlewareClientTests(unittest.IsolatedAsyncioTestCase):
    """A check that runs in front of routes as middleware reaches the
    clients of those routes, as a check inside their handlers does."""

    asyncSetUp = test_plan_check.PlanCheckTests.asyncSetUp
    remove = test_plan_check.PlanCheckTests.remove

    async def test_a_changed_middleware_check_reaches_the_clients_of_its_routes(self):
        repo = "plan-" + uuid4().hex
        self.repos.append(repo)
        scope = {"repo_url": repo, "snapshot_id": "s"}
        async with self.manager.driver.session(
            database=self.manager.database
        ) as session:
            await (
                await session.run(
                    "CREATE (check:Function $s) SET check.name = 'check', "
                    "check.qualified_name = 'r::auth.go::check', "
                    "check.file_path = 'auth.go' "
                    "CREATE (guard:Function $s) SET guard.name = 'guard', "
                    "guard.qualified_name = 'r::auth.go::guard', "
                    "guard.file_path = 'auth.go' "
                    "CREATE (guard)-[:CALLS {line: 3}]->(check) "
                    # Middleware made by a function: the function it
                    # returns runs the check.
                    "CREATE (made:Function $s) SET made.name = 'session', "
                    "made.qualified_name = 'r::auth.go::session', "
                    "made.file_path = 'auth.go' "
                    "CREATE (inner:Function $s) SET inner.name = 'session.(returned)', "
                    "inner.file_path = 'auth.go' "
                    "CREATE (made)-[:CONTAINS]->(inner) "
                    "CREATE (inner)-[:CALLS {line: 7}]->(check) "
                    "CREATE (admin:Function $s) SET admin.name = 'admin', "
                    "admin.file_path = 'admin.go' "
                    "CREATE (settings:Contract $s) SET settings.name = 'PUT /settings' "
                    "CREATE (admin)-[:HANDLES {middleware: "
                    "['r::auth.go::session']}]->(settings) "
                    "CREATE (form:Function $s) SET form.name = 'saveSettings', "
                    "form.file_path = 'ui/settings.ts' "
                    "CREATE (form)-[:REQUESTS {line: 2}]->(settings) "
                    "CREATE (handler:Function $s) SET handler.name = 'list', "
                    "handler.file_path = 'items.go' "
                    "CREATE (open:Function $s) SET open.name = 'health', "
                    "open.file_path = 'items.go' "
                    "CREATE (guarded:Contract $s) SET guarded.name = 'GET /items' "
                    "CREATE (public:Contract $s) SET public.name = 'GET /health' "
                    "CREATE (handler)-[:HANDLES {middleware: "
                    "['r::auth.go::guard']}]->(guarded) "
                    "CREATE (open)-[:HANDLES {middleware: []}]->(public) "
                    "CREATE (screen:Function $s) SET screen.name = 'loadItems', "
                    "screen.file_path = 'ui/items.ts' "
                    "CREATE (probe:Function $s) SET probe.name = 'ping', "
                    "probe.file_path = 'ui/ping.ts' "
                    "CREATE (screen)-[:REQUESTS {line: 9}]->(guarded) "
                    "CREATE (probe)-[:REQUESTS {line: 4}]->(public)",
                    s=scope,
                )
            ).consume()
            ids = [
                r["id"]
                async for r in await session.run(
                    "MATCH (n {repo_url: $repo, name: 'check'}) "
                    "RETURN elementId(n) AS id",
                    repo=repo,
                )
            ]
            rows = await plan_statements.reached(
                session, {"kind": "range"}, ids, [], repo, "s"
            )
        self.assertEqual(
            {(r["name"], r["via"]) for r in rows},
            {("loadItems", "GET /items"), ("saveSettings", "PUT /settings")},
        )
