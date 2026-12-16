import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from deepthought.apps.viewer.plan_view import (
    plan_notes,
    planned_boxes,
    graph_plan_entry,
    graph_plan_id,
    graph_plan_places,
    overlay_places,
    graph_plan_summary,
    plan_files,
    plan_places,
    plan_summary,
    read_diff,
    read_plan,
    review_places,
)

try:
    import neo4j  # noqa: F401
    import tree_sitter_java  # noqa: F401

    READY = True
except ImportError:
    READY = False

REPORT = {
    "verdict": "gaps",
    "summary": "The plan's edits force 1 more place(s) to change.",
    "title": "Rename",
    "edits": [
        {
            "id": "e1",
            "op": "rename",
            "status": "checked",
            "resolved": {
                "name": "f",
                "qualified_name": "q::f",
                "kind": "Function",
                "file": "a.py",
                "line": 3,
            },
        },
        {"id": "e2", "op": "rename", "status": "unknown_target", "target": "nope"},
    ],
    "scope_gap": {
        "places": 1,
        "truncated": False,
        "items": [
            {
                "name": "g",
                "qualified_name": "q::g",
                "kind": "Function",
                "file": "b.py",
                "lines": [9, 12],
                "evidence_type": "resolved",
                "needed_by": ["e1"],
            }
        ],
    },
    "covered": {
        "places": 1,
        "truncated": False,
        "items": [
            {
                "name": "h",
                "qualified_name": "q::h",
                "kind": "Function",
                "file": "c.py",
                "declared_at": 4,
                "evidence_type": "resolved",
                "needed_by": ["e1"],
                "covered_by": ["e3"],
            }
        ],
    },
}


class GraphPlanTests(unittest.TestCase):
    EXPORT = {
        "plan": "plan-1",
        "intent": "Split the store",
        "snapshot": "s1",
        "branch": "main",
        "steps": [{"step_id": "s-1"}, {"step_id": "s-2"}],
        "places": [
            {
                "file": "a.go",
                "line": 3,
                "name": "A",
                "kind": "step",
                "verdict": "change",
                "reason": "",
                "steps": ["s-1"],
            },
            {
                "file": "b.go",
                "line": 9,
                "name": "B",
                "kind": "retest",
                "verdict": "not_affected",
                "reason": "reads only",
                "steps": ["s-1"],
            },
            {
                "file": "c.go",
                "line": None,
                "name": None,
                "kind": "forced",
                "verdict": "open",
                "reason": "",
                "steps": ["s-2"],
            },
        ],
    }

    def test_graph_names_stand_for_plan_ids(self):
        self.assertEqual(graph_plan_id("graph:plan-1"), "plan-1")
        self.assertIsNone(graph_plan_id("route"))
        self.assertIsNone(graph_plan_id("graph:"))

    def test_the_accepted_branch_is_shown_when_there_is_one(self):
        row = {
            "plan_id": "plan-1",
            "title": "T",
            "snapshot": "s1",
            "branches": [
                {"branch": "draft", "head": "c-2", "seq": 2},
                {"branch": "main", "head": "c-1", "seq": 1},
            ],
        }
        entry = graph_plan_entry(row)
        self.assertEqual(
            (entry["name"], entry["branch"], entry["head"]),
            ("graph:plan-1", "main", "c-1"),
        )
        empty = graph_plan_entry({"plan_id": "p", "branches": [{"branch": None}]})
        self.assertIsNotNone(empty["error"])

    def test_each_place_is_drawn_with_its_decision(self):
        places = graph_plan_places(self.EXPORT)
        self.assertEqual(
            [p["role"] for p in places], ["change", "not_affected", "open"]
        )
        self.assertEqual(places[1]["reason"], "reads only")
        self.assertTrue(places[2]["endpoint"]["is_file"])
        summary = graph_plan_summary("graph:plan-1", self.EXPORT, places, "s2")
        self.assertEqual(
            summary["places"], {"change": 1, "covered": 0, "not_affected": 1, "open": 1}
        )
        self.assertEqual(summary["steps"], 2)
        self.assertTrue(summary["other_snapshot"])


