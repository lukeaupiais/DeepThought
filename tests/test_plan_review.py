"""Reviewing a whole plan: layers, gap, components, owners and risks."""

import os
from pathlib import Path
import tempfile
import unittest

import test_plan_check
from test_plan_check import READY, SERVICES, SOURCES
from deepthought.plan_review import _owners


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
        self.assertEqual(opened["layers"]["now"], "done")
        answer = await self.service.add_plan_edit(
            plan,
            {
                "id": "route",
                "op": "change_signature",
                "target": "GET /api/items/{item_id}",
            },
        )
        self.assertEqual(answer["added"]["layer"], "services_and_contracts")
        self.assertEqual(answer["layers"]["now"], "services_and_contracts")
        self.assertEqual(answer["layers"]["services_and_contracts"]["open_places"], 2)
        answer = await self.service.add_plan_edit(
            plan, {"op": "change_signature", "target": "orders/main.py"}
        )
        self.assertEqual(answer["added"]["layer"], "components")
        self.assertEqual([i["name"] for i in answer["now_covered"]["items"]], ["item"])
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
        self.assertEqual(review["verdict"], "gaps")
        self.assertEqual(review["title"], "Drop the item route")
        self.assertEqual(review["first_unplanned_break"]["name"], "fetch")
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
        self.assertIn("## Scope gap", text)
        self.assertIn("- fetch (web/clients.py:4)", text)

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


if __name__ == "__main__":
    unittest.main()
