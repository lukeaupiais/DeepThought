import os
import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from deepthought.apps.viewer.scope_view import assemble_inside, common_dir, sibling_path

try:
    import neo4j  # noqa: F401
    import tree_sitter_java  # noqa: F401

    READY = True
except ImportError:
    READY = False

SERVICE = {
    "qualified_name": "repo::svc/pyproject.toml::python_package::component",
    "name": "svc",
    "kind": "python_package",
    "root": "svc",
    "manifest": "svc/pyproject.toml",
}
LIBRARY = {
    "qualified_name": "repo::lib/package.json::node_package::component",
    "name": "lib",
    "kind": "node_package",
    "root": "lib",
}
DEPLOYED = {
    "qualified_name": "repo::compose.yml::compose_service::lib",
    "name": "lib",
    "kind": "compose_service",
    "root": "lib",
}
FILES = [
    "svc/a/x.py",
    "svc/a/y.py",
    "svc/b/deep/z.py",
    "svc/main.py",
    "svc/pyproject.toml",
]


def code(name, file, line=1, is_file=False):
    return {
        "id": f"{file}::{name}",
        "file": file,
        "name": name,
        "line": line,
        "is_file": is_file,
    }


def link(kind, source, target, evidence="resolved", rule="r.test", at=3):
    return {
        "type": kind,
        "source": source,
        "target": target,
        "properties": {"evidence_type": evidence, "rule_id": rule, "line": at},
    }


def route(source):
    return {
        "type": "HANDLES",
        "source": source,
        "properties": {
            "evidence_type": "pattern_matched",
            "rule_id": "r.route",
            "line": 9,
        },
        "contract": {"id": "route-1", "name": "GET /z", "kind": "HttpRoute"},
    }


LINKS = [
    link("CALLS", code("x", "svc/a/x.py"), code("z", "svc/b/deep/z.py")),
    link("CALLS", code("x", "svc/a/x.py"), code("y", "svc/a/y.py")),
    link("USES_TYPE", code("main", "svc/main.py"), code("U", "lib/u.ts")),
    link(
        "IMPORTS",
        code("svc/main.py", "svc/main.py", is_file=True),
        code("lib/u.ts", "lib/u.ts", is_file=True),
    ),
    # A relationship that is not a code link is not drawn.
    link("PART_OF", code("x", "svc/a/x.py"), code("z", "svc/b/deep/z.py")),
]
MEMBERSHIPS = {"lib/u.ts": [DEPLOYED, LIBRARY]}


def boxes_of(view):
    return {
        b["id"]: (b["name"], b["kind"], b["group"], b["files"]) for b in view["boxes"]
    }


def lines_of(view):
    names = {b["id"]: b["name"] for b in view["boxes"]}
    return sorted(
        (names[line["from"]], line["reads_as"], names[line["to"]], line["links"])
        for line in view["lines"]
    )


class PathTests(unittest.TestCase):
    def test_common_dir_and_sibling(self):
        self.assertEqual(common_dir(["a/b/c.py", "a/b/d/e.py"]), "a/b")
        self.assertEqual(common_dir(["x.py", "a/y.py"]), "")
        self.assertEqual(sibling_path("svc/a", "svc/b/deep/z.py"), "svc/b")
        self.assertEqual(sibling_path("svc/a", "svc/main.py"), "svc/main.py")
        self.assertEqual(sibling_path("", "lib/u.ts"), "lib")


