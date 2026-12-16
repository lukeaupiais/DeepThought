"""Reviewing a whole plan: layers, gap, components, owners and risks."""

import json
import os
from pathlib import Path
import tempfile
import unittest

import test_plan_check
from test_plan_check import READY, SERVICES, SOURCES
from deepthought.planning.check import parse_plan
from deepthought.planning.review import _owners


class ReplaceTests(unittest.TestCase):
    def test_a_replace_names_its_replacement(self):
        _, edits = parse_plan(
            [{"op": "replace", "target": "GET /a", "replacement": " GET /b "}]
        )
        self.assertEqual(edits[0]["replacement"], "GET /b")
        with self.assertRaisesRegex(ValueError, "replace needs"):
            parse_plan([{"op": "replace", "target": "GET /a"}])
        with self.assertRaisesRegex(ValueError, "only replace"):
            parse_plan([{"op": "remove", "target": "a", "replacement": "b"}])


class OwnersTests(unittest.TestCase):
    def test_the_last_matching_rule_wins(self):
        rules = [
            ("*", ["@all"]),
            ("*.py", ["@python"]),
            ("/web/", ["@web"]),
            ("docs", ["@docs"]),
        ]
        self.assertEqual(_owners(rules, "orders/main.py"), ["@python"])
        self.assertEqual(_owners(rules, "web/clients.py"), ["@web"])
        self.assertEqual(_owners(rules, "a/docs/x.md"), ["@docs"])
        self.assertEqual(_owners(rules, "Makefile"), ["@all"])
        self.assertEqual(_owners([], "x.py"), [])