class PlanFileTests(unittest.TestCase):
    def test_plans_are_the_json_files_of_one_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "one.json").write_text(
                json.dumps({"title": "One", "edits": [{}]})
            )
            Path(directory, "two.json").write_text("[{}, {}]")
            Path(directory, "bad.json").write_text("{")
            Path(directory, "notes.txt").write_text("x")
            Path(directory, "nested").mkdir()
            Path(directory, "nested", "deep.json").write_text("[]")
            listed = {p["name"]: p for p in plan_files(directory)}
            self.assertEqual(sorted(listed), ["bad", "one", "two"])
            self.assertEqual(
                (listed["one"]["title"], listed["one"]["edits"]), ("One", 1)
            )
            self.assertEqual(listed["two"]["edits"], 2)
            self.assertIsNotNone(listed["bad"]["error"])
            self.assertIn("One", read_plan(directory, "one"))
            # A request can only name a listed plan, never a path.
            for name in ("../one", "nested/deep", "notes", "/etc/passwd", None):
                with self.assertRaises(ValueError):
                    read_plan(directory, name)
        self.assertEqual(plan_files(None), [])
        with self.assertRaises(ValueError):
            read_plan(None, "one")

    def test_a_checked_plan_becomes_places_and_a_summary(self):
        places = plan_places(REPORT)
        self.assertEqual(
            [
                (p["role"], p["file"], p["line"], p["edits"], p["endpoint"]["id"])
                for p in places
            ],
            [
                ("edit", "a.py", 3, ["e1"], "q::f"),
                ("gap", "b.py", 9, ["e1"], "q::g"),
                ("covered", "c.py", 4, ["e3"], "q::h"),
            ],
        )
        summary = plan_summary("rename", REPORT)
        self.assertNotIn("review", summary)
        self.assertEqual(summary["places"], {"edit": 1, "gap": 1, "covered": 1})
        self.assertEqual((summary["verdict"], summary["complete"]), ("gaps", True))


class ReviewTests(unittest.TestCase):
    def test_a_diff_beside_a_plan_makes_it_a_review(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "a.json").write_text('{"edits": []}')
            Path(directory, "b.json").write_text('{"edits": []}')
            Path(directory, "b.patch").write_text("--- a/x\n")
            self.assertEqual(
                [(p["name"], p["review"]) for p in plan_files(directory)],
                [("a", False), ("b", True)],
            )
            self.assertIsNone(read_diff(directory, "a"))
            self.assertEqual(read_diff(directory, "b"), "--- a/x\n")
            with self.assertRaises(ValueError):
                read_diff(directory, "../b")

    def test_review_places_split_what_the_change_did(self):
        review = {
            "verdict": "diverges",
            "edits": [
                {"id": "e1", "status": "done"},
                {"id": "e2", "status": "not_done"},
            ],
            "planned_not_done": {"count": 1},
            "done_not_planned": {
                "count": 2,
                "items": [
                    {"name": "g", "file": "b.py", "changed_lines": [4, 6]},
                    {"name": "h", "file": "c.py", "in_plan_scope": True},
                ],
            },
            "users_left_unchanged": {
                "count": 1,
                "items": [{"name": "k", "file": "d.py", "lines": [9]}],
            },
        }
        checked = {
            "edits": [
                {"id": "e1", "resolved": {"name": "f", "file": "a.py", "line": 2}},
                {"id": "e2", "resolved": {"name": "m", "file": "e.py", "line": 1}},
            ]
        }
        places = review_places(checked, review)
        self.assertEqual(
            [(p["role"], p["name"], p["line"]) for p in places],
            [
                ("done", "f", 2),
                ("missing", "m", 1),
                ("unplanned", "g", 4),
                ("done", "h", None),
                ("missing", "k", 9),
            ],
        )
        summary = plan_summary("p", REPORT, review)["review"]
        self.assertEqual(
            summary["places"],
            {"done": 2, "missing": 2, "unplanned": 1},
        )


