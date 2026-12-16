"""The service map and line evidence the system viewer draws."""

import asyncio
import importlib.util
import json
import os
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from deepthought.apps.viewer.flows.journey import assemble_journey
from deepthought.apps.viewer.maps.system import (
    VIEW_FORMAT,
    SystemViews,
    assemble_service_map,
    line_id,
    parsed_declarations,
    strongest,
)
from deepthought.apps.viewer.server import ViewServer
from deepthought.apps.viewer.source import read_source, source_roots

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec("neo4j")
JAVA = importlib.util.find_spec("tree_sitter_java")


def component(name, kind="node_package", files=1, root=None):
    return {
        "qualified_name": "repo::" + name,
        "display_name": name,
        "kind": kind,
        "root": root if root is not None else name,
        "manifest": name + "/manifest",
        "files": files,
    }


def link(kind, source, target, evidence, rule, **properties):
    return {
        "type": kind,
        "source": "repo::" + source,
        "target": "repo::" + target,
        "properties": {"evidence_type": evidence, "rule_id": rule, **properties},
    }


class AssembleTests(unittest.TestCase):
    def test_links_of_one_kind_and_direction_make_one_line(self):
        view = assemble_service_map(
            "repo",
            "rev",
            [component("web"), component("api"), component("lone")],
            [
                link(
                    "USES_CONTRACT_OF",
                    "web",
                    "api",
                    "pattern_matched",
                    "r.a",
                    contract="repo::api/x::route::1",
                ),
                link(
                    "USES_CONTRACT_OF",
                    "web",
                    "api",
                    "pattern_matched",
                    "r.a",
                    contract="repo::api/x::route::2",
                ),
                link("REQUIRES", "web", "api", "name_matched", "r.b"),
                link("REQUIRES", "web", "api", "resolved", "r.c"),
                # A link to a component outside the view is counted, not drawn.
                link("REQUIRES", "web", "gone", "resolved", "r.c"),
                # Relationships that are not component links are not drawn.
                link("PART_OF", "web", "api", "resolved", "r.d"),
            ],
            {
                "repo::api/x::route::1": {"name": "GET /b", "kind": "HttpRoute"},
                "repo::api/x::route::2": {"name": "GET /a", "kind": "HttpRoute"},
            },
        )
        self.assertEqual(view["format"], VIEW_FORMAT)
        self.assertEqual([b["name"] for b in view["boxes"]], ["api", "lone", "web"])
        self.assertEqual(
            [
                (
                    line["kind"],
                    line["links"],
                    line["evidence_type"],
                    line["evidence_counts"],
                    line["rules"],
                )
                for line in view["lines"]
            ],
            [
                (
                    "REQUIRES",
                    2,
                    "resolved",
                    {"name_matched": 1, "resolved": 1},
                    ["r.b", "r.c"],
                ),
                (
                    "USES_CONTRACT_OF",
                    2,
                    "pattern_matched",
                    {"pattern_matched": 2},
                    ["r.a"],
                ),
            ],
        )
        self.assertEqual(
            [c["name"] for c in view["lines"][1]["contracts"]], ["GET /a", "GET /b"]
        )
        self.assertEqual(
            view["lines"][0]["id"], line_id("REQUIRES", "repo::web", "repo::api")
        )
        self.assertEqual(view["summary"]["unconnected_boxes"], 1)
        self.assertEqual(view["summary"]["links_left_out"], 2)

    def test_deployment_units_are_grouped_apart_from_packages(self):
        view = assemble_service_map(
            "repo",
            "rev",
            [component("api"), component("api-svc", kind="compose_service")],
            [],
            {},
        )
        self.assertEqual(
            {b["name"]: b["group"] for b in view["boxes"]},
            {"api": "package", "api-svc": "deployment"},
        )

    def test_boxes_of_one_name_and_kind_say_so(self):
        first = component("pay", kind="compose_service", root="pay")
        second = {**component("pay", kind="compose_service"), "qualified_name": "x"}
        view = assemble_service_map(
            "repo", "rev", [first, second, component("pay")], [], {}
        )
        self.assertEqual(
            [(b["kind"], b["shared_name"]) for b in view["boxes"]],
            [
                ("compose_service", True),
                ("compose_service", True),
                ("node_package", False),
            ],
        )

    def test_strongest_evidence(self):
        self.assertEqual(
            strongest({"name_matched": 3, "pattern_matched": 1}), "pattern_matched"
        )
        self.assertEqual(strongest({}), "unknown")


class InsideCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_keeps_inside_views_of_a_snapshot_but_not_plan_marks(self):
        calls = []

        class Counted(SystemViews):
            async def _inside(self, *args):
                calls.append(args)
                return {"boxes": [{"id": args[3] or "root"}]}

        views = Counted(driver=None)
        first = await views.inside("r", "s", "c", path="a")
        first["boxes"].clear()
        again = await views.inside("r", "s", "c", path="a")
        self.assertEqual(again, {"boxes": [{"id": "a"}]})
        self.assertEqual(len(calls), 1)
        await views.inside("r", "s", "c", path="a", plan="p")
        await views.inside("r", "s", "c", path="a", plan="p")
        self.assertEqual(len(calls), 3)
        for n in range(SystemViews.INSIDE_VIEWS_KEPT + 1):
            await views.inside("r", "s", "c", path=f"p{n}")
        await views.inside("r", "s", "c", path="a")
        self.assertEqual(len(calls), 3 + SystemViews.INSIDE_VIEWS_KEPT + 2)


class ImpactCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_keeps_the_impact_walk_of_a_declaration(self):
        from unittest import mock

        walks = []

        async def walk(service, subject, *args, **kwargs):
            walks.append(subject)
            return {"entry_points": [], "complete": True}

        class Here(SystemViews):
            async def _lens_here(self, repo_url, snapshot_id, path, line):
                return {"id": f"{path}#{line}", "name": "f", "file": path, "line": line}

        views = Here(driver=None)
        with mock.patch("deepthought.query.blast_radius.blast_radius", walk):
            first = await views.lens_impact("r", "s", "a.go", 3)
            again = await views.lens_impact("r", "s", "a.go", 3)
            await views.lens_impact("r", "s", "a.go", 9)
        self.assertEqual(first, again)
        self.assertEqual(walks, ["a.go#3", "a.go#9"])


class FakeViews:
    async def repositories(self):
        return [{"repo_url": "repo", "snapshot_id": "rev"}]

    async def service_map(self, repo, snapshot, plan=None):
        return {"repo": repo, "snapshot": snapshot} | ({"plan": plan} if plan else {})

    def plans(self):
        return [{"name": "p"}]

    async def plan(self, repo, snapshot, name):
        if name != "p":
            raise ValueError("no such plan")
        return {"name": name}

    async def line_evidence(self, repo, snapshot, kind, source, target):
        if kind == "NOPE":
            raise ValueError("kind must be one of ...")
        return {"line": [kind, source, target]}

    async def locate(self, repo, snapshot, path, line=None):
        return {"located": [path, line]}

    async def source(self, repo, snapshot, path, first=None, last=None):
        return {"source": [path, first, last]}

    async def source_links(self, repo, snapshot, path):
        return {"links": [path]}

    async def search(self, repo, snapshot, text):
        return {"search": [repo, snapshot, text]}

    async def inside(
        self, repo, snapshot, component, path=None, symbol=None, line=None
    ):
        return {"at": [component, path, symbol, line]}

    async def lens(self, repo, snapshot, path, line):
        return {"lens": [path, line]}

    async def lens_impact(self, repo, snapshot, path, line):
        return {"impact": [path, line]}

    async def request_path(self, repo, snapshot, path, line):
        return {"path": [path, line]}

    async def field_path(self, repo, snapshot, field, line=None):
        if field == "missing":
            raise ValueError("no such field or column in this snapshot")
        return {"level": "field", "start": field, "line": line}

    async def data_map(self, repo, snapshot, line=None):
        return {"data": [repo, snapshot, line]}

    async def journey(self, repo, snapshot, subject):
        return {"journey": [repo, snapshot, subject]}

    async def plan_history(self, repo, plan):
        return {"history": [repo, plan]}

    merging = True

    async def merge_plan(self, repo, plan, person):
        if not self.merging:
            raise PermissionError("read only")
        return {"merged": [repo, plan, person]}