class FolderTests(unittest.TestCase):
    def test_component_root_shows_children_links_and_neighbours(self):
        view = assemble_inside(
            "repo",
            "rev",
            SERVICE,
            FILES,
            code_links=LINKS,
            contract_links=[route(code("z", "svc/b/deep/z.py"))],
            memberships=MEMBERSHIPS,
        )
        self.assertEqual(view["level"], "inside")
        self.assertEqual(view["scope"]["kind"], "folder")
        self.assertEqual(
            boxes_of(view),
            {
                "svc/a": ("a", "folder", "inside", 2),
                # One folder holding only a deeper folder is drawn as that one.
                "svc/b/deep": ("b/deep", "folder", "inside", 1),
                "svc/main.py": ("main.py", "file", "inside", 1),
                "svc/pyproject.toml": ("pyproject.toml", "file", "inside", 1),
                # Code in another component is drawn as its package, not its
                # deployment unit.
                LIBRARY["qualified_name"]: ("lib", "node_package", "outside", 0),
                "contracts:HttpRoute": ("HttpRoute", "HttpRoute", "contract", 0),
            },
        )
        self.assertEqual(
            lines_of(view),
            [
                ("a", "calls", "b/deep", 1),
                ("b/deep", "handles", "HttpRoute", 1),
                ("main.py", "uses types of", "lib", 2),
            ],
        )
        line = next(x for x in view["lines"] if x["to"] == LIBRARY["qualified_name"])
        self.assertEqual(line["groups"], {"TYPES": 1, "IMPORTS": 1})
        self.assertEqual(line["kind"], "TYPES")
        boxes = {b["id"]: b for b in view["boxes"]}
        self.assertEqual(boxes["svc/a"]["links_within"], 1)
        self.assertEqual(boxes["contracts:HttpRoute"]["contracts"], 1)
        self.assertEqual(
            boxes["svc/a"]["open"],
            {"component": SERVICE["qualified_name"], "path": "svc/a"},
        )
        self.assertEqual([step["name"] for step in view["trail"]], ["Services", "svc"])

    def test_a_route_is_drawn_from_the_parts_that_request_it(self):
        web = {
            "relation": "REQUESTS",
            "id": "repo::web",
            "name": "web",
            "kind": "node_package",
        }
        carried = dict(route(code("x", "svc/a/x.py")), type="CARRIES_MESSAGE")
        view = assemble_inside(
            "repo",
            "rev",
            SERVICE,
            FILES,
            contract_links=[
                route(code("z", "svc/b/deep/z.py")),
                carried,
                dict(
                    route(code("y", "svc/a/y.py")),
                    contract={"id": "route-2", "name": "GET /q", "kind": "HttpRoute"},
                ),
            ],
            ends={"route-1": [web]},
        )
        # Served to web: a line from web, named by the route. A route nobody
        # else requests keeps its contract box; carrying its types draws nothing.
        self.assertEqual(
            lines_of(view),
            [("a", "handles", "HttpRoute", 1), ("web", "requests", "b/deep", 1)],
        )
        line = next(x for x in view["lines"] if x["from"] == "repo::web")
        self.assertEqual([c["name"] for c in line["contracts"]], ["GET /z"])
        self.assertEqual(
            {b["id"]: b["group"] for b in view["boxes"]}["repo::web"], "outside"
        )

    def test_a_contract_box_names_the_other_parts_that_use_it(self):
        def table(source, relation):
            return {
                "type": relation,
                "source": source,
                "properties": {
                    "evidence_type": "resolved",
                    "rule_id": "r.sql",
                    "line": 4,
                },
                "contract": {"id": "table-1", "name": "items", "kind": "DbTable"},
            }

        worker = {
            "relation": "WRITES",
            "id": "repo::worker",
            "name": "worker",
            "kind": "python_package",
        }
        view = assemble_inside(
            "repo",
            "rev",
            SERVICE,
            FILES,
            contract_links=[
                table(code("x", "svc/a/x.py"), "READS"),
                dict(
                    table(code("y", "svc/a/y.py"), "READS"),
                    contract={"id": "table-2", "name": "logs", "kind": "DbTable"},
                ),
            ],
            ends={"table-1": [worker]},
        )
        # A table has no request/handler pair, so it keeps its contract box;
        # the box still says who else uses what is behind it.
        box = next(b for b in view["boxes"] if b["group"] == "contract")
        self.assertEqual((box["contracts"], box["also_used_by"]), (2, ["worker"]))

    def test_a_folder_draws_outside_code_as_its_nearest_sibling(self):
        view = assemble_inside(
            "repo",
            "rev",
            SERVICE,
            FILES,
            path="svc/a",
            code_links=LINKS,
            memberships=MEMBERSHIPS,
        )
        self.assertEqual(
            boxes_of(view),
            {
                "svc/a/x.py": ("x.py", "file", "inside", 1),
                "svc/a/y.py": ("y.py", "file", "inside", 1),
                "svc/b": ("b", "folder", "outside", 0),
            },
        )
        self.assertEqual(
            lines_of(view), [("x.py", "calls", "b", 1), ("x.py", "calls", "y.py", 1)]
        )
        self.assertEqual(
            [step["name"] for step in view["trail"]], ["Services", "svc", "a"]
        )

    def test_unknown_paths_and_lines_are_refused(self):
        with self.assertRaises(ValueError):
            assemble_inside("repo", "rev", SERVICE, FILES, path="svc/nowhere")
        with self.assertRaises(ValueError):
            assemble_inside("repo", "rev", SERVICE, FILES, keep_links_of="line:missing")