@unittest.skipUnless(
    READY and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j, the python extra and the java grammar",
)
class StoredPlanTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from deepthought.storage.graph import Neo4jConnectionManager, setup_schema
        from deepthought.analysis.engine.write_coordinator import WriteCoordinator
        from deepthought.apps.viewer.system_view import SystemViews
        from test_components import contract_outputs

        self.manager = Neo4jConnectionManager(
            os.environ["DEEPTHOUGHT_NEO4J_URI"],
            os.environ.get("DEEPTHOUGHT_NEO4J_USER", "neo4j"),
            os.environ["DEEPTHOUGHT_NEO4J_PASSWORD"],
            database=os.environ.get("DEEPTHOUGHT_NEO4J_DATABASE", "neo4j"),
        )
        await self.manager.connect()
        self.addAsyncCleanup(self.manager.close)
        await setup_schema(self.manager.driver, database=self.manager.database)
        self.repo = "plan-" + uuid4().hex
        self.addAsyncCleanup(self.remove)
        with tempfile.TemporaryDirectory() as directory:
            outputs = await contract_outputs(directory, self.repo)
        self.snapshot = "rev-" + uuid4().hex
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs(outputs, self.repo, snapshot_id=self.snapshot)
        self.assertTrue(written.success, written.errors)
        self.plans = tempfile.TemporaryDirectory()
        self.addCleanup(self.plans.cleanup)
        Path(self.plans.name, "route.json").write_text(
            json.dumps(
                {
                    "title": "Change the stats route",
                    "edits": [
                        {
                            "op": "change_signature",
                            "target": "GET /stats/latest",
                        }
                    ],
                }
            )
        )
        self.views = SystemViews(
            self.manager.driver, database=self.manager.database, plans=self.plans.name
        )

    async def remove(self):
        async with self.manager.driver.session(
            database=self.manager.database
        ) as session:
            await (
                await session.run(
                    "MATCH (n {repo_url:$r}) DETACH DELETE n", r=self.repo
                )
            ).consume()

    async def test_a_plan_is_drawn_on_the_service_map_and_inside(self):
        self.assertEqual([p["name"] for p in self.views.plans()], ["route"])
        plan = await self.views.plan(self.repo, self.snapshot, "route")
        report = plan["report"]
        self.assertEqual(report["title"], "Change the stats route")
        roles = {(p["role"], p["file"]) for p in plan["places"]}
        self.assertIn(("edit", "stats/src/main/java/s/StatsController.java"), roles)
        gaps = {p["file"] for p in plan["places"] if p["role"] == "gap"}
        self.assertIn("web/src/main/java/w/StatsReader.java", gaps)

        view = await self.views.service_map(self.repo, self.snapshot, plan="route")
        names = {b["id"]: b["name"] for b in view["boxes"]}
        marks = {names[k]: v for k, v in view["marks"].items()}
        self.assertEqual(marks["stats"].get("edit"), 1)
        self.assertGreaterEqual(marks["web"].get("gap", 0), 1)
        self.assertEqual(view["plan"]["verdict"], report["verdict"])

        web = self.repo + "::web/pom.xml::maven_module::component"
        inside = await self.views.inside(self.repo, self.snapshot, web, plan="route")
        names = {b["id"]: b["name"] for b in inside["boxes"]}
        marked = {names[k]: v for k, v in inside["marks"].items()}
        self.assertGreaterEqual(marked["src/main/java/w"].get("gap", 0), 1)
        self.assertEqual(marked["stats"]["edit"], 1)
        with self.assertRaises(ValueError):
            await self.views.plan(self.repo, self.snapshot, "../route")

    async def test_a_diff_beside_the_plan_is_reviewed_against_it(self):
        Path(self.plans.name, "route.diff").write_text(REVIEWED_DIFF)
        self.assertTrue(self.views.plans()[0]["review"])
        plan = await self.views.plan(self.repo, self.snapshot, "route")
        self.assertEqual(plan["review"]["verdict"], "diverges")
        roles = {(p["role"], p["file"], p["name"]) for p in plan["places"]}
        self.assertIn(
            ("done", "stats/src/main/java/s/StatsController.java", "GET /stats/latest"),
            roles,
        )
        self.assertIn(
            ("done", "web/src/main/java/w/StatsReader.java", "StatsReader.read"),
            roles,
        )
        self.assertIn(
            ("missing", "web/src/main/java/w/StatsReader.java", "StatsReader.again"),
            roles,
        )
        self.assertNotIn("unplanned", {p["role"] for p in plan["places"]})

        view = await self.views.service_map(self.repo, self.snapshot, plan="route")
        names = {b["id"]: b["name"] for b in view["boxes"]}
        marks = {names[k]: v for k, v in view["marks"].items()}
        self.assertEqual(marks["stats"]["done"], 1)
        self.assertEqual(marks["web"]["done"], 1)
        self.assertGreaterEqual(marks["web"]["missing"], 1)
        review = view["plan"]["review"]
        self.assertEqual(review["places"]["done"], 2)