class ServerTests(unittest.TestCase):
    def request(self, head, app_dir=None):
        server = ViewServer(FakeViews(), app_dir=app_dir or tempfile.gettempdir())
        status, headers, body = asyncio.run(server.respond(head.encode() + b"\r\n\r\n"))
        return status, headers, body

    def test_endpoints(self):
        status, _, body = self.request("GET /api/repositories HTTP/1.1")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["repositories"][0]["snapshot_id"], "rev")
        status, _, body = self.request(
            "GET /api/view/services?repo=a%2Fb&snapshot=s1 HTTP/1.1"
        )
        self.assertEqual(json.loads(body), {"repo": "a/b", "snapshot": "s1"})
        status, _, body = self.request(
            "GET /api/view/services?repo=r&snapshot=s&plan=p HTTP/1.1"
        )
        self.assertEqual(json.loads(body)["plan"], "p")
        self.assertEqual(
            json.loads(self.request("GET /api/plans HTTP/1.1")[2])["plans"],
            [{"name": "p"}],
        )
        status, _, body = self.request(
            "GET /api/plan?repo=r&snapshot=s&plan=p HTTP/1.1"
        )
        self.assertEqual(json.loads(body), {"name": "p"})
        self.assertEqual(
            self.request("GET /api/plan?repo=r&snapshot=s&plan=..%2Fx HTTP/1.1")[0], 400
        )
        status, _, body = self.request(
            "GET /api/evidence?repo=r&snapshot=s&kind=REQUIRES&from=x&to=y HTTP/1.1"
        )
        self.assertEqual(json.loads(body)["line"], ["REQUIRES", "x", "y"])
        # An empty path is the repository root, not a missing one.
        status, _, body = self.request(
            "GET /api/view/inside?repo=r&snapshot=s&component=c&path= HTTP/1.1"
        )
        self.assertEqual(json.loads(body)["at"], ["c", "", None, None])
        status, _, body = self.request(
            "GET /api/view/inside?repo=r&snapshot=s&component=c&path=a%2Fb.py"
            "&symbol=x&line=l HTTP/1.1"
        )
        self.assertEqual(json.loads(body)["at"], ["c", "a/b.py", "x", "l"])
        self.assertEqual(
            self.request("GET /api/view/inside?repo=r&snapshot=s HTTP/1.1")[0], 400
        )
        status, _, body = self.request(
            "GET /api/source?repo=r&snapshot=s&path=a.py&from=3&to=9 HTTP/1.1"
        )
        self.assertEqual(json.loads(body)["source"], ["a.py", 3, 9])
        status, _, body = self.request(
            "GET /api/source?repo=r&snapshot=s&path=a.py HTTP/1.1"
        )
        self.assertEqual(json.loads(body)["source"], ["a.py", None, None])
        self.assertEqual(
            self.request("GET /api/source?repo=r&snapshot=s&path=a.py&from=0 HTTP/1.1")[
                0
            ],
            400,
        )
        status, _, body = self.request(
            "GET /api/source/links?repo=r&snapshot=s&path=a.py HTTP/1.1"
        )
        self.assertEqual(json.loads(body)["links"], ["a.py"])
        status, _, body = self.request(
            "GET /api/search?repo=r&snapshot=s&text=item HTTP/1.1"
        )
        self.assertEqual(json.loads(body)["search"], ["r", "s", "item"])
        self.assertEqual(
            self.request("GET /api/search?repo=r&snapshot=s HTTP/1.1")[0], 400
        )
        status, _, body = self.request(
            "GET /api/view/journey?repo=r&snapshot=s&subject=t.c HTTP/1.1"
        )
        self.assertEqual(json.loads(body)["journey"], ["r", "s", "t.c"])
        self.assertEqual(
            self.request("GET /api/view/journey?repo=r&snapshot=s HTTP/1.1")[0], 400
        )
        status, _, body = self.request(
            "GET /api/lens?repo=r&snapshot=s&path=a.py&line=4 HTTP/1.1"
        )
        self.assertEqual(json.loads(body)["lens"], ["a.py", 4])
        status, _, body = self.request(
            "GET /api/lens/impact?repo=r&snapshot=s&path=a.py&line=4 HTTP/1.1"
        )
        self.assertEqual(json.loads(body)["impact"], ["a.py", 4])
        status, _, body = self.request(
            "GET /api/lens/path?repo=r&snapshot=s&path=a.py&line=4 HTTP/1.1"
        )
        self.assertEqual(json.loads(body)["path"], ["a.py", 4])
        for bad in ("line=0", "line=x", "line="):
            self.assertEqual(
                self.request(
                    f"GET /api/lens?repo=r&snapshot=s&path=a.py&{bad} HTTP/1.1"
                )[0],
                400,
            )
        status, _, body = self.request("GET /api/view/data?repo=r&snapshot=s HTTP/1.1")
        self.assertEqual(json.loads(body)["data"], ["r", "s", None])
        status, _, body = self.request(
            "GET /api/view/data?repo=r&snapshot=s&line=l1 HTTP/1.1"
        )
        self.assertEqual(json.loads(body)["data"], ["r", "s", "l1"])
        status, _, body = self.request(
            "GET /api/locate?repo=r&snapshot=s&path=a.py&line=7 HTTP/1.1"
        )
        self.assertEqual(json.loads(body)["located"], ["a.py", 7])
        self.assertEqual(
            self.request("GET /api/locate?repo=r&snapshot=s&path=a.py&line=x HTTP/1.1")[
                0
            ],
            400,
        )

    def test_refusals(self):
        self.assertEqual(self.request("GET /api/view/services?repo=r HTTP/1.1")[0], 400)
        self.assertEqual(
            self.request(
                "GET /api/evidence?repo=r&snapshot=s&kind=NOPE&from=x&to=y HTTP/1.1"
            )[0],
            400,
        )
        status, _, body = self.request(
            "GET /api/view/field?repo=r&snapshot=s&field=a.b&line=l2 HTTP/1.1"
        )
        self.assertEqual(
            (status, json.loads(body)),
            (200, {"level": "field", "start": "a.b", "line": "l2"}),
        )
        self.assertEqual(
            self.request("GET /api/view/field?repo=r&snapshot=s HTTP/1.1")[0], 400
        )
        self.assertEqual(
            self.request(
                "GET /api/view/field?repo=r&snapshot=s&field=missing HTTP/1.1"
            )[0],
            400,
        )
        self.assertEqual(self.request("POST /api/repositories HTTP/1.1")[0], 405)
        self.assertEqual(self.request("GET /api/other HTTP/1.1")[0], 404)

    def test_a_person_at_the_viewer_merges_a_plan(self):
        server = ViewServer(FakeViews(), app_dir=tempfile.gettempdir())

        def post(headers, body):
            head = "POST /api/plan/merge HTTP/1.1\r\n" + "\r\n".join(
                f"{k}: {v}" for k, v in headers.items()
            )
            status, _, out = asyncio.run(
                server.respond(head.encode() + b"\r\n\r\n", json.dumps(body).encode())
            )
            return status, json.loads(out)

        own = {
            "Host": "127.0.0.1:8765",
            "Origin": "http://127.0.0.1:8765",
            "Content-Type": "application/json",
        }
        body = {"repo": "r", "plan": "graph:plan-1", "person": "Ana"}
        self.assertEqual(
            post(own, body), (200, {"merged": ["r", "graph:plan-1", "Ana"]})
        )
        # Another site open in the same browser, a rebound host name, a
        # form post and a request without a person are all refused.
        self.assertEqual(post({**own, "Origin": "http://evil.test"}, body)[0], 403)
        self.assertEqual(
            post(
                {**own, "Host": "evil.test:8765", "Origin": "http://evil.test:8765"},
                body,
            )[0],
            403,
        )
        self.assertEqual(post({**own, "Content-Type": "text/plain"}, body)[0], 400)
        self.assertEqual(post(own, {**body, "person": ""})[0], 400)
        server.views.merging = False
        self.assertEqual(post(own, body)[0], 403)
        status, _, out = self.request(
            "GET /api/plan/history?repo=r&plan=graph:p HTTP/1.1"
        )
        self.assertEqual(json.loads(out), {"history": ["r", "graph:p"]})

    def test_static_files_stay_inside_the_app(self):
        with tempfile.TemporaryDirectory() as directory:
            with open(os.path.join(directory, "index.html"), "w") as page:
                page.write("<p>app</p>")
            with open(os.path.join(directory, "app.js"), "w") as script:
                script.write("1")
            status, headers, body = self.request("GET /app.js HTTP/1.1", directory)
            self.assertEqual(body, b"1")
            self.assertIn("javascript", headers["Content-Type"])
            # Paths outside the app and unknown paths get the app's page.
            for target in ("/../../etc/passwd", "/%2e%2e/secret", "/plans/7"):
                status, _, body = self.request(f"GET {target} HTTP/1.1", directory)
                self.assertEqual((status, body), (200, b"<p>app</p>"))

    def test_missing_app_explains_how_to_build_it(self):
        with tempfile.TemporaryDirectory() as directory:
            status, _, body = self.request("GET / HTTP/1.1", directory)
        self.assertEqual(status, 200)
        self.assertIn(b"npm run build", body)