DECLARATIONS = [
    {"id": "svc/a/x.py::C", "name": "C", "kind": "Class", "line": 2, "parent": None},
    {
        "id": "svc/a/x.py::C.m",
        "name": "C.m",
        "kind": "Method",
        "line": 3,
        "parent": "svc/a/x.py::C",
    },
    {
        "id": "svc/a/x.py::C.n",
        "name": "C.n",
        "kind": "Method",
        "line": 5,
        "parent": "svc/a/x.py::C",
    },
    {"id": "svc/a/x.py::f", "name": "f", "kind": "Function", "line": 8, "parent": None},
]
FILE_LINKS = [
    link("CALLS", code("C.m", "svc/a/x.py", 3), code("f", "svc/a/x.py", 8), at=4),
    link("CALLS", code("C.m", "svc/a/x.py", 3), code("C.n", "svc/a/x.py", 5), at=4),
    link("READS_FIELD", code("f", "svc/a/x.py", 8), code("y", "svc/a/y.py"), at=9),
]


class DeclarationTests(unittest.TestCase):
    def test_a_file_shows_its_top_level_declarations(self):
        view = assemble_inside(
            "repo",
            "rev",
            SERVICE,
            FILES,
            path="svc/a/x.py",
            declarations=DECLARATIONS,
            code_links=FILE_LINKS,
        )
        self.assertEqual(view["scope"]["kind"], "file")
        self.assertEqual(
            lines_of(view), [("C", "calls", "f", 1), ("f", "uses data of", "y.py", 1)]
        )
        self.assertEqual(
            {b["name"]: b["group"] for b in view["boxes"]},
            {"C": "inside", "f": "inside", "y.py": "outside"},
        )
        boxes = {b["name"]: b for b in view["boxes"]}
        self.assertEqual(boxes["C"]["links_within"], 1)
        self.assertEqual(boxes["C"]["open"]["symbol"], "svc/a/x.py::C")

    def test_a_declaration_shows_what_it_contains(self):
        view = assemble_inside(
            "repo",
            "rev",
            SERVICE,
            FILES,
            path="svc/a/x.py",
            symbol="svc/a/x.py::C",
            declarations=DECLARATIONS,
            code_links=FILE_LINKS,
        )
        self.assertEqual(view["scope"]["kind"], "declaration")
        self.assertEqual(
            lines_of(view), [("C.m", "calls", "C.n", 1), ("C.m", "calls", "f", 1)]
        )
        self.assertEqual(
            {b["name"]: b["group"] for b in view["boxes"]},
            {"C.m": "inside", "C.n": "inside", "f": "outside"},
        )
        self.assertEqual(
            [step["name"] for step in view["trail"]],
            ["Services", "svc", "a", "x.py", "C"],
        )
        line = next(x for x in view["lines"] if x["to"] == "svc/a/x.py::f")
        evidence = assemble_inside(
            "repo",
            "rev",
            SERVICE,
            FILES,
            path="svc/a/x.py",
            symbol="svc/a/x.py::C",
            declarations=DECLARATIONS,
            code_links=FILE_LINKS,
            keep_links_of=line["id"],
        )
        self.assertEqual(evidence["total"], 1)
        [entry] = evidence["links"]
        self.assertEqual(
            (
                entry["source"]["name"],
                entry["at"],
                entry["target"]["name"],
                entry["target"]["line"],
            ),
            ("C.m", 4, "f", 8),
        )
        with self.assertRaises(ValueError):
            assemble_inside(
                "repo",
                "rev",
                SERVICE,
                FILES,
                path="svc/a/x.py",
                symbol="nope",
                declarations=DECLARATIONS,
            )