REVIEWED_DIFF = """\
--- a/stats/src/main/java/s/StatsController.java
+++ b/stats/src/main/java/s/StatsController.java
@@ -6 +6 @@
-  public String latest() { return ""; }
+  public String latest(int count) { return ""; }
--- a/web/src/main/java/w/StatsReader.java
+++ b/web/src/main/java/w/StatsReader.java
@@ -5 +5 @@
-  public String read() { return rest.getForObject("http://stats/stats/latest", String.class); }
+  public String read() { return rest.getForObject("http://stats/stats/latest?count=1", String.class); }
"""


class OverlayPlacesTests(unittest.TestCase):
    """A plan's proposed code reads the same for every move and language."""

    NODE = {"name": "f", "qualified_name": "r::a/x.py::f", "file": "a/x.py", "line": 3}
    OTHER = {"name": "g", "qualified_name": "r::b/y.go::g", "file": "b/y.go", "line": 9}

    def test_new_code_with_nowhere_to_go_is_a_part_of_its_own(self):
        overlay = [
            {
                "step": "e1",
                "op": "add",
                "name": "Quote",
                "target": "svc/pricing/",
                "anchor": None,
                "links": [],
            },
            {
                "step": "e2",
                "op": "link",
                "node": self.NODE,
                "anchor": "a/x.py",
                "links": [{"type": "REQUESTS", "to": "Quote", "resolved": "proposed"}],
            },
        ]
        places, lines = overlay_places(overlay)
        self.assertEqual(places[0]["new_part"], "pricing")
        self.assertEqual(lines[0]["to"]["new_part"], "pricing")
        self.assertEqual(
            planned_boxes(places, lines), [{"id": "planned:pricing", "name": "pricing"}]
        )

    def test_a_change_to_existing_code_opens_that_code(self):
        overlay = [
            {
                "step": "e1",
                "op": "modify",
                "node": self.NODE,
                "anchor": "a/x.py",
                "note": "take the open transaction",
                "links": [],
            },
            {
                "step": "e2",
                "op": "add",
                "name": "h",
                "node": self.NODE,
                "anchor": "a/x.py",
                "links": [],
            },
        ]
        places, _ = overlay_places(overlay)
        changed, added = places
        self.assertEqual((changed["file"], changed["line"]), ("a/x.py", 3))
        self.assertEqual(changed["reason"], "take the open transaction")
        # New code has no line yet.
        self.assertIsNone(added["line"])

    def test_a_plan_layer_reads_as_places(self):
        from deepthought.apps.viewer.plan_view import (
            layer_places,
            plan_decisions,
            plan_notes,
        )

        node = lambda key, role, file, line, **kw: {  # noqa: E731
            "key": key,
            "role": role,
            "name": key,
            "file": file,
            "line": line,
            **kw,
        }
        diff = {
            "nodes": [
                node("f", "changed", "a/x.py", 3, change="modify signature"),
                node("g", "deleted", "a/x.py", 9),
                node("h", "added", "b/y.go", None),
                node("i", "changed", "c/z.ts", 5, verdict="change"),
                node("j", "changed", "c/z.ts", 7, verdict="covered"),
                node("k", "added", None, None),
            ],
            "links": [
                {"from_key": "f", "to_key": "h", "type": "CALLS", "role": "added"}
            ],
            "decisions": [
                {
                    "id": "d1",
                    "title": "Keep the old route",
                    "status": "open",
                    "about": ["f", "i"],
                }
            ],
        }
        places, lines = layer_places(diff)
        self.assertEqual(
            [(p["role"], p["file"], p.get("line"), p.get("new_part")) for p in places],
            [
                ("changed", "a/x.py", 3, None),
                ("removed", "a/x.py", 9, None),
                ("added", "b/y.go", None, None),
                ("change", "c/z.ts", 5, None),
                ("added", None, None, "k"),
                ("decision", "a/x.py", 3, None),
                ("decision", "c/z.ts", 5, None),
            ],
        )
        self.assertEqual(len(lines), 1)
        self.assertEqual(
            (lines[0]["from"]["file"], lines[0]["to"]["file"], lines[0]["new_to"]),
            ("a/x.py", "b/y.go", True),
        )
        placed = [("box:" + (p["file"] or "new")[0], p) for p in places]
        self.assertEqual(
            plan_decisions(placed),
            [
                {
                    "id": "d1",
                    "title": "Keep the old route",
                    "status": "open",
                    "text": None,
                    "about": ["box:a", "box:c"],
                }
            ],
        )
        # A decision is drawn as its own note, never counted with the code.
        notes = plan_notes(placed)
        self.assertNotIn(
            "decision", {n["role"] for box in notes.values() for n in box["notes"]}
        )

    def test_one_kind_does_not_fill_a_box_s_notes(self):
        placed = [("b", {"role": "removed", "name": f"r{i}"}) for i in range(9)]
        placed += [
            ("b", {"role": "changed", "name": "c"}),
            ("b", {"role": "added", "name": "a"}),
        ]
        notes = plan_notes(placed)["b"]
        self.assertEqual(notes["total"], 11)
        self.assertEqual(
            [n["role"] for n in notes["notes"][:3]], ["removed", "added", "changed"]
        )

    def test_a_decision_and_an_edit_of_the_same_code_count_once(self):
        from deepthought.apps.viewer.plan_view import one_change_each

        places = [
            {"role": "change", "file": "a/x.py", "line": 3, "name": "m.f"},
            {"role": "change", "file": "a/x.py", "line": 9, "name": "m.g"},
            {"role": "open", "file": "a/x.py", "line": 3, "name": "m.f"},
        ]
        planned = [{"role": "changed", "file": "a/x.py", "line": 3, "name": "f"}]
        kept = one_change_each(places, planned)
        self.assertEqual(
            [(p["role"], p["line"]) for p in kept],
            [("change", 9), ("open", 3), ("changed", 3)],
        )

    def test_notes_on_a_box_put_changes_before_decisions(self):
        notes = plan_notes(
            [
                (
                    "b",
                    {
                        "role": "covered",
                        "name": "pkg.h",
                        "reason": "handled",
                        "file": "x",
                        "line": 1,
                    },
                ),
                ("b", {"role": "open", "name": "pkg.Svc/Get", "file": "y", "line": 2}),
                ("b", {"role": "changed", "name": "pkg.edit", "file": "z", "line": 3}),
                (None, {"role": "open", "name": "z"}),
            ]
        )
        self.assertEqual(notes["b"]["total"], 3)
        listed = notes["b"]["notes"][1:]
        self.assertEqual(notes["b"]["notes"][0]["role"], "changed")
        self.assertEqual([n["role"] for n in listed], ["open", "covered"])
        self.assertEqual(listed[0]["name"], "Get")
        self.assertEqual(listed[1]["reason"], "handled")

    def test_a_place_a_step_names_comes_before_one_it_reaches(self):
        notes = plan_notes(
            [
                ("b", {"role": "open", "name": "a", "kind": "retest"}),
                ("b", {"role": "open", "name": "z", "kind": "step"}),
            ]
        )
        self.assertEqual([n["name"] for n in notes["b"]["notes"]], ["z", "a"])

    def test_a_test_comes_after_code_that_runs(self):
        notes = plan_notes(
            [
                (
                    "b",
                    {
                        "role": "open",
                        "name": "Bench",
                        "file": "p/x_test.go",
                        "kind": "step",
                    },
                ),
                (
                    "b",
                    {
                        "role": "open",
                        "name": "Serve",
                        "file": "p/x.go",
                        "kind": "retest",
                    },
                ),
            ]
        )
        self.assertEqual([n["name"] for n in notes["b"]["notes"]], ["Serve", "Bench"])
        self.assertNotIn(None, notes)

    def test_each_move_is_drawn_where_its_code_lives(self):
        overlay = [
            {
                "step": "e1",
                "op": "remove",
                "node": self.NODE,
                "anchor": "a/x.py",
                "links": [],
            },
            {
                "step": "e2",
                "op": "modify",
                "aspect": "signature",
                "node": self.OTHER,
                "anchor": "b/y.go",
                "links": [],
            },
            {
                "step": "e3",
                "op": "replace",
                "node": self.NODE,
                "anchor": "a/x.py",
                "to": "h",
                "to_is_new": True,
                "links": [],
            },
            {
                "step": "e4",
                "op": "add",
                "name": "n",
                "node": None,
                "anchor": "a/z.py",
                "links": [],
            },
            {
                "step": "e5",
                "op": "add",
                "name": "lost",
                "node": None,
                "anchor": None,
                "links": [],
            },
        ]
        places, lines = overlay_places(overlay)
        self.assertEqual(
            [(p["role"], p["file"]) for p in places],
            [
                ("removed", "a/x.py"),
                ("changed", "b/y.go"),
                ("removed", "a/x.py"),
                ("added", "a/x.py"),
                ("added", "a/z.py"),
                ("added", None),
            ],
        )
        # New code with nowhere to go yet is a part of its own, named by it.
        self.assertEqual(places[-1]["new_part"], "lost")
        self.assertTrue(places[-2]["endpoint"]["is_file"])
        self.assertEqual(lines, [])

    def test_links_join_code_and_proposed_code(self):
        overlay = [
            {
                "step": "e1",
                "op": "add",
                "name": "n",
                "node": None,
                "anchor": "a/z.py",
                "links": [],
            },
            {
                "step": "e2",
                "op": "link",
                "node": self.OTHER,
                "anchor": "b/y.go",
                "links": [{"type": "CALLS", "to": "n", "resolved": "proposed"}],
            },
            {
                "step": "e3",
                "op": "unlink",
                "node": self.OTHER,
                "anchor": "b/y.go",
                "links": [{"type": "READS", "to": "f", "resolved": self.NODE}],
            },
            {
                "step": "e4",
                "op": "link",
                "node": self.OTHER,
                "anchor": "b/y.go",
                "links": [{"type": "CALLS", "to": "gone", "resolved": None}],
            },
        ]
        _, lines = overlay_places(overlay)
        self.assertEqual(
            [
                (
                    x["from"]["file"],
                    x["to"]["file"],
                    x["type"],
                    x["removes"],
                    x["new_to"],
                )
                for x in lines
            ],
            [
                ("b/y.go", "a/z.py", "CALLS", False, True),
                ("b/y.go", "a/x.py", "READS", True, False),
            ],
        )