JOURNEY_PARTS = {
    "worker/w.py": {"id": "worker", "name": "worker", "kind": "python_project"},
    "api/a.go": {"id": "api", "name": "api", "kind": "go_module"},
    "web/c.ts": {"id": "web", "name": "web", "kind": "node_package"},
}


def journey_node(name, file=None, line=None, contract=False, kind=None):
    return {
        "qualified_name": name,
        "name": name,
        "kind": kind,
        "file": file,
        "start_line": line,
        "contract": contract,
        "contract_kind": kind if contract else None,
    }


class JourneyTests(unittest.TestCase):
    def args(self):
        # col <-READS_COLUMN- load <-CALLS- handler -HANDLES-> route
        # <-REQUESTS- client <-CALLS- page; load <-DISPATCHES_TO- iface.
        nodes = {
            "n0": journey_node("col", contract=True, kind="DbColumn"),
            "n1": journey_node("load", "api/a.go", 20, kind="Method"),
            "n2": journey_node("iface", "api/a.go", 10, kind="Method"),
            "n3": journey_node("handler", "api/a.go", 30, kind="Method"),
            "n4": journey_node("GET /x", "api/a.go", contract=True, kind="HttpRoute"),
            "n5": journey_node("client", "web/c.ts", 5, kind="Function"),
            "n6": journey_node("page", "web/c.ts", 12, kind="Function"),
        }
        parent = {
            "n1": ("n0", "READS_COLUMN", 22, "pattern_matched"),
            "n2": ("n1", "DISPATCHES_TO", None, "resolved"),
            "n3": ("n1", "CALLS", 31, "resolved"),
            "n4": ("n3", "HANDLES", 50, "pattern_matched"),
            "n5": ("n4", "REQUESTS", 6, "pattern_matched"),
            "n6": ("n5", "CALLS", 13, "resolved"),
        }
        writers = [
            {
                "code": {"id": "w2", "name": "fix", "file": "worker/w.py", "line": 40},
                "type": "WRITES_COLUMN",
                "at": 41,
            },
            {
                "code": {"id": "w1", "name": "set", "file": "worker/w.py", "line": 3},
                "type": "WRITES_COLUMN",
                "at": 4,
            },
        ]
        subject = {
            "id": "col",
            "name": "t.col",
            "kind": "DbColumn",
            "file": "db.sql",
            "line": 2,
        }
        return ("r", "s", subject, writers, nodes, parent, JOURNEY_PARTS.get)

    def journey(self):
        return assemble_journey(*self.args())

    def test_main_line_follows_the_value_across_parts(self):
        view = self.journey()
        self.assertEqual(
            [
                (
                    s["number"],
                    (s["part"] or {}).get("name"),
                    s["verb"],
                    s["file"],
                    s["line"],
                )
                for s in view["stops"]
            ],
            [
                (1, "worker", "writes", "worker/w.py", 4),
                (2, None, "holds", "db.sql", 2),
                (3, "api", "reads", "api/a.go", 22),
                (4, "api", "answers", "api/a.go", 31),
                (5, "web", "receives", "web/c.ts", 6),
                (6, "web", "uses", "web/c.ts", 13),
            ],
        )
        # The route is named on the stop that gets the value across it.
        self.assertEqual(view["stops"][4]["across"]["name"], "GET /x")
        self.assertIsNone(view["stops"][2]["across"])
        self.assertEqual([p["name"] for p in view["parts"]], ["worker", "api", "web"])

    def test_other_branches_and_writers_fold_beside_their_stop(self):
        view = self.journey()
        self.assertEqual(
            [
                (b["at"], b["before"], [s["code"]["name"] for s in b["stops"]])
                for b in view["branches"]
            ],
            [(2, True, ["fix"]), (3, False, ["iface"])],
        )
        self.assertEqual(view["branches"][1]["stops"][0]["verb"], "implements")
        self.assertEqual(view["left_out"], 0)
        self.assertTrue(view["complete"])

    def test_the_database_host_and_the_fields_a_read_fills(self):
        view = assemble_journey(
            *self.args(),
            host={"id": "db", "name": "db", "kind": "compose_service"},
            fills=[
                {
                    "name": "Item.Col",
                    "file": "api/m.go",
                    "line": 7,
                    "scan_file": "api/a.go",
                    "scan_line": 23,
                },
                # A scan in a file no stop is in names nothing.
                {"name": "X.Col", "file": "x.go", "line": 1, "scan_file": "x.go"},
            ],
        )
        holds = view["stops"][1]
        self.assertEqual((holds["verb"], holds["part"]["name"]), ("holds", "db"))
        self.assertEqual(
            [(s["line"], s.get("fills")) for s in view["stops"][2:4]],
            [(22, [{"name": "Item.Col", "file": "api/m.go", "line": 7}]), (31, None)],
        )
        self.assertEqual(
            [p["name"] for p in view["parts"]], ["worker", "db", "api", "web"]
        )

    def test_a_datum_nothing_reads_is_its_writers_and_itself(self):
        view = assemble_journey(
            "r",
            "s",
            {"id": "f", "name": "T.f", "kind": "Field", "file": "api/a.go", "line": 3},
            [],
            {"n0": journey_node("f", "api/a.go", 3, kind="Field")},
            {},
            JOURNEY_PARTS.get,
        )
        self.assertEqual(
            [(s["verb"], s["part"]["name"]) for s in view["stops"]], [("holds", "api")]
        )
        self.assertEqual(view["branches"], [])