@unittest.skipUnless(
    READY and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j, the python extra and the java grammar",
)
class StoredInsideTests(unittest.IsolatedAsyncioTestCase):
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
        self.repo = "inside-" + uuid4().hex
        self.addAsyncCleanup(self.remove)
        with tempfile.TemporaryDirectory() as directory:
            outputs = await contract_outputs(directory, self.repo)
        self.snapshot = "rev-" + uuid4().hex
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs(outputs, self.repo, snapshot_id=self.snapshot)
        self.assertTrue(written.success, written.errors)
        self.views = SystemViews(self.manager.driver, database=self.manager.database)

    async def remove(self):
        async with self.manager.driver.session(
            database=self.manager.database
        ) as session:
            await (
                await session.run(
                    "MATCH (n {repo_url:$r}) DETACH DELETE n", r=self.repo
                )
            ).consume()

    async def test_component_file_and_declaration_views(self):
        web = self.repo + "::web/pom.xml::maven_module::component"
        view = await self.views.inside(self.repo, self.snapshot, web)
        names = {b["id"]: b["name"] for b in view["boxes"]}
        self.assertIn("src/main/java/w", names.values())
        [line] = [x for x in view["lines"] if x["kind"] == "CONTRACT"]
        self.assertEqual(
            (names[line["from"]], line["reads_as"]), ("src/main/java/w", "requests")
        )
        self.assertEqual([c["name"] for c in line["contracts"]], ["GET /stats/latest"])
        evidence = await self.views.inside(
            self.repo, self.snapshot, web, line=line["id"]
        )
        self.assertEqual(
            [(e["source"]["file"], e["at"]) for e in evidence["links"]],
            [
                ("web/src/main/java/w/StatsReader.java", 5),
                ("web/src/main/java/w/StatsReader.java", 6),
            ],
        )
        file_view = await self.views.inside(
            self.repo, self.snapshot, web, path="web/src/main/java/w/StatsReader.java"
        )
        [reader] = [b for b in file_view["boxes"] if b["group"] == "inside"]
        self.assertEqual(reader["name"], "StatsReader")
        inside = await self.views.inside(
            self.repo,
            self.snapshot,
            web,
            path="web/src/main/java/w/StatsReader.java",
            symbol=reader["open"]["symbol"],
        )
        self.assertEqual(inside["scope"]["kind"], "declaration")
        self.assertTrue(any(b["group"] == "inside" for b in inside["boxes"]))
        with self.assertRaises(ValueError):
            await self.views.inside(self.repo, self.snapshot, "missing")

    async def test_a_file_and_line_locate_their_box(self):
        located = await self.views.locate(
            self.repo, self.snapshot, "web/src/main/java/w/StatsReader.java", 5
        )
        self.assertEqual(
            located["component"], self.repo + "::web/pom.xml::maven_module::component"
        )
        self.assertIn("StatsReader", located["box"])
        with self.assertRaises(ValueError):
            await self.views.locate(self.repo, self.snapshot, "nowhere.java")


class PlanMarkTests(unittest.TestCase):
    def test_plan_places_are_counted_on_their_boxes(self):
        marks = [
            {"role": "edit", "endpoint": code("z", "svc/b/deep/z.py")},
            {"role": "gap", "endpoint": code("x", "svc/a/x.py")},
            {"role": "gap", "endpoint": code("y", "svc/a/y.py")},
            {"role": "covered", "endpoint": code("U", "lib/u.ts")},
            # A place with no file (an external declaration) is not drawn.
            {"role": "gap", "endpoint": {"id": "ext", "file": None}},
        ]
        view = assemble_inside(
            "repo", "rev", SERVICE, FILES, memberships=MEMBERSHIPS, marks=marks
        )
        self.assertEqual(
            view["marks"],
            {
                LIBRARY["qualified_name"]: {"covered": 1},
                "svc/a": {"gap": 2},
                "svc/b/deep": {"edit": 1},
            },
        )
        self.assertNotIn("marks", assemble_inside("repo", "rev", SERVICE, FILES))