@unittest.skipUnless(
    READY and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j and the python extra",
)
class PlanReviewTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_plan_check.PlanCheckTests.asyncSetUp
    remove = test_plan_check.PlanCheckTests.remove
    write = test_plan_check.PlanCheckTests.write

    async def test_layers_order_the_gap_and_the_next_step(self):
        repo, snapshot, names = await self.write(SERVICES, contracts=True)
        opened = await self.service.open_plan(repo, snapshot_id=snapshot)
        plan = opened["session_id"]
        self.assertEqual(opened["says"], "The plan has no edits yet.")
        answer = await self.service.add_plan_edit(
            plan,
            {
                "id": "route",
                "op": "change_signature",
                "target": "GET /api/items/{item_id}",
            },
        )
        self.assertIn("close the services and contracts first", answer["step"])
        self.assertIn("services and contracts 2", answer["step"])
        answer = await self.service.add_plan_edit(
            plan,
            {"op": "change_signature", "target": "orders/main.py", "parts": ["item"]},
        )
        self.assertEqual(len(answer["now_covered"]), 1)
        self.assertIn(
            " item: serves GET /api/items/{item_id}", answer["now_covered"][0]
        )
        self.assertIn("fetch", answer["next"])

    async def test_a_review_names_gap_components_owners_and_risks(self):
        repo, snapshot, names = await self.write(SERVICES, contracts=True)
        with tempfile.TemporaryDirectory() as workspace:
            (Path(workspace) / "CODEOWNERS").write_text(
                "* @platform\n/web/ @web-team\n/orders/ @orders-team\n"
            )
            self.service.workspace = Path(workspace)
            review = await self.service.review_plan(
                plan={
                    "title": "Drop the item route",
                    "edits": [{"id": "drop", "op": "remove", "target": names["item"]}],
                },
                repo_url=repo,
                snapshot_id=snapshot,
            )
        self.assertEqual(
            review["scope"], "every place the plan changes is listed below"
        )
        self.assertEqual(review["title"], "Drop the item route")
        # The review holds every place in the words an agent reports, and no
        # graph ids.
        self.assertIn("fetch", review["paste"])
        lines = [p for g in review["places"]["by_component"] for p in g["places"]]
        self.assertTrue(any("fetch" in line for line in lines), lines)
        self.assertNotIn("qualified_name", json.dumps(review))
        self.assertEqual(review["layers"]["edits"]["open_places"], 1)
        self.assertEqual(review["owners"], "read from CODEOWNERS")
        parts = review["by_component"]
        owners = {name: part.get("owners") for name, part in parts.items()}
        self.assertIn(["@web-team"], owners.values())
        self.assertIn(["@orders-team"], owners.values())
        rules = {r["rule"] for r in review["risks"]}
        # The client is in another component, reached over the route, and
        # nothing in the plan keeps the route served.
        self.assertIn("no_expand_step", rules)
        self.assertIn("component_without_edits", rules)
        self.assertIn("drop", review["retest"])
        # The review does not leave a session behind.
        self.assertEqual(len(self.service._plan_sessions), 0)

        markdown = await self.service.review_plan(
            plan=[{"op": "remove", "target": names["item"]}],
            repo_url=repo,
            snapshot_id=snapshot,
            format="markdown",
        )
        text = markdown["markdown"]
        self.assertTrue(text.startswith("# Plan review: untitled plan"))
        self.assertIn("## Places the edits force to change", text)
        self.assertIn("**Scope:** every place the plan changes is listed below.", text)
        self.assertNotIn("gaps", text)
        self.assertIn(
            "- web/clients.py:4 fetch: calls item over the network "
            "(through GET /api/items/{item_id})",
            text,
        )
        self.assertNotIn("qualified_name", text)
        self.assertNotIn("pattern_matched", text)

    async def test_a_replaced_route_ships_in_waves(self):
        repo, snapshot, names = await self.write(SERVICES, contracts=True)
        opened = await self.service.open_plan(repo, snapshot_id=snapshot)
        plan = opened["session_id"]
        answer = await self.service.add_plan_edit(
            plan,
            {
                "id": "v2",
                "op": "replace",
                "target": "GET /api/items/{item_id}",
                "replacement": "GET /api/v2/items/{item_id}",
            },
        )
        self.assertIn("with GET /api/v2/items/{item_id} (new)", answer["says"])
        self.assertIn("breaks 2 places", answer["says"])
        for edit in (
            {"id": "server", "op": "change_signature", "target": names["item"]},
            {"id": "client", "op": "change_behaviour", "target": names["fetch"]},
        ):
            await self.service.add_plan_edit(plan, edit)
        review = await self.service.review_plan(session_id=plan)
        self.assertEqual(review["scope_gap"]["places"], 0)
        # The new route is not in the snapshot and nothing adds it.
        self.assertIn("no_expand_step", {r["rule"] for r in review["risks"]})
        waves = {w["name"]: w for w in review["waves"]}
        self.assertEqual(waves["expand"]["edits"], [])
        self.assertEqual(waves["migrate"]["edits"], ["client"])
        self.assertEqual(waves["migrate"]["shards"][0]["component"], "web")
        self.assertEqual(waves["contract"]["edits"], ["v2", "server"])

        await self.service.add_plan_edit(
            plan, {"id": "serve-v2", "op": "add", "target": "orders/main.py"}
        )
        review = await self.service.review_plan(session_id=plan, format="markdown")
        text = review["markdown"]
        self.assertNotIn("adds nothing to serve", text)
        self.assertIn("1. expand: serve-v2", text)
        self.assertIn("   - web: client", text)
        self.assertIn("3. contract: v2, server", text)

    async def test_deprecated_users_move_later(self):
        repo, snapshot, names = await self.write(SOURCES)
        opened = await self.service.open_plan(repo, snapshot_id=snapshot)
        answer = await self.service.add_plan_edit(
            opened["session_id"], {"op": "deprecate", "target": names["helper"]}
        )
        later = answer["to_migrate_later"]
        self.assertEqual(sum(len(g["places"]) for g in later["by_component"]), 2)
        self.assertEqual(later["tests"]["files"], ["tests/test_base.py"])
        self.assertIn("forces no place", answer["plan_now"])
        report = await self.service.check_plan(
            [{"op": "deprecate", "target": names["helper"]}],
            repo,
            snapshot_id=snapshot,
        )
        self.assertEqual(report["verdict"], "no_known_gaps")
        self.assertEqual(report["edits"][0]["to_migrate_later"]["places"], 3)
        review = await self.service.review_plan(session_id=opened["session_id"])
        self.assertEqual(review["waves"][0]["name"], "one change")

    async def test_a_session_is_reviewed_in_place(self):
        repo, snapshot, names = await self.write(SOURCES)
        opened = await self.service.open_plan(
            repo,
            snapshot_id=snapshot,
            edits=[{"op": "change_signature", "target": names["helper"]}],
        )
        review = await self.service.review_plan(session_id=opened["session_id"])
        self.assertEqual(review["scope_gap"]["places"], 3)
        self.assertEqual(review["owners"], "no workspace configured: owners not read")
        self.assertNotIn("no_expand_step", {r["rule"] for r in review["risks"]})
        self.assertIn(opened["session_id"], self.service._plan_sessions)
        self.assertNotIn("title_also_names", review)
        # A library the title named stays listed until an edit covers it,
        # even after the add answers recalled it once.
        self.service._plan_sessions[opened["session_id"]]["start"] = [
            {"package": "rpclib", "says": "library rpclib (used by 40)"}
        ]
        review = await self.service.review_plan(session_id=opened["session_id"])
        self.assertEqual(review["title_also_names"], ["library rpclib (used by 40)"])
        markdown = await self.service.review_plan(
            session_id=opened["session_id"], format="markdown"
        )
        self.assertIn("- library rpclib (used by 40)", markdown["markdown"])

    async def test_a_review_pastes_every_place_in_the_plan(self):
        repo, snapshot, names = await self.write(SOURCES)
        opened = await self.service.open_plan(
            repo,
            snapshot_id=snapshot,
            edits=[{"op": "change_signature", "target": names["helper"]}],
        )
        session = opened["session_id"]
        # Cover the forced use(), then change its behaviour: its caller is
        # left to re-test, and no place stays open.
        await self.service.add_plan_edit(
            session, {"op": "change_behaviour", "target": "app.py:3"}
        )
        await self.service.add_plan_edit(
            session, {"op": "remove", "target": "base.py:1"}
        )
        review = await self.service.review_plan(session_id=session)
        paste = review["paste"]
        # What the edits name, what they force though covered, the re-test
        # scope and the members a removal takes all stay listed.
        for name in ("helper", "use", "top", "Base", "run"):
            self.assertIn(name, paste)
        self.assertNotIn("tests/test_base.py", paste)
        markdown = await self.service.review_plan(session_id=session, format="markdown")
        self.assertIn(
            "## Every place in the plan, one line per file", markdown["markdown"]
        )


if __name__ == "__main__":
    unittest.main()