@unittest.skipUnless(
    READY and JAVA and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j, the python extra and the java grammar",
)
class StoredViewTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from test_components import DEPENDENCIES, contract_outputs, write

        from deepthought.analysis.engine.write_coordinator import WriteCoordinator
        from deepthought.analysis.tools.components.tool import ComponentsTool
        from deepthought.apps.viewer.maps.system import SystemViews
        from deepthought.storage.graph import Neo4jConnectionManager, setup_schema

        self.manager = Neo4jConnectionManager(
            os.environ["DEEPTHOUGHT_NEO4J_URI"],
            os.environ.get("DEEPTHOUGHT_NEO4J_USER", "neo4j"),
            os.environ["DEEPTHOUGHT_NEO4J_PASSWORD"],
            database=os.environ.get("DEEPTHOUGHT_NEO4J_DATABASE", "neo4j"),
        )
        await self.manager.connect()
        self.addAsyncCleanup(self.manager.close)
        await setup_schema(self.manager.driver, database=self.manager.database)
        self.repo = "view-" + uuid4().hex
        self.addAsyncCleanup(self.remove)
        with tempfile.TemporaryDirectory() as directory:
            outputs = await contract_outputs(directory, self.repo)
        self.deps_repo = self.repo + "-deps"
        with tempfile.TemporaryDirectory() as directory:
            write(directory, DEPENDENCIES)
            outputs.append(await ComponentsTool(directory).analyze(self.deps_repo))
        self.snapshot = "rev-" + uuid4().hex
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs(outputs[:3], self.repo, snapshot_id=self.snapshot)
        self.assertTrue(written.success, written.errors)
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_tool_output("components", outputs[3], self.deps_repo)
        self.assertTrue(written.success, written.errors)
        self.deps_snapshot = outputs[3].metadata.custom_metrics["snapshot_id"]
        self.views = SystemViews(self.manager.driver, database=self.manager.database)

    async def remove(self):
        async with self.manager.driver.session(
            database=self.manager.database
        ) as session:
            await (
                await session.run(
                    "MATCH (n) WHERE n.repo_url IN [$a, $b] DETACH DELETE n",
                    a=self.repo,
                    b=self.repo + "-deps",
                )
            ).consume()

    async def test_contract_line_and_its_code_on_both_sides(self):
        view = await self.views.service_map(self.repo, self.snapshot)
        self.assertEqual(sorted(b["name"] for b in view["boxes"]), ["stats", "web"])
        [line] = view["lines"]
        self.assertEqual(
            (
                line["kind"],
                line["evidence_type"],
                line["links"],
                [c["name"] for c in line["contracts"]],
                [c["kind"] for c in line["contracts"]],
            ),
            (
                "USES_CONTRACT_OF",
                "pattern_matched",
                1,
                ["GET /stats/latest"],
                ["HttpRoute"],
            ),
        )
        evidence = await self.views.line_evidence(
            self.repo, self.snapshot, line["kind"], line["from"], line["to"]
        )
        self.assertEqual(evidence["line"]["id"], line["id"])
        [entry] = evidence["links"]
        self.assertEqual(entry["rule_id"], "components.contract-consumer")
        contract = entry["contract"]
        # The two requests in web; the request stats makes to itself is not
        # one of web's.
        self.assertEqual(
            [
                (p["file_path"], p["line"], p["role"])
                for p in contract["uses"]["places"]
            ],
            [
                ("web/src/main/java/w/StatsReader.java", 5, "REQUESTS"),
                ("web/src/main/java/w/StatsReader.java", 6, "REQUESTS"),
            ],
        )
        self.assertEqual(
            [
                (p["file_path"], p["line"], p["role"])
                for p in contract["provides"]["places"]
            ],
            [("stats/src/main/java/s/StatsController.java", 6, "HANDLES")],
        )
        self.assertTrue(contract["uses"]["complete"])
        self.assertEqual(contract["declared_at"]["line"], 6)

    async def test_dependency_lines_keep_each_evidence_type(self):
        view = await self.views.service_map(self.deps_repo, self.deps_snapshot)
        names = {b["id"]: b["name"] for b in view["boxes"]}
        lines = {(names[x["from"]], names[x["to"]]): x for x in view["lines"]}
        self.assertEqual(lines[("web", "core")]["evidence_type"], "name_matched")
        self.assertEqual(lines[("web", "ui")]["evidence_type"], "resolved")
        self.assertEqual(lines[("a", "b")]["evidence_counts"], {"resolved": 2})
        evidence = await self.views.line_evidence(
            self.deps_repo,
            self.deps_snapshot,
            "REQUIRES",
            lines[("a", "b")]["from"],
            lines[("a", "b")]["to"],
        )
        self.assertEqual(
            sorted(e["rule_id"] for e in evidence["links"]),
            [
                "components.cargo-path-dependency",
                "components.cargo-workspace-dependency",
            ],
        )

    async def test_repositories_and_missing_snapshots(self):
        listed = {r["repo_url"]: r for r in await self.views.repositories()}
        self.assertEqual(listed[self.repo]["snapshot_id"], self.snapshot)
        with self.assertRaises(ValueError):
            await self.views.service_map(self.repo, "rev-missing")
        with self.assertRaises(ValueError):
            await self.views.line_evidence(self.repo, self.snapshot, "CALLS", "a", "b")