class FieldPlanTests(unittest.TestCase):
    def test_a_plan_sits_on_the_field_or_the_part_its_code_is_in(self):
        import asyncio

        from deepthought.apps.viewer.system_view import SystemViews

        views = SystemViews(None)

        async def path(repo, snapshot, start, line=None):
            return {"boxes": [{"id": "f:total"}, {"id": "c:orders"}], "lines": []}

        async def marks(repo, snapshot, plan):
            places = [
                {"id": "f:total", "role": "change", "name": "Order.total"},
                {"id": "m:sum", "role": "open", "name": "sum", "file": "o/a.go"},
                {"id": "m:far", "role": "open", "name": "far", "file": "x/b.go"},
            ]
            return {"title": "Make totals exact"}, places, []

        async def homes(repo, snapshot, files):
            return {"o/a.go": [{"qualified_name": "c:orders"}]}

        views._field_path, views._plan_marks, views._homes = path, marks, homes
        view = asyncio.run(views.field_path("r", "s", "f:total", plan="graph:p"))
        self.assertEqual(
            view["marks"], {"c:orders": {"open": 1}, "f:total": {"change": 1}}
        )
        self.assertEqual(view["plan_notes"]["c:orders"]["notes"][0]["name"], "sum")
        self.assertEqual(view["plan"]["title"], "Make totals exact")
        # An evidence read stays as it is.
        plain = asyncio.run(views.field_path("r", "s", "f:total", line="l1"))
        self.assertNotIn("marks", plain)

    def test_a_graph_plan_with_a_layer_is_drawn_from_the_layer(self):
        import asyncio
        from unittest import mock

        from deepthought.planning import loop as plan_loop
        from deepthought.apps.viewer.system_view import SystemViews

        views = SystemViews(None)
        export = {
            "intent": "Split totals",
            "branch": "draft",
            "places": [
                {"verdict": "change", "file": "a/x.py", "line": 3, "name": "f"},
                {"verdict": None, "file": "b/y.py", "line": 1, "name": "u"},
            ],
            "overlay": [{"op": "add", "name": "ignored"}],
            "layer": {
                "nodes": [
                    {
                        "key": "f",
                        "role": "changed",
                        "name": "f",
                        "file": "a/x.py",
                        "line": 3,
                        "verdict": "change",
                    },
                    {"key": "g", "role": "deleted", "name": "g"},
                ],
                "links": [],
                "decisions": [
                    {
                        "id": "d1",
                        "title": "Keep g's callers",
                        "status": "open",
                        "about": ["g"],
                    }
                ],
            },
        }

        async def graph_plans(repo):
            return [{"name": "graph:p", "branch": "draft", "head": "h1", "error": None}]

        async def name_parts(repo, snapshot, places):
            for p in places:
                p["component"] = p["component_name"] = None

        async def rows(query, repo, snapshot, **params):
            self.assertEqual(params["keys"], ["g"])
            return [{"key": "g", "name": "g", "file": "a/x.py", "line": 9}]

        views.graph_plans, views._name_parts, views._rows = (
            graph_plans,
            name_parts,
            rows,
        )
        views._plans_service = lambda: None

        async def fake_export(service, plan_id, branch):
            return export

        with (
            mock.patch.object(plan_loop, "export_plan", fake_export),
            mock.patch.object(plan_loop, "_plans", lambda service: {}),
        ):
            key = asyncio.run(views._graph_plan("r", "s", "graph:p", "p"))
        report, _, places = views._checked[key]
        planned, lines = views._planned[key[:3]]
        self.assertEqual([p["role"] for p in places], ["change", "open"])
        # Decided-to-change places are drawn from the layer, not twice.
        _, marked, _ = asyncio.run(views._plan_marks("r", "s", "graph:p"))
        self.assertEqual(
            sorted(p["role"] for p in marked),
            ["change", "decision", "open", "removed"],
        )
        self.assertEqual(report["summary"]["places"]["change"], 1)
        self.assertEqual(
            [(p["role"], p["file"], p["line"]) for p in planned],
            [
                ("change", "a/x.py", 3),
                ("removed", "a/x.py", 9),
                ("decision", "a/x.py", 9),
            ],
        )
        self.assertEqual(report["overlay"], [])