class ParsedDeclarationTests(unittest.TestCase):
    def test_a_file_is_drawn_with_its_parsed_declarations(self):
        def row(name, indexed):
            return {
                "id": name,
                "name": name,
                "kind": "Function",
                "line": 1,
                "parent": None,
                "indexed": indexed,
            }

        # Indexer symbols repeat parsed ones and add locals: drawn once.
        self.assertEqual(
            [
                r["id"]
                for r in parsed_declarations(
                    [row("main", False), row("main#", True), row("err", True)]
                )
            ],
            ["main"],
        )
        # A file only an indexer read keeps what it reported.
        kept = parsed_declarations([row("main#", True)])
        self.assertEqual(
            kept,
            [
                {
                    "id": "main#",
                    "name": "main#",
                    "kind": "Function",
                    "line": 1,
                    "parent": None,
                }
            ],
        )


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        (self.root / "src").mkdir()
        self.text = "one\ntwo\nthree\n"
        (self.root / "src" / "a.py").write_text(self.text)
        self.sha = sha256(self.text.encode()).hexdigest()

    def tearDown(self):
        self.tmp.cleanup()

    def test_reads_lines_and_says_whether_the_file_is_the_indexed_one(self):
        answer = read_source(self.root, "src/a.py", self.sha)
        self.assertEqual(answer["lines"], ["one", "two", "three"])
        self.assertEqual((answer["first"], answer["total"]), (1, 3))
        self.assertTrue(answer["available"])
        self.assertFalse(answer["changed"])
        self.assertTrue(read_source(self.root, "src/a.py", "0" * 64)["changed"])

    def test_reads_a_range(self):
        answer = read_source(self.root, "src/a.py", self.sha, 2, 3)
        self.assertEqual((answer["first"], answer["lines"]), (2, ["two", "three"]))

    def test_never_reads_outside_the_directory(self):
        outside = self.root.parent / "outside.txt"
        for path in ("../outside.txt", "/etc/passwd", "src/missing.py"):
            with self.subTest(path=path):
                answer = read_source(self.root, path, None)
                self.assertFalse(answer["available"])
                self.assertEqual(answer["lines"], [])
        self.assertFalse(outside.exists())

    def test_without_a_source_directory_it_says_how_to_add_one(self):
        answer = read_source(None, "src/a.py", self.sha)
        self.assertFalse(answer["available"])
        self.assertIn("--source", answer["reason"])

    def test_source_roots(self):
        roots = source_roots([str(self.root), f"shop={self.root / 'src'}"])
        self.assertEqual(roots, {None: self.root, "shop": self.root / "src"})
        with self.assertRaises(ValueError):
            source_roots([str(self.root / "nope")])


class SearchResultTests(unittest.TestCase):
    def test_keeps_one_result_per_declaration(self):
        from deepthought.apps.viewer.maps.system import _one_per_place

        rows = [
            {"name": "Item", "file": "a.go", "line": 3, "kind": "Symbol", "uses": 0},
            {"name": "Item", "file": "a.go", "line": 3, "kind": "Struct", "uses": 0},
            {"name": "load", "file": "a.go", "line": 9, "kind": "Function", "uses": 1},
            {"name": "load", "file": "a.go", "line": 9, "kind": "Symbol", "uses": 4},
            {"name": "a.go", "file": "a.go", "line": 1, "kind": "File", "uses": 0},
        ]
        kept = {(r["name"], r["kind"], r["uses"]) for r in _one_per_place(rows)}
        self.assertEqual(kept, {("Item", "Struct", 0), ("load", "Symbol", 4)})
