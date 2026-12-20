"""Deterministic impact queries over stored edges."""

import re
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from deepthought.analysis.tools.scip.tool import ScipAnalysisTool
from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool
from deepthought.core.tools.contracts import (
    NodeData,
    RelationshipData,
    StandardizedOutput,
    ToolExecutionMetadata,
)
from deepthought.query.service import GraphQueryService
from deepthought.storage.graph import Neo4jConnectionManager, setup_schema
from deepthought.analysis.engine.write_coordinator import WriteCoordinator

from evidence_fixtures import FIXTURE_EVIDENCE
from go_stubs import go_mod, go_stub_files, needs_go
from typescript_ready import needs_typescript

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)
JAVA_READY = importlib.util.find_spec("tree_sitter_java")
GO_READY = importlib.util.find_spec("tree_sitter_go")
TS_READY = importlib.util.find_spec("tree_sitter_typescript")
SCIP_READY = importlib.util.find_spec("google") and importlib.util.find_spec(
    "google.protobuf"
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
    "class Child(Base):\n"
    "    def go(self):\n"
    "        return self.go2()\n"
    "    def go2(self):\n"
    "        return 2\n"
    "\n"
    "def use():\n"
    "    return helper()\n"
    "\n"
    "def top():\n"
    "    return use()\n"
    "\n"
    "top()\n",
}
# A gRPC client whose wrappers either pass the method's messages through
# their signatures (lookup, named's callee) or hide them (named, report).
# The generated code is cut down to what go/types needs: messages have
# protoc-gen-go's ProtoReflect method.
GRPC_CLIENT = {
    "go.mod": "module example.com/guide\n\ngo 1.21\n",
    "pb/guide.proto": 'syntax = "proto3";\n'
    "package guide;\n"
    "service Guide {\n"
    "  rpc GetFeature(Point) returns (Feature) {}\n"
    "}\n"
    "message Point { int32 x = 1; }\n"
    "message Feature { string name = 1; }\n",
    "pb/guide.pb.go": "package pb\n\n"
    "type Point struct{ X int32 }\n\n"
    "func (*Point) ProtoReflect() int { return 0 }\n\n"
    "type Feature struct{ Name string }\n\n"
    "func (*Feature) ProtoReflect() int { return 0 }\n",
    "pb/guide_grpc.pb.go": "package pb\n\n"
    'import "context"\n\n'
    'const Guide_GetFeature_FullMethodName = "/guide.Guide/GetFeature"\n\n'
    "type GuideClient interface {\n"
    "\tGetFeature(ctx context.Context, in *Point) (*Feature, error)\n"
    "}\n\n"
    "type guideClient struct{}\n\n"
    "func NewGuideClient(cc any) GuideClient { return guideClient{} }\n\n"
    "func (guideClient) GetFeature(ctx context.Context, in *Point) (*Feature, error) {\n"
    "\treturn &Feature{}, nil\n"
    "}\n",
    "client/main.go": "package main\n\n"
    "import (\n"
    '\t"context"\n\n'
    '\tpb "example.com/guide/pb"\n'
    ")\n\n"
    "func lookup(client pb.GuideClient, point *pb.Point) *pb.Feature {\n"
    "\tfeature, _ := client.GetFeature(context.Background(), point)\n"
    "\treturn feature\n"
    "}\n\n"
    "func named(client pb.GuideClient, x int32) string {\n"
    "\treturn lookup(client, &pb.Point{X: x}).Name\n"
    "}\n\n"
    "func report(client pb.GuideClient) string {\n"
    "\treturn named(client, 1)\n"
    "}\n\n"
    "func main() {\n"
    "\tclient := pb.NewGuideClient(nil)\n"
    "\t_ = report(client)\n"
    "}\n",
}
# The same client in TypeScript, against grpc-tools' generated declarations:
# SCIP resolves the stub call and the types each signature names.
TS_GRPC_CLIENT = {
    "package.json": '{"name": "guide", "version": "1.0.0", "private": true}\n',
    "tsconfig.json": '{"compilerOptions": {"strict": true}, "include": ["**/*.ts"]}\n',
    "pb/guide.proto": GRPC_CLIENT["pb/guide.proto"],
    "pb/guide_pb.d.ts": "export class Point {\n  getX(): number;\n}\n"
    "export class Feature {\n  getName(): string;\n}\n",
    "pb/guide_grpc_pb.d.ts": 'import { Point, Feature } from "./guide_pb";\n'
    "export class GuideClient {\n"
    "  constructor(address: string, credentials: unknown);\n"
    "  getFeature(request: Point, callback: "
    "(error: Error | null, response: Feature) => void): void;\n"
    "}\n",
    "client.ts": 'import * as services from "./pb/guide_grpc_pb";\n'
    'import { Point, Feature } from "./pb/guide_pb";\n'
    "\n"
    'const client = new services.GuideClient("localhost:50051", null);\n'
    "\n"
    "export function lookup(point: Point, done: (f: Feature) => void): void {\n"
    "  client.getFeature(point, (error, feature) => done(feature));\n"
    "}\n"
    "\n"
    "export function named(x: number): void {\n"
    "  lookup(new Point(), (f) => console.log(f.getName(), x));\n"
    "}\n"
    "\n"
    "export function report(): void {\n"
    "  named(1);\n"
    "}\n",
}
# Two services joined by one HTTP contract: StatsReader.read requests the
# route StatsController.latest handles.
SERVICES = {
    "stats/pom.xml": "<project/>",
    "stats/src/main/resources/application.properties": "spring.application.name=stats\n",
    "stats/src/main/java/s/StatsController.java": "package s;\n"
    "import org.springframework.web.bind.annotation.*;\n"
    "@RestController\n"
    '@RequestMapping("/stats")\n'
    "public class StatsController {\n"
    '  @GetMapping("/latest")\n'
    "  public String latest() { return compute(); }\n"
    '  String compute() { return ""; }\n'
    "}\n",
    "web/pom.xml": "<project/>",
    "web/src/main/java/w/StatsReader.java": "package w;\n"
    "import org.springframework.web.client.RestTemplate;\n"
    "public class StatsReader {\n"
    "  RestTemplate rest;\n"
    '  public String read() { return rest.getForObject("http://stats/stats/latest", String.class); }\n'
    "  public String twice() { return read() + read(); }\n"
    "}\n",
}


# A Go service that builds its Redis client from REDIS_ADDR and reads it.
REDIS_APP = """package main

import (
\t"context"
\t"os"

\t"github.com/redis/go-redis/v9"
)

func Lookup(ctx context.Context) {
\trdb := redis.NewClient(&redis.Options{Addr: os.Getenv("REDIS_ADDR")})
\trdb.Get(ctx, "k")
}

func main() {
\tLookup(context.Background())
}
"""


# A Go service whose callers of a Redis read handle its error differently.
REDIS_FALLBACK_APP = """package main

import (
\t"context"
\t"fmt"

\t"github.com/redis/go-redis/v9"
)

func Lookup(ctx context.Context) (string, error) {
\trdb := redis.NewClient(&redis.Options{Addr: "cache:6379"})
\treturn rdb.Get(ctx, "k").Result()
}

func Cached(ctx context.Context) string {
\tv, err := Lookup(ctx)
\tif err != nil {
\t\treturn "default"
\t}
\treturn v
}

func Strict(ctx context.Context) (string, error) {
\tv, err := Lookup(ctx)
\tif err != nil {
\t\treturn "", fmt.Errorf("strict: %w", err)
\t}
\treturn v, nil
}

func Page(ctx context.Context) string {
\treturn Cached(ctx)
}

func main() {
\tStrict(context.Background())
\tPage(context.Background())
}
"""


@unittest.skipUnless(
    READY and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j and the python extra",
)
class ImpactTests(unittest.IsolatedAsyncioTestCase):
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

    async def write(self, tool, files, name, **options):
        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            output = await tool(directory).analyze(repo, **options)
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_tool_output(name, output, repo)
        self.assertTrue(written.success, written.errors)
        names = {
            n.properties["name"]: n.properties["qualified_name"]
            for n in output.nodes
            if "Symbol" in n.labels
        }
        return repo, output.metadata.custom_metrics["snapshot_id"], names

    @staticmethod
    def rows(response):
        return [
            (
                item["element"]["name"] or item["element"]["path"],
                item["depth"],
                item["evidence_type"],
                [edge["type"] for edge in item["edges"]],
            )
            for item in response["items"]
        ]

    async def test_transitive_dependents_with_paths_and_evidence(self):
        repo, snapshot, names = await self.write(TreeSitterTool, SOURCES, "tree-sitter")
        impact = await self.service.get_impact(
            names["helper"], repo, snapshot_id=snapshot
        )
        self.assertEqual(
            self.rows(impact),
            [
                ("use", 1, "resolved", ["CALLS"]),
                ("Base.run", 1, "resolved", ["CALLS"]),
                ("top", 2, "resolved", ["CALLS", "CALLS"]),
                ("app.py", 3, "resolved", ["CALLS", "CALLS", "CALLS"]),
            ],
        )
        # The storage label every node carries is left out.
        self.assertEqual(
            sorted(impact["items"][0]["element"]["labels"]), ["Function", "Symbol"]
        )
        for item in impact["items"]:
            self.assertNotIn("GraphNode", item["element"]["labels"])
            self.assertTrue(all(len(e["edge_id"]) == 64 for e in item["edges"]))
            self.assertTrue(all(e["rule_id"] for e in item["edges"]))
        # Each dependent carries its line span, signature and the lines of
        # its own calls toward the change; each step of its path names the
        # declarations it joins and the line of the call.
        top = next(i for i in impact["items"] if i["element"]["name"] == "top")
        self.assertEqual(
            (
                top["element"]["start_line"],
                top["element"]["end_line"],
                top["element"]["signature"],
                top["element"]["top_level"],
                top["lines"],
            ),
            (12, 13, "def top():", False, [13]),
        )
        self.assertEqual(
            [
                (e["from"]["name"], e["line"], e["to"]["name"], e["to"]["start_line"])
                for e in top["edges"]
            ],
            [("top", 13, "use", 9), ("use", 10, "helper", 5)],
        )
        # A dependent calling the change several times lists each line once,
        # in order.
        repeated, snapshot2, names2 = await self.write(
            TreeSitterTool,
            {
                "lib.py": "def helper():\n    return 1\n",
                "use.py": "from lib import helper\n\ndef many():\n"
                + "".join("    helper()\n" for _ in range(6))
                + "    helper()\n    helper()\n",
            },
            "tree-sitter",
        )
        many = await self.service.get_impact(
            names2["helper"], repeated, snapshot_id=snapshot2
        )
        self.assertEqual(
            [(i["element"]["name"], i["lines"]) for i in many["items"]],
            [("many", list(range(4, 12)))],
        )
        module = next(i for i in impact["items"] if i["depth"] == 3)
        self.assertTrue(module["element"]["top_level"])
        self.assertEqual(module["lines"], [15])
        self.assertEqual(
            [(e["from"]["name"], e["from"]["top_level"]) for e in module["edges"]][0],
            ("(top level of file)", True),
        )
        shallow = await self.service.get_impact(
            names["helper"], repo, snapshot_id=snapshot, max_depth=1
        )
        self.assertEqual([row[0] for row in self.rows(shallow)], ["use", "Base.run"])
        # The calls bind through scip-python, so allowing only name-matched
        # evidence leaves nothing to traverse.
        strict = await self.service.get_impact(
            names["helper"], repo, snapshot_id=snapshot, evidence_types=["name_matched"]
        )
        self.assertEqual(strict["items"], [])
        self.assertEqual(strict["status"], "unsupported_or_unobserved")
        self.assertIn("Absence does not prove", strict["semantics"])

    async def test_tests_depend_on_code_their_fixtures_call(self):
        repo, snapshot, names = await self.write(
            TreeSitterTool,
            {
                "app.py": "def make():\n    return 1\n",
                "tests/conftest.py": "import pytest\n\nfrom app import make\n\n"
                "@pytest.fixture\ndef thing():\n    return make()\n",
                "tests/test_app.py": "def test_thing(thing):\n    assert thing\n",
            },
            "tree-sitter",
        )
        impact = await self.service.get_impact(
            names["make"], repo, snapshot_id=snapshot
        )
        self.assertEqual(
            self.rows(impact),
            [
                ("thing", 1, "resolved", ["CALLS"]),
                ("test_thing", 2, "pattern_matched", ["USES_FIXTURE", "CALLS"]),
            ],
        )
        self.assertEqual(impact["items"][1]["source_roles"], ["test"])

    async def test_endpoints_depend_on_the_fastapi_dependencies_they_inject(self):
        from test_fastapi_dependencies import OCCURRENCES, SOURCES, scip_index

        # A file that does not parse would leave the analysis incomplete.
        sources = {p: t for p, t in SOURCES.items() if p != "app/broken.py"}
        found = {p: o for p, o in OCCURRENCES.items() if p in sources}
        with tempfile.TemporaryDirectory() as scratch:
            indexes = (scip_index(sources, found, scratch),)
            repo, snapshot, names = await self.write(
                TreeSitterTool,
                sources,
                "tree-sitter",
                languages=("python",),
                scip_indexes=indexes,
            )
        impact = await self.service.get_impact(
            names["Params"], repo, snapshot_id=snapshot
        )
        # The module-level ``ParamsDep = Annotated[Params, ...]`` alias names
        # the type itself: the Value it defines is the user. Each endpoint both injects Params and names it as
        # a parameter type: both links are resolved and one hop, so which one
        # the row shows is the first by edge identity.
        rows = self.rows(impact)
        self.assertEqual(
            [row[:3] for row in rows],
            [
                ("ParamsDep", 1, "resolved"),
                ("b", 1, "resolved"),
                ("c", 1, "resolved"),
                ("d", 1, "resolved"),
                ("f", 1, "resolved"),
            ],
        )
        self.assertEqual(rows[0][3], ["USES_TYPE"])
        for row in rows[1:]:
            self.assertIn(row[3], (["USES_DEPENDENCY"], ["USES_TYPE"]))

    async def test_direct_and_transitive_dependents_with_source_roles(self):
        files = dict(SOURCES)
        files["tests/test_base.py"] = (
            "from base import helper\n\ndef test_helper():\n    assert helper()\n"
        )
        files["examples/demo.py"] = "from app import top\n\ndef demo():\n    top()\n"
        repo, snapshot, names = await self.write(TreeSitterTool, files, "tree-sitter")
        impact = await self.service.get_impact(
            names["helper"], repo, snapshot_id=snapshot
        )

        def roles(response):
            return [
                (
                    item["element"]["name"] or item["element"]["path"],
                    item["impact"],
                    item["source_roles"],
                )
                for item in response["items"]
            ]

        self.assertNotIn("exclude_roles", impact)
        self.assertIn("transitive: re-test", impact["semantics"])
        rows = roles(impact)
        self.assertIn(("test_helper", "direct", ["test"]), rows)
        self.assertIn(("use", "direct", []), rows)
        self.assertIn(("top", "transitive", []), rows)
        self.assertIn(("demo", "transitive", ["example"]), rows)
        # Direct dependents come first, so a short page holds the edits.
        kinds = [row[1] for row in rows]
        self.assertEqual(kinds, sorted(kinds))
        kept = await self.service.get_impact(
            names["helper"],
            repo,
            snapshot_id=snapshot,
            exclude_roles=["test", "example"],
        )
        self.assertEqual(kept["exclude_roles"], ["example", "test"])
        self.assertEqual([row for row in rows if not row[2]], roles(kept))
        no_tests = await self.service.get_file_impact(
            "base.py", repo, snapshot_id=snapshot, exclude_roles=["test"]
        )
        self.assertEqual(
            [(i["element"]["path"], i["impact"]) for i in no_tests["items"]],
            [("app.py", "direct"), ("examples/demo.py", "transitive")],
        )
        no_generated = await self.service.get_impact(
            names["helper"],
            repo,
            snapshot_id=snapshot,
            exclude_roles=["generated", "test"],
        )
        self.assertEqual(no_generated["exclude_roles"], ["generated", "test"])
        self.assertTrue(
            all("test" not in i["source_roles"] for i in no_generated["items"])
        )
        for bad in ([], ["docs"], "test", ["generated", "docs"]):
            with self.assertRaises(ValueError):
                await self.service.get_impact(
                    names["helper"], repo, snapshot_id=snapshot, exclude_roles=bad
                )

    async def test_generated_dependents_have_the_generated_role(self):
        sources = {
            "base.py": "def helper():\n    return 1\n",
            "app.py": "from base import helper\n\n\ndef use():\n    return helper()\n",
            "demo_pb2.py": "# Generated by the protocol buffer compiler.  DO NOT EDIT!\n"
            "from base import helper\n\n\ndef built():\n    return helper()\n",
        }
        repo, snapshot, names = await self.write(TreeSitterTool, sources, "tree-sitter")
        impact = await self.service.get_impact(
            names["helper"], repo, snapshot_id=snapshot
        )
        roles = {i["element"]["name"]: i["source_roles"] for i in impact["items"]}
        self.assertEqual(roles["built"], ["generated"])
        self.assertEqual(roles["use"], [])
        kept = await self.service.get_impact(
            names["helper"], repo, snapshot_id=snapshot, exclude_roles=["generated"]
        )
        self.assertEqual(
            {i["element"]["name"] for i in kept["items"]}, set(roles) - {"built"}
        )

    async def test_change_set_includes_members_and_subtypes_count(self):
        repo, snapshot, names = await self.write(TreeSitterTool, SOURCES, "tree-sitter")
        impact = await self.service.get_impact(
            names["Base"], repo, snapshot_id=snapshot
        )
        # Base.run belongs to the change set, so its callers do not appear as
        # dependents of it; Child depends on Base through INHERITS_FROM.
        self.assertEqual(
            self.rows(impact), [("Child", 1, "resolved", ["INHERITS_FROM"])]
        )
        self.assertEqual(impact["items"][0]["changed"], names["Base"])
        files = await self.service.get_file_impact(
            "base.py", repo, snapshot_id=snapshot
        )
        # scip-python resolves app.py's absolute import of base.
        self.assertEqual(self.rows(files), [("app.py", 1, "resolved", ["IMPORTS"])])

    async def test_answers_say_which_named_files_changed_since(self):
        repo, snapshot, names = await self.write(TreeSitterTool, SOURCES, "tree-sitter")
        with tempfile.TemporaryDirectory() as directory:
            for path, content in SOURCES.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            service = GraphQueryService(
                self.manager.driver, database=self.manager.database, workspace=directory
            )
            impact = await service.get_impact(
                names["helper"], repo, snapshot_id=snapshot
            )
            self.assertEqual(impact["freshness"]["status"], "current")
            self.assertGreater(impact["freshness"]["files_checked"], 0)
            edited, removed = sorted(SOURCES)[:2]
            (Path(directory) / edited).write_text(SOURCES[edited] + "\n# edited\n")
            (Path(directory) / removed).unlink()
            impact = await service.get_impact(
                names["helper"], repo, snapshot_id=snapshot
            )
            named = {
                item["element"]["file_path"] or item["element"]["path"]
                for item in impact["items"]
            }
            freshness = impact["freshness"]
            self.assertEqual(freshness["status"], "changed")
            self.assertEqual(set(freshness.get("changed_files", [])), {edited} & named)
            self.assertEqual(set(freshness.get("missing_files", [])), {removed} & named)
        # Without a workspace nothing is checked, and answers say nothing.
        plain = await self.service.get_impact(
            names["helper"], repo, snapshot_id=snapshot
        )
        self.assertNotIn("freshness", plain)

    async def test_bounds_and_budget(self):
        repo, snapshot, names = await self.write(TreeSitterTool, SOURCES, "tree-sitter")
        for depth in (0, 6, "3"):
            with self.assertRaises(ValueError):
                await self.service.get_impact(
                    names["helper"], repo, snapshot_id=snapshot, max_depth=depth
                )
        small = await self.service.get_impact(
            names["helper"], repo, snapshot_id=snapshot, max_output_bytes=1612
        )
        self.assertTrue(small["truncated"])
        self.assertLess(small["returned"], 4)
        # No item fits, so no page would make progress.
        if not small["returned"]:
            self.assertIsNone(small["next_offset"])

    async def test_pages_continue_where_a_truncated_answer_stops(self):
        repo, snapshot, names = await self.write(TreeSitterTool, SOURCES, "tree-sitter")
        whole = await self.service.get_impact(
            names["helper"], repo, snapshot_id=snapshot
        )
        self.assertEqual((whole["offset"], whole["next_offset"]), (0, None))
        pages, offset = [], 0
        while offset is not None:
            page = await self.service.get_impact(
                names["helper"], repo, snapshot_id=snapshot, limit=1, offset=offset
            )
            self.assertEqual(page["offset"], offset)
            pages.extend(page["items"])
            offset = page["next_offset"]
            self.assertEqual(page["truncated"], offset is not None)
        self.assertEqual(pages, whole["items"])
        # A byte budget that cuts the list leaves the rest to the next page.
        small = await self.service.get_impact(
            names["helper"], repo, snapshot_id=snapshot, max_output_bytes=4096
        )
        self.assertTrue(small["truncated"])
        self.assertTrue(small["items"])
        self.assertEqual(small["next_offset"], small["returned"])
        rest = await self.service.get_impact(
            names["helper"],
            repo,
            snapshot_id=snapshot,
            offset=small["next_offset"],
        )
        self.assertEqual(small["items"] + rest["items"], whole["items"])
        for offset in (-1, 100_001, "1"):
            with self.assertRaises(ValueError):
                await self.service.get_impact(
                    names["helper"], repo, snapshot_id=snapshot, offset=offset
                )

    async def test_strongest_path_wins_over_shortest(self):
        # c.py imports pkg.a directly by absolute name (name_matched) and
        # through b.py by relative imports (resolved). Without an index, the
        # absolute import keeps its path rule, which only matches the name.
        class PathRulesOnly(TreeSitterTool):
            async def analyze(self, repo_url, **kwargs):
                return await super().analyze(repo_url, scip_indexes=(), **kwargs)

        repo, snapshot, _ = await self.write(
            PathRulesOnly,
            {
                "pkg/__init__.py": "",
                "pkg/a.py": "X = 1\n",
                "pkg/b.py": "from .a import X\n",
                "pkg/c.py": "from .b import X\nimport pkg.a\n",
            },
            "tree-sitter",
        )
        impact = await self.service.get_file_impact(
            "pkg/a.py", repo, snapshot_id=snapshot
        )
        self.assertEqual(
            [
                (i["element"]["path"], i["depth"], i["evidence_type"])
                for i in impact["items"]
            ],
            [("pkg/b.py", 1, "resolved"), ("pkg/c.py", 2, "resolved")],
        )
        # c.py also imports a.py in one hop, so it is a direct dependent
        # although its strongest path is two hops long.
        self.assertEqual([i["impact"] for i in impact["items"]], ["direct", "direct"])
        direct = await self.service.get_file_impact(
            "pkg/a.py", repo, snapshot_id=snapshot, max_depth=1
        )
        self.assertEqual(
            [(i["element"]["path"], i["evidence_type"]) for i in direct["items"]],
            [("pkg/b.py", "resolved"), ("pkg/c.py", "name_matched")],
        )

    async def test_members_of_the_changed_declaration_are_changed_too(self):
        repo = "impact-" + uuid4().hex
        self.repos.append(repo)

        def node(name, kind):
            return NodeData(
                [kind, "Symbol"],
                {"qualified_name": name, "repo_url": repo, "name": name, "kind": kind},
            )

        def edge(kind, source, target):
            return RelationshipData(
                kind,
                ["Symbol"],
                {"qualified_name": source, "repo_url": repo},
                ["Symbol"],
                {"qualified_name": target, "repo_url": repo},
                dict(FIXTURE_EVIDENCE),
            )

        nodes = [
            node("R", "Class"),
            node("R.m", "Method"),
            node("R.m.inner", "Function"),
            node("X", "Function"),
            node("Y", "Function"),
        ]
        rels = [
            edge("CONTAINS", "R", "R.m"),
            edge("CONTAINS", "R.m", "R.m.inner"),
            edge("CALLS", "X", "R.m.inner"),
            edge("CALLS", "R.m", "Y"),
            # A dependency inside the change set is not a dependent.
            edge("CALLS", "R.m", "R.m.inner"),
        ]
        snapshot = "snapshot-" + uuid4().hex
        meta = ToolExecutionMetadata(
            "fixture",
            "1",
            0,
            custom_metrics={"snapshot_id": snapshot, "analysis_status": "succeeded"},
        )
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_tool_output("fixture", StandardizedOutput(nodes, rels, meta), repo)
        self.assertTrue(written.success, written.errors)
        impact = await self.service.get_impact("R", repo, snapshot_id=snapshot)
        # X calls a nested member of R; R's own calls out (to Y) are not impact.
        self.assertEqual(
            [(i["element"]["name"], i["depth"], i["changed"]) for i in impact["items"]],
            [("X", 1, "R.m.inner")],
        )

    @unittest.skipUnless(SCIP_READY, "Provision the scip extra")
    async def test_scip_file_impact_is_resolved(self):
        fixture = Path(__file__).parent / "fixtures/scip_alias_reexport"
        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        output = await ScipAnalysisTool(fixture).analyze(repo)
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_tool_output("scip", output, repo)
        self.assertTrue(written.success, written.errors)
        impact = await self.service.get_file_impact(
            "a.ts", repo, snapshot_id=output.metadata.custom_metrics["snapshot_id"]
        )
        self.assertEqual(
            [
                (i["element"]["path"], i["depth"], i["evidence_type"])
                for i in impact["items"]
            ],
            [("b.ts", 1, "resolved"), ("c.ts", 1, "resolved")],
        )

    @unittest.skipUnless(SCIP_READY, "Provision the scip extra")
    @unittest.skipUnless(GO_READY, "Provision the go grammar")
    async def test_go_implementations_reach_interface_callers(self):
        files = {
            "store.go": "package app\n\n"
            "type Store interface{ Get(k string) string }\n\n"
            "type Mem struct{}\n\n"
            "func (Mem) Get(k string) string { return k }\n\n"
            "type Disk struct{}\n\n"
            "func (Disk) Get(k string) string { return k }\n\n"
            'func Load(s Store) string { return s.Get("k") }\n',
        }

        class GoTool(TreeSitterTool):
            async def analyze(self, repo_url, **options):
                return await super().analyze(repo_url, languages=("go",))

        repo, snapshot, names = await self.write(GoTool, files, "tree-sitter")
        impact = await self.service.get_impact(
            names["Mem.Get"], repo, snapshot_id=snapshot
        )
        # The interface method dispatches to Mem.Get, so the interface's
        # callers are reached; the other implementation is not.
        self.assertEqual(
            [(row[0], row[1], row[3]) for row in self.rows(impact)],
            [
                ("Store.Get", 1, ["DISPATCHES_TO"]),
                ("Load", 2, ["CALLS", "DISPATCHES_TO"]),
            ],
        )
        interface = await self.service.get_impact(
            names["Store"], repo, snapshot_id=snapshot
        )
        self.assertEqual(
            sorted((row[0], row[3]) for row in self.rows(interface)),
            [
                ("Disk", ["IMPLEMENTS"]),
                ("Load", ["CALLS"]),
                ("Mem", ["IMPLEMENTS"]),
            ],
        )

    async def _publishers(self, files, language):
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={language})
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        names = {
            n.properties["name"]: n.properties["qualified_name"]
            for n in trees.nodes
            if "Symbol" in n.labels
        }
        reached = {}
        for subject in ("load", "other"):
            radius = await self.service.get_blast_radius(
                names[subject],
                repo,
                snapshot_id=snapshot,
                view="entry_points",
                failure=False,
            )
            reached[subject] = sorted(
                e["chain"].split(" > ")[0]
                for g in radius["groups"]
                for e in g["examples"]
            )
        return reached

    async def test_a_caller_publishes_what_the_change_reaches(self):
        # handle calls load and other: what it publishes from load's value
        # changes with load, what it publishes from other's with other.
        reached = await self._publishers(
            {
                "app.py": "from kafka import KafkaProducer, KafkaConsumer\n\n"
                "producer = KafkaProducer()\n\n\n"
                "def load():\n    return 1\n\n\n"
                "def other():\n    return 2\n\n\n"
                "def handle():\n"
                "    value = load()\n"
                '    producer.send("orders", value)\n'
                '    producer.send("audit", other())\n\n\n'
                "def orders():\n"
                '    for m in KafkaConsumer("orders"):\n        print(m)\n\n\n'
                "def audit():\n"
                '    for m in KafkaConsumer("audit"):\n        print(m)\n',
            },
            "python",
        )
        self.assertEqual(
            reached, {"load": ["handle", "orders"], "other": ["audit", "handle"]}
        )

    @unittest.skipUnless(GO_READY, "Provision the go grammar")
    async def test_a_go_caller_publishes_what_the_change_reaches(self):
        reached = await self._publishers(
            {
                "go.mod": "module example.com/fx\n\ngo 1.22\n\n"
                "require github.com/nats-io/nats.go v1.37.0\n",
                "main.go": 'package main\n\nimport "github.com/nats-io/nats.go"\n\n'
                'func load() []byte { return []byte("a") }\n\n'
                'func other() []byte { return []byte("b") }\n\n'
                "func handle(nc *nats.Conn) {\n"
                "\tvalue := load()\n"
                '\tnc.Publish("orders", value)\n'
                '\tnc.Publish("audit", other())\n}\n\n'
                "func orders(nc *nats.Conn) {\n"
                '\tnc.Subscribe("orders", func(m *nats.Msg) {})\n}\n\n'
                "func audit(nc *nats.Conn) {\n"
                '\tnc.Subscribe("audit", func(m *nats.Msg) {})\n}\n',
            },
            "go",
        )
        self.assertEqual(
            reached, {"load": ["handle", "orders"], "other": ["audit", "handle"]}
        )

    async def test_implementations_are_resolved_dependents(self):
        fixture = Path(__file__).parent / "fixtures/scip_implementations"
        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        output = await ScipAnalysisTool(fixture).analyze(repo)
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_tool_output("scip", output, repo)
        self.assertTrue(written.success, written.errors)
        base = next(
            n.properties["qualified_name"]
            for n in output.nodes
            if n.properties.get("display_name") == "Base"
        )
        impact = await self.service.get_impact(
            base, repo, snapshot_id=output.metadata.custom_metrics["snapshot_id"]
        )
        self.assertEqual(
            sorted(
                (
                    i["element"]["display_name"],
                    i["evidence_type"],
                    i["edges"][0]["type"],
                )
                for i in impact["items"]
            ),
            [("Dog", "resolved", "IMPLEMENTS"), ("Shadow", "resolved", "IMPLEMENTS")],
        )

    @unittest.skipUnless(JAVA_READY, "Provision the java grammar")
    async def test_impact_crosses_http_contracts(self):
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        with tempfile.TemporaryDirectory() as directory:
            for path, content in SERVICES.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"java"})
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        names = {
            n.properties["name"]: n.properties["qualified_name"]
            for n in trees.nodes
            if "Symbol" in n.labels
        }
        impact = await self.service.get_impact(
            names["StatsController.compute"], repo, snapshot_id=snapshot, max_depth=5
        )
        rows = self.rows(impact)
        self.assertEqual(
            [row for row in rows if not row[0].endswith(".java")],
            [
                ("StatsController.latest", 1, "name_matched", ["CALLS"]),
                ("GET /stats/latest", 2, "name_matched", ["HANDLES", "CALLS"]),
                (
                    "StatsReader.read",
                    3,
                    "name_matched",
                    ["REQUESTS", "HANDLES", "CALLS"],
                ),
                (
                    "StatsReader.twice",
                    4,
                    "name_matched",
                    ["CALLS", "REQUESTS", "HANDLES", "CALLS"],
                ),
            ],
        )
        self.assertEqual(
            impact["forward_relations"],
            ["HANDLES", "PUBLISHES", "WRITES", "WRITES_COLUMN"],
        )
        self.assertIn(
            "forwards over HANDLES, PUBLISHES, WRITES, WRITES_COLUMN edges",
            impact["semantics"],
        )
        # Edges are listed from the dependent towards the change.
        # From the handler, the contract hops are pattern matched.
        handler = await self.service.get_impact(
            names["StatsController.latest"], repo, snapshot_id=snapshot
        )
        self.assertEqual(
            self.rows(handler)[:2],
            [
                ("GET /stats/latest", 1, "pattern_matched", ["HANDLES"]),
                ("StatsReader.read", 2, "pattern_matched", ["REQUESTS", "HANDLES"]),
            ],
        )
        self.assertEqual(
            [e["rule_id"] for e in self.rows_edges(handler)[1]],
            [
                "service-contracts.http-service-path",
                "service-contracts.spring-route-mapping",
            ],
        )
        # A requester depends on the route; the route does not depend on it,
        # so neither the route nor its handler is affected by the requester.
        reader = await self.service.get_impact(
            names["StatsReader.read"], repo, snapshot_id=snapshot, max_depth=5
        )
        self.assertNotIn("GET /stats/latest", [row[0] for row in self.rows(reader)])
        self.assertNotIn(
            "StatsController.latest", [row[0] for row in self.rows(reader)]
        )

    async def test_blast_radius_counts_dependents_and_chains_to_entry_points(self):
        sources = {
            **SOURCES,
            # A call the analysis cannot bind: it names the change, so the
            # answer says it may be one more caller.
            "dyn.py": "def dyn(obj):\n    return obj.helper()\n",
            "tests/test_base.py": "from base import helper\n\n"
            "def test_helper():\n    assert helper() == 1\n",
        }
        repo, snapshot, names = await self.write(TreeSitterTool, sources, "tree-sitter")
        radius = await self.service.get_blast_radius(
            names["helper"],
            repo,
            snapshot_id=snapshot,
            view="entry_points",
            failure=False,
        )
        self.assertEqual(radius["subject"], "helper (base.py:5)")
        self.assertEqual(
            (radius["dependents"], radius["files"], radius["by_depth"]),
            (5, 3, {"1": 3, "2": 1, "3": 1}),
        )
        self.assertEqual(
            radius["entry_points"], {"module": 1, "uncalled": 1, "test": 1}
        )
        # Grouped by role and component, each group with its count and
        # examples; the module and the plain function are grouped by where
        # they are.
        self.assertEqual(
            [
                (
                    g["id"],
                    g["count"],
                    [
                        (e.get("entry"), e["hops"], e.get("chain"))
                        for e in g["examples"]
                    ],
                )
                for g in radius["groups"]
            ],
            [
                (
                    "module:./",
                    1,
                    [
                        (
                            "app.py (top level)",
                            3,
                            "app.py (top level) > top > use > helper",
                        )
                    ],
                ),
                (
                    "uncalled:./",
                    1,
                    [("Base.run (base.py:2)", 1, "Base.run > helper")],
                ),
                (
                    "test:tests/",
                    1,
                    [("test_helper (tests/test_base.py:3)", 1, "test_helper > helper")],
                ),
            ],
        )
        self.assertEqual(
            radius["by_component"],
            [
                {
                    "id": "component:./",
                    "dependents": 4,
                    "files": 2,
                    "entry_points": {"module": 1, "uncalled": 1},
                },
                {
                    "id": "component:tests/",
                    "dependents": 1,
                    "files": 1,
                    "entry_points": {"test": 1},
                },
            ],
        )
        # One group, in full: its entry points from an offset.
        expanded = await self.service.get_blast_radius(
            names["helper"],
            repo,
            snapshot_id=snapshot,
            group="component:./",
            view="entry_points",
            failure=False,
        )
        self.assertEqual(
            [(e["role"], e["entry"]) for e in expanded["entries"]],
            [("module", "app.py (top level)"), ("uncalled", "Base.run (base.py:2)")],
        )
        self.assertEqual(expanded["group"], {"id": "component:./", "count": 2})
        page = await self.service.get_blast_radius(
            names["helper"],
            repo,
            snapshot_id=snapshot,
            group="component:./",
            offset=1,
            max_entries=1,
            view="entry_points",
            failure=False,
        )
        self.assertEqual(
            ([e["entry"] for e in page["entries"]], page["remaining"]),
            (["Base.run (base.py:2)"], 0),
        )
        with self.assertRaisesRegex(ValueError, "no group"):
            await self.service.get_blast_radius(
                names["helper"],
                repo,
                snapshot_id=snapshot,
                group="api:nope",
                view="entry_points",
                failure=False,
            )
        completeness = radius["completeness"]
        self.assertEqual(completeness["walk"], "complete over the stored links")
        self.assertEqual(completeness["unresolved_calls_with_these_names"], 1)
        self.assertEqual(completeness["unresolved_by_name"], {"helper": 1})
        # Tests left out, and a depth limit that cuts the walk: what it
        # stopped at is called, so it is no entry point, and the answer says
        # the walk was cut.
        near = await self.service.get_blast_radius(
            names["helper"],
            repo,
            snapshot_id=snapshot,
            max_depth=1,
            exclude_tests=True,
            view="entry_points",
            failure=False,
        )
        self.assertEqual(near["dependents"], 2)
        self.assertEqual(near["entry_points"], {"uncalled": 1})
        self.assertEqual(
            near["completeness"]["walk"],
            "cut at depth 1: 1 declarations there have callers",
        )
        # A place names the declaration there, and a file all of its own.
        place = await self.service.get_blast_radius(
            "base.py:5",
            repo,
            snapshot_id=snapshot,
            max_entries=0,
            view="entry_points",
            failure=False,
        )
        self.assertEqual(place["dependents"], radius["dependents"])
        # No examples, but every group still counted.
        self.assertEqual(
            [(g["id"], g["count"], "examples" in g) for g in place["groups"]],
            [
                ("module:./", 1, False),
                ("uncalled:./", 1, False),
                ("test:tests/", 1, False),
            ],
        )
        whole = await self.service.get_blast_radius(
            "base.py", repo, snapshot_id=snapshot, view="entry_points", failure=False
        )
        self.assertEqual(whole["changed_declarations"], 4)
        with self.assertRaisesRegex(ValueError, "nothing named"):
            await self.service.get_blast_radius(
                "nope", repo, snapshot_id=snapshot, view="entry_points", failure=False
            )
        # A member by its last name part, or as file:name.
        # A qualified name whose id part was copied wrong is still that
        # file's declaration of that name.
        wrong_id = f"{repo}::app.py::Child.go2::0123abcd"
        for subject in ("go2", "app.py:go2", "app.py:Child.go2", wrong_id):
            member = await self.service.get_blast_radius(
                subject, repo, snapshot_id=snapshot, view="entry_points", failure=False
            )
            self.assertEqual(member["subject"], "Child.go2 (app.py:6)")
        with self.assertRaisesRegex(ValueError, "nothing named"):
            await self.service.get_blast_radius(
                "base.py:go2", repo, snapshot_id=snapshot, failure=False
            )

    @unittest.skipUnless(SCIP_READY, "Provision the scip extra")
    @unittest.skipUnless(GO_READY, "Provision the go grammar")
    async def test_blast_radius_reaches_jobs_a_caller_runs_inside_the_change(self):
        files = {
            "jobs.go": "package app\n\n"
            "type Job interface{ Run() }\n\n"
            "type Clean struct{}\n\n"
            "func (Clean) Run() {}\n\n"
            "type Sync struct{}\n\n"
            "func (Sync) Run() {}\n\n"
            "func Lock(k string, f func()) { f() }\n\n"
            'func Other() { Lock("x", nil) }\n\n'
            "func Runner(j Job) {\n"
            '\tLock("k", func() {\n\t\tj.Run()\n\t})\n}\n',
        }

        class GoTool(TreeSitterTool):
            async def analyze(self, repo_url, **options):
                return await super().analyze(repo_url, languages=("go",))

        repo, snapshot, names = await self.write(GoTool, files, "tree-sitter")
        radius = await self.service.get_blast_radius(
            names["Lock"],
            repo,
            snapshot_id=snapshot,
            max_entries=10,
            view="entry_points",
            failure=False,
        )
        chains = sorted(e.get("chain") for g in radius["groups"] for e in g["examples"])
        # Runner runs each job inside Lock: the jobs are reached too.
        self.assertEqual(radius["entry_points"], {"run": 2, "uncalled": 2})
        self.assertEqual(
            chains,
            ["Clean.Run > Lock", "Other > Lock", "Runner > Lock", "Sync.Run > Lock"],
        )

    async def test_a_check_applied_as_a_decorator_or_wrapper_guards(self):
        files = {
            "app.py": "def load(key):\n    return key\n\n"
            "def authorize(f):\n    def wrapper(*a):\n        return f(*a)\n"
            "    return wrapper\n\n"
            "@authorize\ndef view_a():\n    return load(1)\n\n"
            "def view_b():\n    return load(2)\n\n"
            "def routes():\n    return [authorize(view_b)]\n\n"
            "def public_routes():\n    return [open_view]\n\n"
            "def open_view():\n    return load(3)\n",
        }

        class PythonTool(TreeSitterTool):
            async def analyze(self, repo_url, **options):
                return await super().analyze(repo_url, languages=("python",))

        repo, snapshot, names = await self.write(PythonTool, files, "tree-sitter")
        radius = await self.service.get_blast_radius(
            names["load"],
            repo,
            snapshot_id=snapshot,
            max_entries=10,
            view="entry_points",
            guard=names["authorize"],
        )
        chains = sorted(e.get("chain") for g in radius["groups"] for e in g["examples"])
        # view_a is decorated with the check and view_b is wrapped in it
        # where it is registered: only open_view skips it.
        self.assertEqual(chains, ["public_routes > open_view > load"])
        self.assertEqual(
            sorted(e.split(" ", 1)[1] for e in radius["guard"]["guarded_examples"]),
            ["view_a (calls @authorize)", "view_b (calls authorize)"],
        )

    async def test_a_guarded_walk_lists_only_paths_that_skip_the_check(self):
        files = {
            "app.py": "def load(key):\n    return key\n\n"
            "def check(user):\n    return user\n\n"
            "def require(user):\n    check(user)\n\n"
            "def helper():\n    return load(4)\n\n"
            "def view_a(user):\n    check(user)\n    return load(1)\n\n"
            "def view_b(user):\n    require(user)\n    return load(2)\n\n"
            "def view_c(user):\n    check(user)\n    return helper()\n\n"
            "def job():\n    return load(3)\n\n"
            "def notify():\n    return helper()\n",
            # Called only by a test, the job is still an entry point.
            # A test that checks and loads is left out with the tests.
            "test_app.py": "from app import check, job, load\n\n\n"
            "def test_job():\n    job()\n\n\n"
            "def test_load():\n    check(1)\n    load(5)\n",
        }

        class PythonTool(TreeSitterTool):
            async def analyze(self, repo_url, **options):
                return await super().analyze(repo_url, languages=("python",))

        repo, snapshot, names = await self.write(PythonTool, files, "tree-sitter")
        options = dict(
            snapshot_id=snapshot,
            max_entries=10,
            view="entry_points",
            exclude_tests=True,
        )
        whole = await self.service.get_blast_radius(names["load"], repo, **options)
        self.assertNotIn("guard", whole)
        radius = await self.service.get_blast_radius(
            names["load"], repo, guard=names["check"], **options
        )
        chains = sorted(e.get("chain") for g in radius["groups"] for e in g["examples"])
        # view_a and view_c call the check, view_b calls a wrapper of it
        # (require reaches no data): only the job and notify skip it.
        self.assertEqual(chains, ["job > load", "notify > helper > load"])
        self.assertEqual(radius["guard"]["guard"], ["check"])
        self.assertEqual(radius["guard"]["guarded_declarations"], 3)
        self.assertEqual(
            [e.split(" ", 1)[1] for e in radius["guard"]["guarded_examples"]],
            ["view_a (calls check)", "view_b (calls require)", "view_c (calls check)"],
        )
        places = await self.service.get_blast_radius(
            names["load"], repo, snapshot_id=snapshot, guard=names["check"]
        )
        # With the tests in, the test that checks counts as guarded too.
        self.assertEqual(places["guard"]["guarded_declarations"], 4)
        with self.assertRaises(ValueError):
            await self.service.get_blast_radius(
                names["load"], repo, guard=" ", **options
            )
        # A misnamed guard beside a real one is named, the check still runs.
        mixed = await self.service.get_blast_radius(
            names["load"], repo, guard=[names["check"], "no_such_check"], **options
        )
        self.assertEqual(mixed["guard"]["guarded_declarations"], 3)
        self.assertIn("no_such_check", mixed["guard"]["guard_not_found"])
        with self.assertRaises(ValueError):
            await self.service.get_blast_radius(
                names["load"], repo, guard="no_such_check", **options
            )

    async def test_a_check_deciding_as_the_guard_does_guards_too(self):
        # check and check_read decide on the same callees (members, grant);
        # check_post shares only one of the two, log is used everywhere.
        files = {
            "app.py": "def load(key):\n    return key\n\n"
            "def log(x):\n    return x\n\n"
            "def members(user):\n    log(user)\n    return [user]\n\n"
            "def grant(roles, perm):\n    log(perm)\n    return perm in roles\n\n"
            "def check(user, perm):\n    log(user)\n"
            "    return grant(members(user), perm)\n\n"
            "def check_read(user):\n    log(user)\n"
            "    return grant(members(user), 'read')\n\n"
            "def check_post(user):\n    return grant([user], 'post')\n\n"
            "def view_a(u):\n    check(u, 1)\n    log(u)\n    return load(1)\n\n"
            "def view_b(u):\n    check_read(u)\n    log(u)\n    return load(2)\n\n"
            "def view_c(u):\n    check_post(u)\n    log(u)\n    return load(3)\n\n"
            "def view_d(u):\n    check(u, 2)\n    return load(4)\n\n"
            "def view_e(u):\n    check(u, 3)\n    return load(5)\n\n"
            "def view_f(u):\n    check(u, 4)\n    return load(6)\n",
        }

        class PythonTool(TreeSitterTool):
            async def analyze(self, repo_url, **options):
                return await super().analyze(repo_url, languages=("python",))

        repo, snapshot, names = await self.write(PythonTool, files, "tree-sitter")
        radius = await self.service.get_blast_radius(
            names["load"],
            repo,
            snapshot_id=snapshot,
            max_entries=10,
            view="entry_points",
            guard=names["check"],
        )
        chains = sorted(e.get("chain") for g in radius["groups"] for e in g["examples"])
        # view_b runs the same decision through check_read: only view_c,
        # whose check reads other data, skips it.
        self.assertEqual(chains, ["view_c > load"])
        self.assertEqual(
            radius["guard"]["same_check"],
            ["check_read decides as check does: both call grant, members"],
        )
        self.assertIn(
            "view_b (calls check_read)",
            [e.split(" ", 1)[1] for e in radius["guard"]["guarded_examples"]],
        )

    async def test_blast_radius_reaches_jobs_run_inside_a_method_call(self):
        # The lock is a method (m.Using(...)): its CALLS edge sits at
        # `Using`, where runs_in must name it too.
        files = {
            "jobs.go": "package app\n\n"
            "type Job interface{ Run() }\n\n"
            "type Clean struct{}\n\n"
            "func (Clean) Run() {}\n\n"
            "type Mutex struct{}\n\n"
            "func (Mutex) Using(k string, f func()) { f() }\n\n"
            "type Runner struct{ mutex Mutex }\n\n"
            "func (r Runner) Start(j Job) {\n"
            '\tr.mutex.Using("k", func() {\n\t\tj.Run()\n\t})\n}\n',
        }

        class GoTool(TreeSitterTool):
            async def analyze(self, repo_url, **options):
                return await super().analyze(repo_url, languages=("go",))

        repo, snapshot, names = await self.write(GoTool, files, "tree-sitter")
        radius = await self.service.get_blast_radius(
            names["Mutex.Using"],
            repo,
            snapshot_id=snapshot,
            max_entries=10,
            view="entry_points",
            failure=False,
        )
        chains = sorted(e.get("chain") for g in radius["groups"] for e in g["examples"])
        self.assertIn("Clean.Run > Mutex.Using", chains)

    async def test_blast_radius_groups_methods_a_framework_runs_by_their_class(self):
        sources = {
            "base.py": "def helper():\n    return 1\n",
            "svc.py": "from base import helper\n\n\n"
            "def register(cls):\n    return cls\n\n\n"
            "@register\nclass Service:\n"
            "    def handle(self):\n        return helper()\n\n"
            "    def other(self):\n        return helper()\n",
        }
        repo, snapshot, names = await self.write(TreeSitterTool, sources, "tree-sitter")
        radius = await self.service.get_blast_radius(
            names["helper"],
            repo,
            snapshot_id=snapshot,
            max_entries=1,
            view="entry_points",
            failure=False,
        )
        # Nothing calls the methods, but the class is decorated: a framework
        # or container runs them. One group, both counted, one example.
        self.assertEqual(radius["entry_points"], {"managed": 2})
        (group,) = radius["groups"]
        self.assertEqual(
            (group["id"], group["count"], group["file"], group["header"]),
            ("managed:Service", 2, "svc.py", "@register class Service:"),
        )
        self.assertEqual(
            group["examples"],
            [{"line": 10, "hops": 1, "chain": "Service.handle > helper"}],
        )

    @unittest.skipUnless(JAVA_READY, "Provision the java grammar")
    async def test_blast_radius_crosses_services_to_their_entry_points(self):
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        with tempfile.TemporaryDirectory() as directory:
            for path, content in SERVICES.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"java"})
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        names = {
            n.properties["name"]: n.properties["qualified_name"]
            for n in trees.nodes
            if "Symbol" in n.labels
        }
        radius = await self.service.get_blast_radius(
            names["StatsController.compute"],
            repo,
            snapshot_id=snapshot,
            view="entry_points",
            failure=False,
        )
        # The reader's class names no base type and carries no annotation.
        self.assertEqual(radius["entry_points"], {"api": 1, "uncalled": 1})
        self.assertEqual(
            [
                (g["id"], g.get("header"), e.get("serves"), e["chain"])
                for g in radius["groups"]
                for e in g["examples"]
            ],
            [
                (
                    "api:StatsController",
                    '@RestController @RequestMapping("/stats") public class StatsController',
                    "GET /stats/latest",
                    "StatsController.latest > StatsController.compute",
                ),
                (
                    "uncalled:web/src/",
                    None,
                    None,
                    "StatsReader.twice > StatsReader.read > "
                    "[HttpRoute GET /stats/latest] > StatsController.latest > "
                    "StatsController.compute",
                ),
            ],
        )
        self.assertEqual(radius["crosses_contracts"], ["HttpRoute GET /stats/latest"])
        # A contract is a subject too: its clients and their callers.
        route = await self.service.get_blast_radius(
            "GET /stats/latest",
            repo,
            snapshot_id=snapshot,
            view="entry_points",
            failure=False,
        )
        self.assertEqual(
            [e["chain"] for g in route["groups"] for e in g["examples"]],
            ["StatsReader.twice > StatsReader.read > [HttpRoute GET /stats/latest]"],
        )

    @unittest.skipUnless(JAVA_READY, "Provision the java grammar")
    async def test_contract_impact_reaches_providers_clients_and_callers(self):
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        with tempfile.TemporaryDirectory() as directory:
            for path, content in SERVICES.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"java"})
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        found = await self.service.search_contracts(
            "stats/LATEST", repo, snapshot_id=snapshot
        )
        self.assertEqual(
            [
                (i["kind"], i["name"], i["providers"], i["clients"])
                for i in found["items"]
            ],
            [("HttpRoute", "GET /stats/latest", 1, 1)],
        )
        self.assertEqual(
            (
                await self.service.search_contracts(
                    "stats", repo, snapshot_id=snapshot, kind="DbTable"
                )
            )["items"],
            [],
        )
        with self.assertRaises(ValueError):
            await self.service.search_contracts(
                "", repo, snapshot_id=snapshot, kind="Route"
            )
        route = found["items"][0]["qualified_name"]
        impact = await self.service.get_contract_impact(
            route, repo, snapshot_id=snapshot, max_depth=3
        )
        self.assertEqual(
            [(p["name"], p["relations"]) for p in impact["providers"]],
            [("StatsController.latest", ["HANDLES"])],
        )
        self.assertFalse(impact["providers_truncated"])
        # Providers are named as declarations, with the lines of their
        # edges to the contract; clients carry the lines of their requests.
        self.assertEqual(
            [
                (
                    p["kind"],
                    p["file_path"],
                    p["start_line"],
                    p["end_line"],
                    p["signature"],
                    p["top_level"],
                    p["lines"],
                    p["source_roles"],
                )
                for p in impact["providers"]
            ],
            [
                (
                    "Method",
                    "stats/src/main/java/s/StatsController.java",
                    6,
                    7,
                    '@GetMapping("/latest")\n  public String latest()',
                    False,
                    [6],
                    [],
                )
            ],
        )
        self.assertEqual(
            [
                (i["element"]["name"], i["element"]["signature"], i["lines"])
                for i in impact["items"]
            ],
            [
                ("StatsReader.read", "public String read()", [5]),
                ("StatsReader.twice", "public String twice()", [6]),
            ],
        )
        self.assertEqual(
            [
                (row[0], row[1], row[3], item["impact"])
                for row, item in zip(self.rows(impact), impact["items"])
                if not row[0].endswith(".java")
            ],
            [
                ("StatsReader.read", 1, ["REQUESTS"], "direct"),
                ("StatsReader.twice", 2, ["CALLS", "REQUESTS"], "transitive"),
            ],
        )
        # The smallest budget still answers, within it.
        small = await self.service.get_contract_impact(
            route, repo, snapshot_id=snapshot, max_output_bytes=2048
        )
        self.assertLessEqual(
            len(json.dumps(small, sort_keys=True, ensure_ascii=False).encode()), 2048
        )
        with self.assertRaises(ValueError):
            await self.service.get_contract_impact(
                route, repo, snapshot_id=snapshot, max_output_bytes=2047
            )

    async def test_impact_action_follows_the_change(self):
        repo, snapshot, names = await self.write(TreeSitterTool, SOURCES, "tree-sitter")
        signature = await self.service.get_impact(
            names["helper"], repo, snapshot_id=snapshot, max_depth=5
        )
        self.assertEqual(
            sorted(
                (item["element"]["name"], item["depth"], item["action"])
                for item in signature["items"]
                if item["element"]["name"]
            ),
            [
                ("Base.run", 1, "must_change"),
                ("app.py", 3, "retest"),
                ("top", 2, "retest"),
                ("use", 1, "must_change"),
            ],
        )
        behaviour = await self.service.get_impact(
            names["helper"], repo, snapshot_id=snapshot, change="behaviour"
        )
        self.assertEqual({i["action"] for i in behaviour["items"]}, {"retest"})
        with self.assertRaises(ValueError):
            await self.service.get_impact(
                names["helper"], repo, snapshot_id=snapshot, change="contract"
            )

    @unittest.skipUnless(GO_READY, "Provision the go grammar")
    @needs_go
    async def test_router_middleware_guards_the_routes_it_runs_before(self):
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )
        from go_stubs import go_mod, go_stub_files

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            **go_stub_files(),
            "app/go.mod": go_mod("app", "github.com/gin-gonic/gin"),
            "app/main.go": "package main\n\n"
            'import "github.com/gin-gonic/gin"\n\n'
            "func load() int { return 1 }\n\n"
            "func check(c *gin.Context) bool { return true }\n\n"
            "func auth() gin.HandlerFunc {\n"
            "\treturn func(c *gin.Context) { check(c) }\n}\n\n"
            "func Private(c *gin.Context) { load() }\n\n"
            "func Admin(c *gin.Context) { load() }\n\n"
            "func Public(c *gin.Context) { load() }\n\n"
            "func main() {\n"
            "\tr := gin.Default()\n"
            '\tr.GET("/public", Public)\n'
            '\tapi := r.Group("/api", auth())\n'
            '\tapi.GET("/private", Private)\n'
            '\tadmin := r.Group("/admin")\n'
            "\tadmin.Use(auth())\n"
            '\tadmin.GET("/x", Admin)\n'
            "}\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"go"})
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        radius = await self.service.get_blast_radius(
            "load",
            repo,
            snapshot_id=snapshot,
            max_entries=10,
            view="entry_points",
            guard="check",
        )
        entries = sorted(
            e.get("chain").split(" > ")[0]
            for g in radius["groups"]
            for e in g["examples"]
        )
        # The group's middleware and the Use call guard Private and Admin.
        self.assertNotIn("Private", " ".join(entries))
        self.assertNotIn("Admin", " ".join(entries))
        self.assertIn("Public", " ".join(entries))
        self.assertEqual(
            sorted(
                e.split(" ", 1)[1]
                for e in radius["guard"]["guarded_examples"]
                if "middleware" in e
            ),
            ["Admin (calls middleware auth)", "Private (calls middleware auth)"],
        )

    @unittest.skipUnless(GO_READY, "Provision the go grammar")
    @needs_go
    async def test_a_datastore_failure_stops_where_go_code_handles_the_error(self):
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )
        from go_stubs import go_mod, go_stub_files

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            **go_stub_files(),
            "app/go.mod": go_mod("app", "github.com/redis/go-redis/v9"),
            "app/main.go": REDIS_FALLBACK_APP,
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"go"})
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        # A datastore is walked as a failure by default.
        radius = await self.service.get_blast_radius(
            "redis", repo, snapshot_id=snapshot
        )
        lines = sorted(
            line.split(" ", 1)[1]
            for g in radius["by_component"]
            for line in g["places"]
        )
        self.assertEqual(
            lines,
            [
                'Cached: calls Lookup, falls back to "default"',
                "Lookup: uses redis, the error passes to its callers",
                "Strict: calls Lookup, returns the error to its callers",
                "main: calls Strict (through Lookup), the program fails",
            ],
        )
        self.assertEqual(len(radius["behind_handled_errors"]), 1)
        self.assertTrue(
            radius["behind_handled_errors"][0].startswith(
                "1 place in 1 file behind Cached (app/main.go:"
            )
        )
        self.assertTrue(radius["says"].startswith("If datastore redis fails, "))

    @unittest.skipUnless(GO_READY, "Provision the go grammar")
    @needs_go
    async def test_blast_radius_reaches_redis_users_from_the_deployed_service(self):
        from deepthought.analysis.tools.components.tool import ComponentsTool
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )
        from go_stubs import go_mod, go_stub_files

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            **go_stub_files(),
            "app/go.mod": go_mod("app", "github.com/redis/go-redis/v9"),
            "app/main.go": REDIS_APP,
            "compose.yaml": (
                "services:\n"
                "  app:\n"
                "    build: ./app\n"
                "    environment:\n"
                "      REDIS_ADDR: cache:6379\n"
                "  cache:\n"
                "    image: redis:7\n"
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"go"})
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
            components = await ComponentsTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts, components], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        (cache,) = [
            n.properties["qualified_name"]
            for n in components.nodes
            if "Component" in n.labels and n.properties.get("name") == "cache"
        ]
        radius = await self.service.get_blast_radius(
            cache, repo, snapshot_id=snapshot, view="entry_points", failure=False
        )
        self.assertEqual(
            sorted(e["chain"] for g in radius["groups"] for e in g["examples"]),
            [
                "main > Lookup > [Datastore redis] > "
                "[EnvironmentVariable REDIS_ADDR] > [Component cache]",
            ],
        )
        self.assertIn("Datastore redis", radius["crosses_contracts"])
        # The datastore is a subject too.
        store = await self.service.get_blast_radius(
            "redis", repo, snapshot_id=snapshot, view="entry_points", failure=False
        )
        self.assertEqual(
            [e["chain"] for g in store["groups"] for e in g["examples"]],
            ["main > Lookup > [Datastore redis]"],
        )
        # A file's answer names the shared resource it uses: one call on it
        # reaches every user.
        source = await self.service.get_blast_radius(
            "app/main.go",
            repo,
            snapshot_id=snapshot,
            view="entry_points",
            failure=False,
        )
        self.assertEqual(
            source["shared_resources"],
            [
                {
                    "kind": "Datastore",
                    "subject": "redis",
                    "users": 1,
                    "used_by_change_as": ["USES_DATASTORE"],
                    "services": [cache],
                }
            ],
        )
        self.assertNotIn("shared_resources", store)
        # The startup map names it as a subject too.
        from deepthought.query.graph_map import snapshot_facts

        async with self.service.driver.session(
            database=self.service.database
        ) as session:
            facts = await session.execute_read(
                lambda tx: snapshot_facts(tx, repo, snapshot)
            )
        self.assertEqual(
            facts["shared"],
            [{"kind": "Datastore", "n": 1, "top": [{"name": "redis", "users": 1}]}],
        )
        self.assertEqual(
            facts["named_services"], [{"name": cache, "keys": 1, "datastore": True}]
        )

    @needs_go
    @unittest.skipUnless(SCIP_READY, "Provision the scip extra")
    async def test_a_changed_functions_result_reaches_the_field_it_is_stored_in(
        self,
    ):
        # load stores total's result in a field: the field holds the changed
        # value, so show, reading it, changes too; fetch hands the result
        # back to its callers.
        from deepthought.analysis.tools.scip import indexers

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            "app.py": "def total():\n    return 3\n\n\n"
            "class Report:\n"
            "    def __init__(self):\n        self.count = 0\n\n"
            "    def load(self):\n        self.count = total()\n\n"
            "    def show(self):\n"
            '        return "count: %d" % self.count\n\n\n'
            "def fetch():\n    return total()\n\n\n"
            "def page():\n    return fetch() + 1\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).write_text(content)
            report = indexers.index_workspace(
                Path(directory), Path(directory) / ".out", languages=("python",)
            )
            indexes = indexers.ingest_indexed(report, repo, Path(directory))
            trees = await TreeSitterTool(directory).analyze(
                repo, languages=("python",), scip_indexes=indexes
            )
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        (subject,) = [
            n.properties["qualified_name"]
            for n in trees.nodes
            if n.properties.get("name") == "total"
        ]
        radius = await self.service.get_blast_radius(
            subject, repo, snapshot_id=snapshot, failure=False
        )
        reached = {
            place.split(" ")[1].rstrip(":")
            for component in radius["by_component"]
            for place in component["places"]
        }
        self.assertEqual(
            reached, {"Report.load", "Report.count", "Report.show", "fetch", "page"}
        )

    @unittest.skipUnless(SCIP_READY, "Provision the scip extra")
    async def test_blast_radius_follows_a_variable_from_its_setter_to_its_readers(
        self,
    ):
        from deepthought.analysis.tools.scip import indexers
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )
        from go_stubs import go_mod, go_stub_files

        if not indexers.locate(indexers.INDEXERS["scip-go"]):
            self.skipTest("Install scip-go")
        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            **go_stub_files(),
            "manager/go.mod": go_mod(
                "example.test/manager", "k8s.io/api", "k8s.io/apimachinery"
            ),
            "manager/env.go": (
                "package manager\n\n"
                'import corev1 "k8s.io/api/core/v1"\n\n'
                "func Environment(class string) []corev1.EnvVar {\n"
                '\treturn []corev1.EnvVar{{Name: "WORKSPACE_CLASS", Value: class}}\n'
                "}\n"
            ),
            "supervisor/go.mod": "module example.test/supervisor\n\ngo 1.22\n",
            "supervisor/config.go": (
                "package main\n\n"
                "type Config struct {\n"
                '\tClass string `env:"WORKSPACE_CLASS"`\n'
                "}\n\n"
                "func describe(c Config) string { return c.Class }\n\n"
                "func main() { _ = describe(Config{}) }\n"
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            report = indexers.index_workspace(
                Path(directory),
                Path(directory) / ".out",
                languages=("go",),
            )
            indexes = indexers.ingest_indexed(report, repo, Path(directory))
            trees = await TreeSitterTool(directory).analyze(
                repo, languages=("go",), scip_indexes=indexes
            )
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        (setter,) = [
            n.properties["qualified_name"]
            for n in trees.nodes
            if n.properties.get("name") == "Environment"
        ]
        radius = await self.service.get_blast_radius(
            setter, repo, snapshot_id=snapshot, view="entry_points", failure=False
        )
        # The setter sets the variable a decoder fills the field from: the
        # field's readers, and their callers, change with it.
        self.assertEqual(
            [
                e["chain"]
                for g in radius["groups"]
                for e in g["examples"]
                if "chain" in e
            ],
            [
                "main > describe > Config.Class > "
                "[EnvironmentVariable WORKSPACE_CLASS] > Environment",
            ],
        )
        self.assertIn(
            "EnvironmentVariable WORKSPACE_CLASS", radius["crosses_contracts"]
        )

    @needs_go
    async def test_blast_radius_reaches_json_rpc_clients_in_other_languages(self):
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )
        from go_stubs import go_mod, go_stub_files

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            **go_stub_files(),
            "protocol/go/go.mod": go_mod(
                "example.test/protocol", "github.com/sourcegraph/jsonrpc2", depth=2
            ),
            "protocol/go/service.go": (
                "package protocol\n\n"
                'import (\n\t"context"\n\n\t"github.com/sourcegraph/jsonrpc2"\n)\n\n'
                "type API struct{ C jsonrpc2.JSONRPC2 }\n\n"
                "func (a *API) GetWorkspace(ctx context.Context) error {\n"
                '\treturn a.C.Call(ctx, "getWorkspace", nil, nil)\n'
                "}\n\n"
                "func Run(a *API) { _ = a.GetWorkspace(context.Background()) }\n"
            ),
            "protocol/src/service.ts": (
                "import { JsonRpcProxy } from '@theia/core';\n"
                "export interface Server {\n"
                "    getWorkspace(id: string): Promise<string>;\n"
                "}\n"
                "export type ServerProxy = JsonRpcProxy<Server>;\n"
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(
                repo, languages={"go", "typescript"}
            )
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        (method,) = [
            n.properties["qualified_name"]
            for n in trees.nodes
            if n.properties.get("name") == "Server.getWorkspace"
        ]
        radius = await self.service.get_blast_radius(
            method, repo, snapshot_id=snapshot, view="entry_points", failure=False
        )
        self.assertEqual(
            sorted(
                e["chain"]
                for g in radius["groups"]
                for e in g["examples"]
                if "chain" in e
            ),
            [
                "Run > API.GetWorkspace (receives value from) "
                "[JsonRpcMethod getWorkspace] > Server.getWorkspace",
            ],
        )

    async def test_a_changed_value_comes_back_to_the_clients_of_a_route(self):
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            "pyproject.toml": '[project]\nname = "agent"\n',
            "agent/api.py": "import os\n"
            "from fastapi import FastAPI\n"
            "\n"
            "app = FastAPI()\n"
            "\n"
            "def exposed():\n"
            '    return os.environ.get("EXPOSED_PORTS")\n'
            "\n"
            '@app.get("/ports")\n'
            "def ports():\n"
            "    found = exposed()\n"
            '    return {"ports": found}\n'
            "\n"
            '@app.get("/health")\n'
            "def health():\n"
            '    return {"ok": True}\n',
            "cli/ports.py": "import requests\n"
            "\n"
            "def show(text):\n"
            "    print(text)\n"
            "\n"
            "def list_ports():\n"
            '    answer = requests.get("http://agent/ports")\n'
            "    show(answer.text)\n"
            "\n"
            "def check():\n"
            '    requests.get("http://agent/health")\n',
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"python"})
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        radius = await self.service.get_blast_radius(
            "EXPOSED_PORTS", repo, snapshot_id=snapshot, view="entry_points"
        )
        chains = sorted(
            e["chain"] for g in radius["groups"] for e in g["examples"] if "chain" in e
        )
        # ports answers its route with what exposed returns; the CLI that
        # requests the route gets it back and shows it. The health route's
        # client gets nothing.
        self.assertTrue(
            any(
                c.startswith(
                    "show (receives value from) list_ports (receives value from) [HttpRoute GET /ports]"
                )
                for c in chains
            ),
            chains,
        )
        self.assertFalse(any("check" in c for c in chains), chains)

    async def test_a_client_resending_an_answers_id_reaches_only_that_handler(self):
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            "pyproject.toml": '[project]\nname = "agent"\n',
            "agent/api.py": "from fastapi import FastAPI\n"
            "\n"
            "app = FastAPI()\n"
            "\n"
            "def new_run_id():\n"
            "    return 42\n"
            "\n"
            "def forward(run_id):\n"
            '    return {"run_id": run_id}\n'
            "\n"
            '@app.post("/runs")\n'
            "def start_run():\n"
            "    found = new_run_id()\n"
            '    return {"run_id": found}\n'
            "\n"
            '@app.post("/runs/{run_id}/update")\n'
            "def update_run(run_id: int):\n"
            "    return forward(run_id)\n",
            "cli/runs.py": "import requests\n"
            "\n"
            "def interrupt():\n"
            '    answer = requests.post("http://agent/runs")\n'
            '    run_id = answer.json()["run_id"]\n'
            '    requests.post(f"http://agent/runs/{run_id}/update")\n',
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"python"})
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        radius = await self.service.get_blast_radius(
            "new_run_id", repo, snapshot_id=snapshot, view="entry_points"
        )
        chains = sorted(
            e["chain"] for g in radius["groups"] for e in g["examples"] if "chain" in e
        )
        names = " ".join(chains)
        # The client gets the changed id back and sends it to the update
        # route: that route's handler receives it and must accept its new
        # form; what the handler goes on to do (forward) handles requests of
        # its kind, not the changed answer.
        self.assertIn("update_run", names, chains)
        self.assertNotIn("forward", names, chains)

    async def test_a_guarded_walk_says_where_the_data_goes_once_read(self):
        from deepthought.analysis.tools.data_contracts.tool import DataContractTool
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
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
            "    return user == key\n"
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
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"python"})
            tables = await DataContractTool(Path(directory)).analyze(
                repo, languages=["python"]
            )
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, tables, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        options = dict(snapshot_id=snapshot, exclude_tests=True)
        plain = await self.service.get_blast_radius("accounts", repo, **options)
        self.assertNotIn("goes_out", plain)
        radius = await self.service.get_blast_radius(
            "accounts", repo, guard="can_view", **options
        )
        out = radius["goes_out"]
        # The digest job mails the account without the check; share checks
        # it, then mails it to someone the check did not ask about. The
        # handler answering with it (show returns it; share returns nothing)
        # answers the caller the check asked about, so it is only counted,
        # and the mail handler holds what share sent: its way out is share's
        # request.
        self.assertEqual(
            out["ways_out"],
            [
                "app/api.py:33 digest: sends it in a request to POST /mail "
                "(no check on the way)",
                "app/api.py:28 share: sends it in a request to POST /mail "
                "(after can_view)",
            ],
        )
        self.assertIn("1 replies after the check", out["says"])

    async def test_ways_out_are_checked_on_every_path_and_by_the_routes_package(
        self,
    ):
        # notify mails the account through a client library. share checks
        # the account and hands it to notify; the digest job reads it through
        # two helpers and hands it to notify too, without the check, on a
        # longer path. post_hook checks it and sends it to a webhook through
        # the same client: the route is served through the web framework,
        # so that is no answer to the caller the check asked about.
        from deepthought.analysis.tools.components.tool import ComponentsTool
        from deepthought.analysis.tools.data_contracts.tool import DataContractTool
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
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
            "    return user == key\n"
            "\n"
            "def notify(account):\n"
            '    requests.post("https://mail.example/send", json={"to": account})\n'
            "\n"
            '@app.post("/share")\n'
            "def share(user: int, key: int):\n"
            "    can_view(user, key)\n"
            '    conn = sqlite3.connect("shop.db")\n'
            "    account = load(conn, key)\n"
            "    notify(account)\n"
            "\n"
            "def fetch_one(conn):\n"
            "    return load(conn, 1)\n"
            "\n"
            "def relay(account):\n"
            "    notify(account)\n"
            "\n"
            "def digest():\n"
            '    conn = sqlite3.connect("shop.db")\n'
            "    account = fetch_one(conn)\n"
            "    relay(account)\n"
            "\n"
            '@app.post("/hook")\n'
            "def post_hook(user: int, key: int):\n"
            "    can_view(user, key)\n"
            '    conn = sqlite3.connect("shop.db")\n'
            "    account = load(conn, key)\n"
            '    requests.post("https://hooks.example/in", json={"to": account})\n'
            "\n"
            "def export():\n"
            '    conn = sqlite3.connect("shop.db")\n'
            "    account = load(conn, 1)\n"
            "    shop.push(account)\n",
            # A shared test helper outside the test files: only tests run it.
            "app/testkit.py": "from app.api import load\n"
            "import assertlib\n"
            "\n"
            "def check_sent(conn):\n"
            "    account = load(conn, 1)\n"
            "    assertlib.equal(account, 1)\n",
            "tests/test_api.py": "from app.testkit import check_sent\n"
            "\n"
            "def test_sent():\n"
            "    check_sent(None)\n",
            # A shared case nothing calls by name (a table of cases runs it),
            # handing the account to a library almost only tests use.
            "app/cases.py": "from app.api import load\n"
            "import mocklib\n"
            "\n"
            "def shared_case(conn):\n"
            "    account = load(conn, 1)\n"
            "    mocklib.check(account)\n",
            **{
                f"tests/test_m{i}.py": f"import mocklib\n\ndef test_m{i}():\n"
                "    mocklib.check(1)\n"
                for i in range(9)
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"python"})
            tables = await DataContractTool(Path(directory)).analyze(
                repo, languages=["python"]
            )
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
            components = await ComponentsTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        # The packages each place uses, as SCIP gives them.
        names = {
            n.properties.get("name"): n
            for n in trees.nodes
            if n.properties.get("file_path") in ("app/api.py", "app/testkit.py")
            or str(n.properties.get("file_path")).startswith(
                ("app/cases", "tests/test_m")
            )
            or n.properties.get("path") == "app/api.py"
        }
        packages = [
            NodeData(
                ["ExternalPackage"],
                {
                    "qualified_name": f"{repo}::pip-package::{name}::1",
                    "repo_url": repo,
                    "name": name,
                    "version": "1",
                    "ecosystem": "pip",
                },
            )
            # shop: the repository's own package (pyproject name).
            for name in ("requests", "fastapi", "shop", "assertlib", "mocklib")
        ]
        uses = [
            RelationshipData(
                "USES_PACKAGE",
                [names[source].labels[0]],
                {
                    "qualified_name": names[source].properties["qualified_name"],
                    "repo_url": repo,
                },
                ["ExternalPackage"],
                {
                    "qualified_name": f"{repo}::pip-package::{package}::1",
                    "repo_url": repo,
                },
                {**FIXTURE_EVIDENCE, "line": line, "lines": [line], "sites": 1},
            )
            for source, package, line in (
                ("notify", "requests", 14),
                ("post_hook", "requests", 39),
                ("app/api.py", "fastapi", 16),
                ("app/api.py", "fastapi", 34),
                ("export", "shop", 44),
                ("check_sent", "assertlib", 6),
                ("shared_case", "mocklib", 6),
                *((f"test_m{i}", "mocklib", 4) for i in range(9)),
            )
        ]
        used = StandardizedOutput(
            packages,
            uses,
            ToolExecutionMetadata(
                "fixture",
                "1",
                0,
                custom_metrics={
                    "snapshot_id": snapshot,
                    "analysis_status": "succeeded",
                },
            ),
        )
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs(
            [trees, tables, contracts, components, used], repo, snapshot_id=snapshot
        )
        self.assertTrue(written.success, written.errors)
        radius = await self.service.get_blast_radius(
            "accounts", repo, guard="can_view", snapshot_id=snapshot, exclude_tests=True
        )
        self.assertEqual(
            radius["goes_out"]["ways_out"],
            [
                "app/api.py:14 notify: passes it to requests (no check on the way)",
                "app/api.py:39 post_hook: passes it to requests (after can_view)",
            ],
        )

    async def test_a_handler_answers_with_what_it_returns_and_logs_are_ways_out(
        self,
    ):
        # share checks the account and posts it to a webhook but returns
        # something else: no reply with it, the post is listed. show returns
        # it: a counted reply. audit logs it through a logging library
        # without the check: listed as written to logging.
        from deepthought.analysis.tools.data_contracts.tool import DataContractTool
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            "pyproject.toml": '[project]\nname = "shop"\n',
            "db/schema.sql": "CREATE TABLE accounts (id int, email text);\n",
            "app/api.py": (
                "import sqlite3\n"
                "import requests\n"
                "import structlog\n"
                "from fastapi import FastAPI\n"
                "\n"
                "app = FastAPI()\n"
                "log = structlog.get_logger()\n"
                "\n"
                "def load(conn, key):\n"
                '    return conn.execute("SELECT email FROM accounts WHERE id = ?", (key,))\n'
                "\n"
                "def can_view(user, key):\n"
                "    return user == key\n"
                "\n"
                '@app.post("/share")\n'
                "def share(user: int, key: int):\n"
                "    can_view(user, key)\n"
                '    conn = sqlite3.connect("shop.db")\n'
                "    account = load(conn, key)\n"
                '    requests.post("https://hooks.example.com/notify", json={"to": account})\n'
                '    return {"ok": True}\n'
                "\n"
                '@app.get("/show")\n'
                "def show(user: int, key: int):\n"
                "    can_view(user, key)\n"
                '    conn = sqlite3.connect("shop.db")\n'
                "    return load(conn, key)\n"
                "\n"
                "def audit(key):\n"
                '    conn = sqlite3.connect("shop.db")\n'
                "    account = load(conn, key)\n"
                '    structlog.get_logger().info("account", email=account)\n'
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"python"})
            tables = await DataContractTool(Path(directory)).analyze(
                repo, languages=["python"]
            )
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        names = {
            n.properties.get("name"): n
            for n in trees.nodes
            if n.properties.get("file_path") == "app/api.py"
            or n.properties.get("path") == "app/api.py"
        }

        def package(name):
            return f"{repo}::python-package::{name}::1"

        used = StandardizedOutput(
            [
                NodeData(
                    ["ExternalPackage"],
                    {
                        "qualified_name": package(name),
                        "repo_url": repo,
                        "name": name,
                        "version": "1",
                        "ecosystem": "python",
                    },
                )
                for name in ("requests", "fastapi", "structlog")
            ],
            [
                RelationshipData(
                    "USES_PACKAGE",
                    [names[source].labels[0]],
                    {
                        "qualified_name": names[source].properties["qualified_name"],
                        "repo_url": repo,
                    },
                    ["ExternalPackage"],
                    {"qualified_name": package(name), "repo_url": repo},
                    {**FIXTURE_EVIDENCE, "line": line, "lines": [line], "sites": 1},
                )
                for source, name, line in (
                    ("share", "requests", 20),
                    ("audit", "structlog", 32),
                    ("app/api.py", "fastapi", 15),
                    ("app/api.py", "fastapi", 23),
                )
            ],
            ToolExecutionMetadata(
                "fixture",
                "1",
                0,
                custom_metrics={
                    "snapshot_id": snapshot,
                    "analysis_status": "succeeded",
                },
            ),
        )
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, tables, contracts, used], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        out = (
            await self.service.get_blast_radius(
                "accounts",
                repo,
                guard="can_view",
                snapshot_id=snapshot,
                exclude_tests=True,
            )
        )["goes_out"]
        self.assertEqual(
            out["ways_out"],
            [
                "app/api.py:32 audit: writes it to logging through structlog "
                "(no check on the way)",
                "app/api.py:20 share: passes it to requests (after can_view)",
            ],
        )
        self.assertIn("1 replies after the check", out["says"])

    async def test_blast_radius_follows_a_changed_value_downstream(self):
        from deepthought.analysis.tools.data_contracts.tool import DataContractTool
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            "pyproject.toml": '[project]\nname = "fleet"\n',
            "db/schema.sql": "CREATE TABLE instances (id int, status text);\n",
            "agent/report.py": "import os\n"
            "import requests\n"
            "\n"
            "def publish(status):\n"
            '    body = {"status": status}\n'
            '    requests.post("http://api/status", json=body)\n'
            "\n"
            "def log_start(name):\n"
            "    print(name)\n"
            "\n"
            "def report():\n"
            '    phase = os.environ.get("WORKSPACE_PHASE")\n'
            '    status = "ready" if phase == "running" else "down"\n'
            '    log_start("agent")\n'
            "    publish(status)\n"
            "\n"
            "def main():\n"
            "    report()\n",
            "api/app.py": "import sqlite3\n"
            "from fastapi import FastAPI\n"
            "\n"
            "app = FastAPI()\n"
            "\n"
            "def save(conn, status):\n"
            '    conn.execute("UPDATE instances SET status = ?", (status,))\n'
            "\n"
            '@app.post("/status")\n'
            "def store(payload: dict):\n"
            '    conn = sqlite3.connect("fleet.db")\n'
            '    save(conn, payload["status"])\n'
            "\n"
            "def repair(conn):\n"
            '    save(conn, "down")\n',
            "jobs/sweep.py": "import sqlite3\n"
            "\n"
            "def sweep(conn):\n"
            "    return conn.execute(\"SELECT id FROM instances WHERE status = 'down'\")\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"python"})
            tables = await DataContractTool(Path(directory)).analyze(
                repo, languages=["python"]
            )
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, tables, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        radius = await self.service.get_blast_radius(
            "WORKSPACE_PHASE",
            repo,
            snapshot_id=snapshot,
            view="entry_points",
            failure=False,
        )
        chains = sorted(
            e["chain"] for g in radius["groups"] for e in g["examples"] if "chain" in e
        )
        # report reads the variable and passes the status it derives to
        # publish, which sends it to the route; the route's handler stores it
        # through save, and the sweep job reads what save writes. log_start
        # gets none of it, and save's other caller does not change.
        self.assertEqual(
            chains,
            [
                "main > report ...",
                "save (receives value from) store (receives value from) "
                "[HttpRoute POST /status] (receives value from) publish "
                "(receives value from) report > "
                "[EnvironmentVariable WORKSPACE_PHASE]",
                "sweep > [DbTable instances] > save (receives value from) store ...",
            ],
        )
        self.assertEqual(radius["entry_points"].get("receives_value"), 1)
        self.assertFalse(
            any(w in c for c in chains for w in ("log_start", "repair")), chains
        )

    @needs_go
    async def test_blast_radius_crosses_kubernetes_annotations(self):
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            **go_stub_files(),
            "ws/go.mod": go_mod("example.test/ws", "k8s.io/api", "k8s.io/apimachinery"),
            "ws/keys/keys.go": (
                'package keys\n\nconst LimitAnnotation = "example.io/limit"\n'
            ),
            "ws/manager/manager.go": (
                "package manager\n\n"
                "import (\n"
                '\t"example.test/ws/keys"\n'
                '\tcorev1 "k8s.io/api/core/v1"\n'
                ")\n\n"
                "func Annotate(pod *corev1.Pod, limit bool) {\n"
                "\tif limit {\n"
                '\t\tpod.Annotations[keys.LimitAnnotation] = "true"\n'
                "\t}\n"
                "}\n"
            ),
            "ws/daemon/daemon.go": (
                "package daemon\n\n"
                "import (\n"
                '\t"example.test/ws/keys"\n'
                '\tcorev1 "k8s.io/api/core/v1"\n'
                ")\n\n"
                "func limited(pod corev1.Pod) bool {\n"
                "\t_, ok := pod.Annotations[keys.LimitAnnotation]\n"
                "\treturn ok\n"
                "}\n\n"
                "func Apply(pod corev1.Pod) bool { return limited(pod) }\n"
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"go"})
            contracts = await ServiceContractTool(Path(directory)).analyze(
                repo, languages=["go"]
            )
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        (annotate,) = [
            n.properties["qualified_name"]
            for n in trees.nodes
            if n.properties.get("name") == "Annotate"
        ]
        radius = await self.service.get_blast_radius(
            annotate, repo, snapshot_id=snapshot, view="entry_points", failure=False
        )
        self.assertEqual(
            [
                e["chain"]
                for g in radius["groups"]
                for e in g["examples"]
                if "chain" in e
            ],
            ["Apply > limited > [MetadataKey example.io/limit] > Annotate"],
        )

    @needs_go
    async def test_blast_radius_crosses_status_conditions(self):
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        # A controller sets a condition through a constructor in the API
        # package; the status extraction reads it by its type.
        files = {
            **go_stub_files(),
            "ws/go.mod": go_mod("example.test/ws", "k8s.io/apimachinery"),
            "ws/api/types.go": (
                "package api\n\n"
                'import metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"\n\n'
                "type WorkspaceCondition string\n\n"
                "type Condition struct {\n"
                "\tType    string\n\tStatus  string\n\tMessage string\n}\n\n"
                "type Workspace struct {\n"
                "\tmetav1.TypeMeta\n\tmetav1.ObjectMeta\n}\n\n"
                "const (\n"
                '\tWorkspaceConditionTimeout WorkspaceCondition = "Timeout"\n'
                '\tWorkspaceConditionFailed  WorkspaceCondition = "Failed"\n'
                ")\n\n"
                "func NewTimeout(m string) Condition {\n"
                "\treturn Condition{Type: string(WorkspaceConditionTimeout), "
                "Message: m}\n}\n"
            ),
            "ws/controller/timeout.go": (
                "package controller\n\n"
                'import "example.test/ws/api"\n\n'
                "type Status struct{ Conditions []api.Condition }\n\n"
                "func Expire(s *Status) {\n"
                '\ts.Conditions = append(s.Conditions, api.NewTimeout("idle"))\n'
                "}\n"
            ),
            "ws/service/status.go": (
                "package service\n\n"
                'import "example.test/ws/api"\n\n'
                "func message(conditions []api.Condition, kind string) string {\n"
                "\tfor _, c := range conditions {\n"
                "\t\tif c.Type == kind {\n\t\t\treturn c.Message\n\t\t}\n"
                '\t}\n\treturn ""\n}\n\n'
                "type Status struct{ Conditions []api.Condition }\n\n"
                "func Extract(s Status) string {\n"
                "\treturn message(s.Conditions, "
                "string(api.WorkspaceConditionTimeout))\n}\n\n"
                "func Failed(s Status) string {\n"
                "\treturn message(s.Conditions, "
                "string(api.WorkspaceConditionFailed))\n}\n"
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"go"})
            contracts = await ServiceContractTool(Path(directory)).analyze(
                repo, languages=["go"]
            )
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        (setter,) = [
            n.properties["qualified_name"]
            for n in trees.nodes
            if n.properties.get("name") == "NewTimeout"
        ]
        radius = await self.service.get_blast_radius(
            setter, repo, snapshot_id=snapshot, view="entry_points", failure=False
        )
        chains = [
            e["chain"] for g in radius["groups"] for e in g["examples"] if "chain" in e
        ]
        self.assertIn("Extract > [MetadataKey Timeout] > NewTimeout", chains)
        # Failed is never set: no condition, and no reader of it.
        self.assertFalse(any("Failed" in c for c in chains), chains)
        # The condition type resolves by its constant.
        by_constant = await self.service.get_blast_radius(
            "api.WorkspaceConditionTimeout",
            repo,
            snapshot_id=snapshot,
            view="entry_points",
            failure=False,
        )
        self.assertIn("Timeout", by_constant["subject"])

    async def test_a_field_written_into_a_stored_record_reaches_its_readers(self):
        from deepthought.analysis.tools.data_contracts.tool import DataContractTool

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        # bridge writes a field inside the JSON value of a mapped column;
        # dashboard, another program, reads the field back from the table.
        files = {
            "store/pyproject.toml": '[project]\nname = "store"\n',
            "store/__init__.py": "",
            "store/models.py": "from dataclasses import dataclass\n"
            "from sqlalchemy import JSON\n"
            "from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column\n\n"
            "class Base(DeclarativeBase):\n    pass\n\n"
            "@dataclass\nclass Status:\n    ports: list\n    phase: str\n\n"
            "class Pool:\n    conn = None\n    KEY = 'int'\n\n"
            "def column(kind):\n    return mapped_column(primary_key=True)\n\n"
            "def table(kind):\n    return lambda cls: cls\n\n"
            "@table(Pool.KEY)\n"
            "class Instance(Base):\n"
            '    __tablename__ = "instances"\n'
            "    id: Mapped[int] = column(\n        Pool.KEY\n    )\n"
            "    status: Status = mapped_column(JSON)\n",
            "bridge/pyproject.toml": '[project]\nname = "bridge"\n',
            "bridge/sync.py": "import os\n"
            "from store.models import Instance, Pool, Status\n\n"
            "def connect(instance: Instance):\n"
            "    Pool.conn = object()\n\n"
            "def update(instance: Instance, ports):\n"
            "    status: Status = instance.status\n"
            "    status.ports = ports\n\n"
            "def configure(instance: Instance):\n"
            "    status: Status = instance.status\n"
            '    status.phase = os.environ.get("PHASE")\n',
            "bridge/main.py": "from bridge.sync import configure\n\n"
            "def main(instance):\n"
            "    configure(instance)\n",
            "dashboard/pyproject.toml": '[project]\nname = "dashboard"\n',
            "dashboard/pool.py": "from store.models import Pool\n\n"
            "def pooled():\n"
            "    return Pool.conn\n",
            "dashboard/show.py": "from store.models import Status\n\n"
            "def ports(status: Status):\n"
            "    return status.ports\n\n"
            "def phase(status: Status):\n"
            "    return status.phase\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"python"})
            tables = await DataContractTool(Path(directory)).analyze(
                repo, languages=["python"]
            )
            from deepthought.analysis.tools.service_contracts.tool import (
                ServiceContractTool,
            )

            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
            from deepthought.analysis.tools.components.tool import ComponentsTool

            components = await ComponentsTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs(
            [trees, tables, contracts, components], repo, snapshot_id=snapshot
        )
        self.assertTrue(written.success, written.errors)
        radius = await self.service.get_blast_radius(
            "update", repo, snapshot_id=snapshot, view="entry_points", failure=False
        )
        chains = [
            e["chain"] for g in radius["groups"] for e in g["examples"] if "chain" in e
        ]
        self.assertTrue(any(c.startswith("ports > ") for c in chains), chains)
        # A type the record class only names in a decorator or a column's
        # options (a connection holder) holds none of its data.
        radius = await self.service.get_blast_radius(
            "bridge", repo, snapshot_id=snapshot, view="entry_points"
        )
        self.assertNotIn("pooled", str(radius["groups"]))
        # A field it does not write is not reached.
        self.assertFalse(any(c.startswith("phase") for c in chains), chains)
        # A changed value stored in such a field reaches its readers in
        # other programs too.
        radius = await self.service.get_blast_radius(
            "PHASE", repo, snapshot_id=snapshot, view="entry_points", failure=False
        )
        chains = [
            e["chain"] for g in radius["groups"] for e in g["examples"] if "chain" in e
        ]
        self.assertTrue(any(c.startswith("phase ") for c in chains), chains)

    async def test_a_field_copied_into_another_holds_one_datum(self):
        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        # to_view copies a record's title into a view's; from_draft copies
        # another source's title into it too.
        files = {
            "pyproject.toml": '[project]\nname = "shop"\n',
            "shop/__init__.py": "",
            "shop/models.py": "class Row:\n"
            "    def __init__(self):\n"
            "        self.title = ''\n\n\n"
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
            "shop/show.py": "from shop.models import Draft, Row, View\n\n\n"
            "def row_title(row: Row):\n"
            "    return row.title\n\n\n"
            "def draft_title(draft: Draft):\n"
            "    return draft.title\n\n\n"
            "def view_title(view: View):\n"
            "    return view.title\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"python"})
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)

        async def reached(subject):
            radius = await self.service.get_blast_radius(
                subject, repo, snapshot_id=snapshot, failure=False
            )
            return str(radius)

        # Changing the view's title reaches where its value comes from, and
        # their readers.
        found = await reached("View.title")
        self.assertIn("row_title", found)
        self.assertIn("draft_title", found)
        # Changing the record's title reaches the copy's readers, not the
        # copy's other source.
        found = await reached("Row.title")
        self.assertIn("view_title", found)
        self.assertNotIn("draft_title", found)

    async def test_a_stopped_deployment_reaches_what_its_code_writes_through_helpers(
        self,
    ):
        from deepthought.analysis.tools.components.tool import ComponentsTool
        from deepthought.analysis.tools.data_contracts.tool import DataContractTool

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            "db/schema.sql": "CREATE TABLE instances (id int, phase text);\n",
            "skaffold.yaml": "apiVersion: skaffold/v4beta6\nkind: Config\n"
            "build:\n  artifacts:\n  - image: registry.example/bridge\n"
            "    context: bridge\n",
            "deploy/bridge.yaml": (
                "apiVersion: apps/v1\n"
                "kind: Deployment\n"
                "metadata:\n"
                "  name: bridge\n"
                "spec:\n"
                "  template:\n"
                "    spec:\n"
                "      containers:\n"
                "        - name: bridge\n"
                "          image: registry.example/bridge:1.0\n"
                "        - name: proxy\n"
                "          image: registry.example/rbac-proxy:2.0\n"
            ),
            "store/pyproject.toml": '[project]\nname = "store"\n',
            "store/__init__.py": "",
            "store/rows.py": "import sqlite3\n\n"
            "def save_phase(conn):\n"
            '    conn.execute("UPDATE instances SET phase = 1")\n',
            "bridge/pyproject.toml": '[project]\nname = "bridge"\n',
            "bridge/sync.py": "import sqlite3\n"
            "from store.rows import save_phase\n"
            "\n"
            "def sync(conn):\n"
            "    save_phase(conn)\n"
            "\n"
            "def main():\n"
            '    sync(sqlite3.connect("x"))\n',
            "dashboard/pyproject.toml": '[project]\nname = "dashboard"\n',
            "dashboard/list.py": "import sqlite3\n"
            "\n"
            "def running(conn):\n"
            '    return conn.execute("SELECT id FROM instances WHERE phase = 1")\n'
            "\n"
            "def page(conn):\n"
            "    return running(conn)\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"python"})
            tables = await DataContractTool(Path(directory)).analyze(
                repo, languages=["python"]
            )
            components = await ComponentsTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, tables, components], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        (deployment,) = [
            n.properties["qualified_name"]
            for n in components.nodes
            if "Component" in n.labels
            and n.properties.get("name") == "Deployment/bridge"
        ]
        radius = await self.service.get_blast_radius(
            deployment, repo, snapshot_id=snapshot, view="entry_points"
        )
        # The deployment runs the bridge package Skaffold builds its image
        # from, whose sync writes the table through the store package.
        chains = sorted(
            e["chain"] for g in radius["groups"] for e in g["examples"] if "chain" in e
        )
        self.assertIn("page > running > [DbTable instances]", chains)
        # The entry points come with the block of every place.
        self.assertIn("dashboard/list.py: running (4), page (7)", radius["paste"])
        # The name the startup map shows resolves, and so does the bare
        # service name, which takes the deployment and its package together.
        for name in ("Deployment/bridge", "bridge"):
            by_name = await self.service.get_blast_radius(
                name, repo, snapshot_id=snapshot, view="entry_points"
            )
            self.assertIn(
                "page > running > [DbTable instances]",
                [
                    e["chain"]
                    for g in by_name["groups"]
                    for e in g["examples"]
                    if "chain" in e
                ],
            )
        # A declaration's short name resolves when it is the only one.
        await self.service.get_blast_radius(
            "save_phase", repo, snapshot_id=snapshot, view="entry_points"
        )
        # A function changes what the code it calls writes, two calls down:
        # the table's readers depend on it though they never call it.
        by_function = await self.service.get_blast_radius(
            "main", repo, snapshot_id=snapshot, view="entry_points"
        )
        self.assertIn(
            "page > running > [DbTable instances] > main",
            [
                e["chain"]
                for g in by_function["groups"]
                for e in g["examples"]
                if "chain" in e
            ],
        )
        # A miss names the subjects to pass instead.
        with self.assertRaisesRegex(
            ValueError, r"nothing named @acme/bridge.*" + re.escape(deployment)
        ):
            await self.service.get_blast_radius(
                "@acme/bridge", repo, snapshot_id=snapshot, view="entry_points"
            )

    async def test_a_stopped_service_reaches_the_readers_of_what_it_writes(self):
        from deepthought.analysis.tools.components.tool import ComponentsTool
        from deepthought.analysis.tools.data_contracts.tool import DataContractTool

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            "db/schema.sql": "CREATE TABLE instances (id int, phase text);\n",
            "bridge/pyproject.toml": '[project]\nname = "bridge"\n',
            "bridge/sync.py": "import sqlite3\n"
            "\n"
            "def sync(conn):\n"
            '    conn.execute("UPDATE instances SET phase = 1")\n'
            "\n"
            "def main():\n"
            '    sync(sqlite3.connect("x"))\n',
            "dashboard/pyproject.toml": '[project]\nname = "dashboard"\n',
            "dashboard/list.py": "import sqlite3\n"
            "\n"
            "def running(conn):\n"
            '    return conn.execute("SELECT id FROM instances WHERE phase = 1")\n'
            "\n"
            "def page(conn):\n"
            "    return running(conn)\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"python"})
            tables = await DataContractTool(Path(directory)).analyze(
                repo, languages=["python"]
            )
            components = await ComponentsTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, tables, components], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        (bridge,) = [
            n.properties["qualified_name"]
            for n in components.nodes
            if "Component" in n.labels and n.properties.get("name") == "bridge"
        ]
        radius = await self.service.get_blast_radius(
            bridge, repo, snapshot_id=snapshot, view="entry_points"
        )
        # Nothing calls the bridge, but the dashboard reads what it writes.
        chains = sorted(
            e["chain"] for g in radius["groups"] for e in g["examples"] if "chain" in e
        )
        self.assertIn("page > running > [DbTable instances]", chains)

    async def test_a_table_no_package_creates_reaches_a_siblings_readers_as_possible(
        self,
    ):
        from deepthought.analysis.tools.components.tool import ComponentsTool
        from deepthought.analysis.tools.data_contracts.tool import DataContractTool

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            "bridge/pyproject.toml": '[project]\nname = "bridge"\n',
            "bridge/sync.py": "import sqlite3\n"
            "\n"
            "def sync(conn):\n"
            '    conn.execute("UPDATE instances SET phase = 1")\n'
            "\n"
            "def main():\n"
            '    sync(sqlite3.connect("x"))\n',
            "dashboard/pyproject.toml": '[project]\nname = "dashboard"\n',
            "dashboard/list.py": "import sqlite3\n"
            "\n"
            "def running(conn):\n"
            '    return conn.execute("SELECT id FROM instances WHERE phase = 1")\n'
            "\n"
            "def page(conn):\n"
            "    return running(conn)\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"python"})
            tables = await DataContractTool(Path(directory)).analyze(
                repo, languages=["python"]
            )
            components = await ComponentsTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, tables, components], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        (bridge,) = [
            n.properties["qualified_name"]
            for n in components.nodes
            if "Component" in n.labels and n.properties.get("name") == "bridge"
        ]
        radius = await self.service.get_blast_radius(
            bridge, repo, snapshot_id=snapshot, view="entry_points"
        )
        # No package creates the table and nothing tells the databases
        # apart: the dashboard's readers are reached through the possibly
        # shared table, on name_matched evidence.
        chains = sorted(
            e["chain"] for g in radius["groups"] for e in g["examples"] if "chain" in e
        )
        self.assertIn(
            "page > running > [DbTable instances] (possibly the same table as) "
            "[DbTable instances] (possibly the same table as) [DbTable instances]",
            chains,
        )

    @needs_typescript
    async def test_receivers_that_only_log_a_value_or_are_mocks_are_counted(self):
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            "package.json": (
                '{"name": "agent", "dependencies": {"winston": "3.0.0"}}\n'
            ),
            "tsconfig.json": '{"compilerOptions": {"strict": true}}\n',
            "node_modules/winston/package.json": (
                '{"name": "winston", "version": "3.0.0", "types": "index.d.ts"}\n'
            ),
            "node_modules/winston/index.d.ts": (
                "export declare function info(message: string, meta?: unknown): void;\n"
            ),
            "src/fake.ts": (
                "export function record(where: string): number {\n"
                "  return where.length;\n"
                "}\n"
            ),
            "src/app.ts": (
                'import { info } from "winston";\n'
                'import { record } from "./fake";\n'
                "export function note(where: string): void {\n"
                '  info("root", where);\n'
                "}\n"
                "export function trace(where: string): void {\n"
                "  note(where);\n"
                "}\n"
                "export function apply(where: string): void {\n"
                "  process.chdir(where);\n"
                "}\n"
                "export function run(): void {\n"
                '  const where = process.env.REPO_ROOT ?? "";\n'
                "  trace(where);\n"
                "  apply(where);\n"
                "  record(where);\n"
                "}\n"
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(
                repo, languages={"typescript"}
            )
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        radius = await self.service.get_blast_radius(
            "REPO_ROOT", repo, snapshot_id=snapshot, view="entry_points"
        )
        chains = sorted(
            e["chain"] for g in radius["groups"] for e in g["examples"] if "chain" in e
        )
        # apply changes the directory; note only logs the value, and trace
        # only passes it to note; record is a fake.
        self.assertTrue(
            any(c.startswith("apply (receives value from) run") for c in chains), chains
        )
        self.assertFalse(
            any(c.startswith(("note", "trace", "record")) for c in chains), chains
        )
        self.assertEqual(
            radius["left_out"],
            "Also reached, left out of the places above: 2 declarations that "
            "only log, count or trace the changed value (note, trace) and 1 test "
            "double (mocks and fakes) that receive it (record).",
        )

    async def test_a_changed_value_flows_through_returns_and_fields(self):
        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            "pyproject.toml": '[project]\nname = "agent"\n',
            "agent/status.py": "import os\n"
            "\n"
            "class Client:\n"
            "    def __init__(self):\n"
            '        self.location = ""\n'
            "\n"
            "    def describe(self):\n"
            "        return self.location\n"
            "\n"
            "def root():\n"
            '    return os.environ.get("REPO_ROOT")\n'
            "\n"
            "def publish(status):\n"
            "    print(status)\n"
            "\n"
            "def report():\n"
            "    where = root()\n"
            "    publish(where)\n"
            "\n"
            "def configure(client: Client):\n"
            '    client.location = os.environ.get("REPO_ROOT")\n'
            "\n"
            "def show(text):\n"
            "    print(text)\n"
            "\n"
            "def tick(client: Client):\n"
            "    text = client.describe()\n"
            "    show(text)\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"python"})
            from deepthought.analysis.tools.service_contracts.tool import (
                ServiceContractTool,
            )

            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        radius = await self.service.get_blast_radius(
            "REPO_ROOT", repo, snapshot_id=snapshot, view="entry_points"
        )
        chains = sorted(
            e["chain"] for g in radius["groups"] for e in g["examples"] if "chain" in e
        )
        # report takes what root returns and passes it on; configure stores
        # it in a field, which describe reads and tick passes on.
        self.assertTrue(
            any(c.startswith("publish (receives value from) report") for c in chains),
            chains,
        )
        self.assertTrue(
            any(c.startswith("show (receives value from) tick") for c in chains), chains
        )

    async def test_a_parameter_stored_in_a_field_carries_the_value(self):
        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            "pyproject.toml": '[project]\nname = "agent"\n',
            "agent/holder.py": "import os\n"
            "\n"
            "class Holder:\n"
            "    def __init__(self):\n"
            '        self.root = ""\n'
            '        self.name = ""\n'
            "\n"
            "    def describe(self):\n"
            "        return self.root\n"
            "\n"
            "    def label(self):\n"
            "        return self.name\n"
            "\n"
            "def fill(holder: Holder, root, name):\n"
            "    kept = root\n"
            "    holder.root = kept\n"
            "    holder.name = name\n"
            "\n"
            "def start():\n"
            "    holder = Holder()\n"
            "    fill(\n"
            "        holder,\n"
            '        os.environ.get("REPO_ROOT"),\n'
            '        "agent",\n'
            "    )\n"
            "    tick(holder)\n"
            "\n"
            "def show(text):\n"
            "    print(text)\n"
            "\n"
            "def tick(holder: Holder):\n"
            "    show(holder.describe())\n"
            "\n"
            "def tag(holder: Holder):\n"
            "    show(holder.label())\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"python"})
            from deepthought.analysis.tools.service_contracts.tool import (
                ServiceContractTool,
            )

            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        radius = await self.service.get_blast_radius(
            "REPO_ROOT", repo, snapshot_id=snapshot, view="entry_points"
        )
        chains = sorted(
            e["chain"] for g in radius["groups"] for e in g["examples"] if "chain" in e
        )
        # fill receives the value in root and stores it (through kept) in
        # the root of the holder start hands it, which start then hands to
        # tick, whose describe reads it; Holder.name holds the other
        # argument, so label and tag are not reached.
        self.assertTrue(
            any(c.startswith("show (receives value from) tick") for c in chains),
            chains,
        )
        self.assertFalse(any("tag" in c or "label" in c for c in chains), chains)

    async def test_a_value_in_memory_stays_in_its_process(self):
        from deepthought.analysis.tools.components.tool import ComponentsTool
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)

        def module(name):
            return (
                f"module example.com/{name}\n\ngo 1.22\n\n"
                "require example.com/lib v0.0.0\n\n"
                "replace example.com/lib => ../lib\n"
            )

        # app keeps the variable in a lib Client; other builds its own
        # Client, so what other does with one is not app's value.
        files = {
            "lib/go.mod": "module example.com/lib\n\ngo 1.22\n",
            "lib/lib.go": "package lib\n\n"
            "type Client struct{ Location string }\n\n"
            "func (c *Client) Path() string { return c.Location }\n",
            "app/go.mod": module("app"),
            "app/main.go": "package main\n\n"
            'import (\n\t"fmt"\n\t"os"\n\n\t"example.com/lib"\n)\n\n'
            "func main() {\n"
            '\tc := &lib.Client{Location: os.Getenv("REPO_ROOT")}\n'
            "\tshow(c)\n}\n\n"
            "func show(c *lib.Client) { fmt.Println(c.Path()) }\n",
            "other/go.mod": module("other"),
            "other/main.go": "package main\n\n"
            'import (\n\t"fmt"\n\n\t"example.com/lib"\n)\n\n'
            "func main() {\n"
            '\treport(&lib.Client{Location: "/tmp"})\n}\n\n'
            "func report(c *lib.Client) { fmt.Println(c.Path()) }\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"go"})
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
            components = await ComponentsTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts, components], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        radius = await self.service.get_blast_radius(
            "REPO_ROOT", repo, snapshot_id=snapshot, view="entry_points"
        )
        chains = sorted(
            e["chain"] for g in radius["groups"] for e in g["examples"] if "chain" in e
        )
        # Without the bound, other's main reached app's value through
        # report > Client.Path > Client.Location.
        self.assertIn(
            "show (receives value from) main > [EnvironmentVariable REPO_ROOT]", chains
        )
        self.assertFalse(any("report" in c for c in chains), chains)

    async def test_a_value_set_on_a_request_message_reaches_its_go_readers(self):
        from deepthought.analysis.tools.components.tool import ComponentsTool
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )
        from go_stubs import go_mod, go_stub_files
        from analysis.tools.service_contracts.rpc.test_proto_generated import (
            _descriptor,
            _generated,
        )

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        fixtures = Path(__file__).parent / "fixtures" / "proto_generated"
        # A TypeScript client sets a message field through protoc-gen-js's
        # setter; the Go service reads the field protoc-gen-go generates.
        files = {
            **go_stub_files(),
            "proto/order.proto": (fixtures / "order.proto").read_text(),
            "web/order_pb.js": (fixtures / "order_pb.js").read_text(),
            "web/order_pb.d.ts": (fixtures / "order_pb.d.ts").read_text(),
            "web/send.ts": 'import { Order } from "./order_pb";\n'
            "\n"
            "export function line(): Order.Line {\n"
            "  const line = new Order.Line();\n"
            '  line.setSku(process.env.SKU_CODE || "");\n'
            "  return line;\n"
            "}\n",
            "svc/go.mod": go_mod("example.com/shop", "google.golang.org/protobuf"),
            "svc/pb/order.pb.go": _generated(_descriptor(), "string"),
            "svc/main.go": "package main\n\n"
            'import (\n\t"fmt"\n\n\t"example.com/shop/pb"\n)\n\n'
            "func label(l *pb.Order_Line) string {\n\treturn l.Sku\n}\n\n"
            "func main() {\n\tfmt.Println(label(&pb.Order_Line{}))\n}\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(
                repo, languages={"go", "typescript", "javascript"}
            )
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
            components = await ComponentsTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts, components], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        radius = await self.service.get_blast_radius(
            "SKU_CODE", repo, snapshot_id=snapshot, view="entry_points"
        )
        chains = sorted(
            e["chain"] for g in radius["groups"] for e in g["examples"] if "chain" in e
        )
        self.assertTrue(any("label" in c for c in chains), chains)

    async def test_a_value_a_go_service_stores_in_a_message_reaches_ts_getters(self):
        from deepthought.analysis.tools.components.tool import ComponentsTool
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )
        from go_stubs import go_mod, go_stub_files
        from analysis.tools.service_contracts.rpc.test_proto_generated import (
            _descriptor,
            _generated,
        )

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        fixtures = Path(__file__).parent / "fixtures" / "proto_generated"
        # The Go service sets the field protoc-gen-go generates; a
        # TypeScript client reads it through protoc-gen-js's getter.
        files = {
            **go_stub_files(),
            "proto/order.proto": (fixtures / "order.proto").read_text(),
            "web/order_pb.js": (fixtures / "order_pb.js").read_text(),
            "web/order_pb.d.ts": (fixtures / "order_pb.d.ts").read_text(),
            "web/read.ts": 'import { Order } from "./order_pb";\n'
            "\n"
            "function render(text: string): string {\n"
            "  return text.toUpperCase();\n"
            "}\n"
            "\n"
            "export function show(line: Order.Line): string {\n"
            "  const sku = line.getSku();\n"
            "  return render(sku);\n"
            "}\n",
            "svc/go.mod": go_mod("example.com/shop", "google.golang.org/protobuf"),
            "svc/pb/order.pb.go": _generated(_descriptor(), "string"),
            "svc/main.go": "package main\n\n"
            'import (\n\t"fmt"\n\t"os"\n\n\t"example.com/shop/pb"\n)\n\n'
            "func fill(l *pb.Order_Line) {\n"
            '\tl.Sku = os.Getenv("SKU_CODE")\n}\n\n'
            "func main() {\n\tl := &pb.Order_Line{}\n\tfill(l)\n\tfmt.Println(l)\n}\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(
                repo, languages={"go", "typescript", "javascript"}
            )
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
            components = await ComponentsTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts, components], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        radius = await self.service.get_blast_radius(
            "SKU_CODE", repo, snapshot_id=snapshot, view="entry_points"
        )
        chains = sorted(
            e["chain"] for g in radius["groups"] for e in g["examples"] if "chain" in e
        )
        # show takes the value from the getter and passes it on.
        self.assertTrue(
            any(c.startswith("render (receives value from) show") for c in chains),
            chains,
        )

    async def test_a_caller_reached_first_still_takes_a_value_passed_to_it(self):
        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        # save calls get_port, so the walk reaches it as a caller first;
        # notify then passes it the value, which save hands to sink.
        files = {
            "app.py": "import os\n"
            "\n"
            "def get_port():\n"
            '    return os.environ.get("PORT")\n'
            "\n"
            "def sink(x):\n"
            "    print(x)\n"
            "\n"
            "def save(s):\n"
            "    get_port()\n"
            "    sink(s)\n"
            "\n"
            "def notify():\n"
            "    p = get_port()\n"
            "    save(p)\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"python"})
            from deepthought.analysis.tools.service_contracts.tool import (
                ServiceContractTool,
            )

            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        radius = await self.service.get_blast_radius(
            "PORT", repo, snapshot_id=snapshot, view="entry_points"
        )
        chains = sorted(
            e["chain"] for g in radius["groups"] for e in g["examples"] if "chain" in e
        )
        self.assertTrue(
            any(c.startswith("sink (receives value from) save") for c in chains),
            chains,
        )

    async def test_a_callback_passed_in_an_object_literal_receives_the_value(self):
        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        # subscribe calls the onUpdate its caller passes in an object.
        files = {
            "package.json": '{"name": "app", "version": "1.0.0"}\n',
            "tsconfig.json": '{"compilerOptions": {"strict": true}}\n',
            "lib.ts": "export function subscribe(callbacks: {\n"
            "  onUpdate: (s: string) => void;\n"
            "}): void {\n"
            '  const value = process.env.FEED_URL || "";\n'
            "  callbacks.onUpdate(value);\n"
            "}\n",
            "app.ts": 'import { subscribe } from "./lib";\n'
            "\n"
            "function sink(text: string): void {\n"
            "  console.log(text);\n"
            "}\n"
            "\n"
            "export function start(): void {\n"
            "  const onUpdate = (s: string) => {\n"
            "    sink(s);\n"
            "  };\n"
            "  subscribe({ onUpdate });\n"
            "}\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(
                repo, languages={"typescript"}
            )
            from deepthought.analysis.tools.service_contracts.tool import (
                ServiceContractTool,
            )

            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        radius = await self.service.get_blast_radius(
            "FEED_URL", repo, snapshot_id=snapshot, view="entry_points"
        )
        chains = sorted(
            e["chain"] for g in radius["groups"] for e in g["examples"] if "chain" in e
        )
        self.assertTrue(
            any(
                c.startswith("sink (receives value from) start.onUpdate")
                for c in chains
            ),
            chains,
        )

    async def test_a_message_received_whole_carries_the_value_in_its_fields(self):
        from deepthought.analysis.tools.components.tool import ComponentsTool
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )
        from go_stubs import go_mod, go_stub_files
        from analysis.tools.service_contracts.rpc.test_proto_generated import (
            _descriptor,
            _generated,
        )

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        fixtures = Path(__file__).parent / "fixtures" / "proto_generated"
        # The Go service puts the value in an order's lines; the TypeScript
        # client hands the lines on, and keep stores a field read of them.
        files = {
            **go_stub_files(),
            "proto/order.proto": (fixtures / "order.proto").read_text(),
            "web/order_pb.js": (fixtures / "order_pb.js").read_text(),
            "web/order_pb.d.ts": (fixtures / "order_pb.d.ts").read_text(),
            "web/read.ts": 'import { Order } from "./order_pb";\n'
            "\n"
            "export class Holder {\n"
            "  count = 0;\n"
            "}\n"
            "\n"
            "function keep(lines: Order.Line[], holder: Holder): void {\n"
            "  holder.count = lines.length;\n"
            "}\n"
            "\n"
            "export function show(order: Order, holder: Holder): void {\n"
            "  const lines = order.getLinesList();\n"
            "  keep(lines, holder);\n"
            "}\n"
            "\n"
            "export function count(holder: Holder): number {\n"
            "  return holder.count;\n"
            "}\n",
            "svc/go.mod": go_mod("example.com/shop", "google.golang.org/protobuf"),
            "svc/pb/order.pb.go": _generated(_descriptor(), "string"),
            "svc/main.go": "package main\n\n"
            'import (\n\t"fmt"\n\t"os"\n\n\t"example.com/shop/pb"\n)\n\n'
            "func fill(o *pb.Order) {\n"
            '\to.Lines = []*pb.Order_Line{{Sku: os.Getenv("SKU_CODE")}}\n}\n\n'
            "func main() {\n\to := &pb.Order{}\n\tfill(o)\n\tfmt.Println(o)\n}\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(
                repo, languages={"go", "typescript", "javascript"}
            )
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
            components = await ComponentsTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts, components], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        radius = await self.service.get_blast_radius(
            "SKU_CODE", repo, snapshot_id=snapshot, view="entry_points"
        )
        chains = sorted(
            e["chain"] for g in radius["groups"] for e in g["examples"] if "chain" in e
        )
        self.assertTrue(any(c.startswith("count ") for c in chains), chains)

    async def test_a_config_key_resolves_as_a_config_file_writes_it(self):
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            "svc/go.mod": "module example.com/svc\n\ngo 1.22\n",
            "svc/main.go": "package main\n\n"
            'import (\n\t"encoding/json"\n\t"fmt"\n\t"os"\n)\n\n'
            "type Timeouts struct {\n"
            '\tRegularWorkspace string `json:"regularWorkspace"`\n'
            '\tHeadless         string `json:"headless"`\n}\n\n'
            "type Config struct {\n"
            '\tTimeouts Timeouts `json:"timeouts"`\n}\n\n'
            "func timeout(c *Config) string {\n"
            "\treturn c.Timeouts.RegularWorkspace\n}\n\n"
            "func load(path string) *Config {\n"
            "\tdata, _ := os.ReadFile(path)\n"
            "\tvar c Config\n"
            "\t_ = json.Unmarshal(data, &c)\n"
            "\treturn &c\n}\n\n"
            "func main() {\n"
            '\tfmt.Println(timeout(load("c.json")), os.Getenv("HOME"))\n}\n',
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"go"})
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        # The key's path, any case, and its last key as a file writes it.
        for name in (
            "timeouts.regularworkspace",
            "timeouts.regularWorkspace",
            "regularWorkspace",
        ):
            radius = await self.service.get_blast_radius(
                name, repo, snapshot_id=snapshot, view="entry_points"
            )
            self.assertIn("timeouts.regularworkspace", radius["subject"], name)
        with self.assertRaisesRegex(ValueError, "nothing named"):
            await self.service.get_blast_radius(
                "readOnly", repo, snapshot_id=snapshot, view="entry_points"
            )

    async def test_datastores_at_different_addresses_are_told_apart(self):
        from deepthought.analysis.tools.components.tool import ComponentsTool
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )
        from go_stubs import go_mod, go_stub_files

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        # app talks to the shared cache; side to its own sidecar; lib is
        # handed a client of unknown address.
        side = REDIS_APP.replace("REDIS_ADDR", "SIDE_ADDR").replace(
            "Lookup", "SideLookup"
        )
        files = {
            **go_stub_files(),
            "app/go.mod": go_mod("app", "github.com/redis/go-redis/v9"),
            "app/main.go": REDIS_APP,
            "side/go.mod": go_mod("side", "github.com/redis/go-redis/v9"),
            "side/main.go": side,
            "lib/go.mod": go_mod("lib", "github.com/redis/go-redis/v9"),
            "lib/lib.go": (
                "package lib\n\n"
                'import (\n\t"context"\n\n\t"github.com/redis/go-redis/v9"\n)\n\n'
                "func Count(ctx context.Context, rdb *redis.Client) {\n"
                '\trdb.Get(ctx, "n")\n}\n'
            ),
            "compose.yaml": (
                "services:\n"
                "  app:\n"
                "    build: ./app\n"
                "    environment:\n"
                "      REDIS_ADDR: cache:6379\n"
                "  side:\n"
                "    build: ./side\n"
                "    environment:\n"
                "      SIDE_ADDR: localhost:6379\n"
                "  cache:\n"
                "    image: redis:7\n"
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"go"})
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
            components = await ComponentsTool(Path(directory)).analyze(repo)
        stores = sorted(
            n.properties["name"] for n in contracts.nodes if "Datastore" in n.labels
        )
        self.assertEqual(
            stores,
            ["redis", "redis (address unknown)", "redis REDIS_ADDR", "redis SIDE_ADDR"],
        )
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts, components], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        (cache,) = [
            n.properties["qualified_name"]
            for n in components.nodes
            if "Component" in n.labels and n.properties.get("name") == "cache"
        ]

        async def reached(subject):
            radius = await self.service.get_blast_radius(
                subject, repo, snapshot_id=snapshot, view="entry_points", failure=False
            )
            return sorted(
                e["chain"].split(" > ")[0]
                for g in radius["groups"]
                for e in g["examples"]
            )

        # The shared cache going down reaches its clients and the library
        # whose client may be one of them, not the sidecar's.
        self.assertEqual(await reached(cache), ["Count", "main"])
        # The store reaches every client.
        self.assertEqual(await reached("redis"), ["Count", "main", "main"])

    @unittest.skipUnless(TS_READY and SCIP_READY, "Provision typescript and protobuf")
    async def test_blast_radius_reaches_channels_on_a_datastore(self):
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )
        import test_redis_pubsub as pubsub

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        # The subscriber keeps listeners that a stream registers.
        files = {
            **pubsub.FILES,
            "server/src/subscriber.ts": pubsub.SUBSCRIBER.rstrip()[:-1]
            + "  listen(l: (m: string) => void) {\n    this.listeners.push(l);\n"
            "  }\n  private listeners: ((m: string) => void)[] = [];\n}\n",
            "server/src/stream.ts": (
                'import { Subscriber } from "./subscriber";\n'
                "export function stream(s: Subscriber) {\n"
                "  s.listen((m) => m);\n"
                "}\n"
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "ws"
            for path, content in files.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(content)
            indexes = [pubsub._index(root, directory)]
            trees = await TreeSitterTool(str(root)).analyze(
                repo, languages={"typescript"}
            )
            contracts = await ServiceContractTool(root).analyze(
                repo, scip_indexes=indexes
            )
        on = sorted(
            r.source_match["qualified_name"].rpartition("::")[2]
            for r in contracts.relationships
            if r.type == "ON_DATASTORE"
        )
        self.assertEqual(
            on,
            [
                "chan:*",
                "chan:headless",
                "chan:instance-updates",
                "chan:prebuild-updates",
                "chan:workspace",
            ],
        )
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        radius = await self.service.get_blast_radius(
            "redis", repo, snapshot_id=snapshot, view="entry_points", failure=False
        )
        chains = {e["chain"] for g in radius["groups"] for e in g["examples"]}
        # The stream registers with the subscriber, which receives from a
        # channel on the datastore.
        self.assertIn(
            "stream > Subscriber.listen > Subscriber.start > [Datastore redis]",
            chains,
        )
        self.assertIn(
            "MessageDestination redis chan:instance-updates",
            radius["crosses_contracts"],
        )
        # The wrapper the stream reaches the datastore through.
        self.assertEqual(
            radius["via"],
            [
                {
                    "at": "Subscriber.listen (server/src/subscriber.ts:16)",
                    "hop": 2,
                    "entry_points": 1,
                }
            ],
        )

    @unittest.skipUnless(TS_READY, "Provision the typescript grammar")
    async def test_blast_radius_says_where_a_failure_is_caught(self):
        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            "lib/cache.ts": (
                "export async function readCache(key: string) {\n  return key;\n}\n"
            ),
            "app/live.ts": (
                'import { readCache } from "../lib/cache";\n'
                "export async function liveView(key: string) {\n"
                "  try {\n"
                "    return await readCache(key);\n"
                "  } catch (e) {\n"
                "    return null;\n"
                "  }\n"
                "}\n"
                "export async function render(key: string) {\n"
                "  return liveView(key);\n"
                "}\n"
            ),
            "app/job.ts": (
                'import { readCache } from "../lib/cache";\n'
                "export async function runJob(key: string) {\n"
                "  return readCache(key);\n"
                "}\n"
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(
                repo, languages={"typescript"}
            )
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        radius = await self.service.get_blast_radius(
            "lib/cache.ts:1",
            repo,
            snapshot_id=snapshot,
            view="entry_points",
            failure=False,
        )
        examples = {
            e["chain"]: e.get("caught_at")
            for g in radius["groups"]
            for e in g["examples"]
        }
        self.assertEqual(
            examples,
            {
                "render > liveView > readCache": "liveView",
                "runJob > readCache": None,
            },
        )
        self.assertEqual(radius["failure"], {"caught_on_chain": 1, "propagates": 1})

    async def test_blast_radius_lists_places_and_stops_at_handled_failures(self):
        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            "lib/cache.ts": (
                "export async function readCache(key: string) {\n  return key;\n}\n"
            ),
            "app/live.ts": (
                'import { readCache } from "../lib/cache";\n'
                "export async function liveView(key: string) {\n"
                "  try {\n"
                "    return await readCache(key);\n"
                "  } catch (e) {\n"
                "    return null;\n"
                "  }\n"
                "}\n"
                "export async function render(key: string) {\n"
                "  return liveView(key);\n"
                "}\n"
            ),
            "app/job.ts": (
                'import { readCache } from "../lib/cache";\n'
                "export async function load(key: string) {\n"
                "  return readCache(key);\n"
                "}\n"
                "export async function step(key: string) {\n"
                "  return load(key);\n"
                "}\n"
                "export async function runJob(key: string) {\n"
                "  return step(key);\n"
                "}\n"
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(
                repo, languages={"typescript"}
            )
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        failing = await self.service.get_blast_radius(
            "lib/cache.ts:1", repo, snapshot_id=snapshot, failure=True
        )
        lines = [line for g in failing["by_component"] for line in g["places"]]
        # liveView handles the failure and carries on: render, behind it, gets
        # its fallback and is counted, not listed. In a failure, step, which
        # only calls on, is listed too: the error reaches it.
        self.assertEqual(
            sorted(lines),
            [
                "app/job.ts:3 load: calls readCache, the error passes to its callers",
                "app/job.ts:6 step: calls load, the error passes to its callers",
                "app/job.ts:9 runJob: calls step (through load), the error "
                "reaches whatever calls it from outside the graph",
                "app/live.ts:4 liveView: calls readCache, returns nothing (silent)",
            ],
        )
        self.assertEqual(
            failing["behind_handled_errors"],
            [
                "1 place in 1 file behind liveView (app/live.ts:4): they get "
                "its fallback (returns nothing (silent)), not the error"
            ],
        )
        self.assertNotIn("only pass", failing["says"])
        self.assertIn("1 handle the error and carry on", failing["says"])
        self.assertEqual(
            failing["paste"].split("\n"),
            [
                "4 places in 2 files, most consequential first. Paste every "
                "line into your answer: each is one file and the places in it "
                "to check or change.",
                "app/live.ts: liveView (4); returns nothing (silent); "
                "line 4: `return await readCache(key);`",
                "app/job.ts: load (3), step (6), runJob (9); "
                "the error passes to its callers; line 3: `return readCache(key);`",
            ],
        )
        self.assertTrue(failing["completeness"].startswith("Complete"))
        # In a change, step only passes it on: listed with its group.
        (component,) = [g["component"] for g in failing["by_component"]]
        listed = await self.service.get_blast_radius(
            "lib/cache.ts:1", repo, snapshot_id=snapshot, group=component
        )
        self.assertEqual(
            listed["by_component"][0]["only_pass_it_on"],
            ["app/job.ts:6 step: calls load"],
        )
        # A change, not a failure: catches stop nothing, render is listed.
        changing = await self.service.get_blast_radius(
            "lib/cache.ts:1", repo, snapshot_id=snapshot
        )
        self.assertNotIn("behind_handled_errors", changing)
        self.assertIn(
            "app/live.ts:10 render: calls liveView, entry point: nothing in "
            "the graph calls it",
            [line for g in changing["by_component"] for line in g["places"]],
        )

    @unittest.skipUnless(TS_READY, "Provision the typescript grammar")
    async def test_blast_radius_reaches_code_reacting_to_an_error_code(self):
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            "protocol/errors.ts": (
                "export const ErrorCodes = {\n"
                "  NOT_FOUND: 404,\n"
                "  CONFLICT: 409,\n"
                "  STARTED: 202,\n"
                "} as const;\n"
                "export class ApplicationError extends Error {\n"
                "  constructor(readonly code: number, message: string) {\n"
                "    super(message);\n"
                "  }\n"
                "}\n"
            ),
            "server/service.ts": (
                'import { ApplicationError, ErrorCodes } from "../protocol/errors";\n'
                "export function findProject(id: string) {\n"
                "  if (!id) {\n"
                '    throw new ApplicationError(ErrorCodes.NOT_FOUND, "no project");\n'
                "  }\n"
                "  return id;\n"
                "}\n"
                "export function rename(id: string) {\n"
                "  findProject(id);\n"
                '  throw new ApplicationError(ErrorCodes.CONFLICT, "taken");\n'
                "  new Notice(ErrorCodes.STARTED);\n"
                "}\n"
            ),
            "web/page.tsx": (
                'import { ErrorCodes } from "../protocol/errors";\n'
                "export function showError(err: any) {\n"
                "  if (err.code === ErrorCodes.NOT_FOUND) {\n"
                '    return "missing";\n'
                "  }\n"
                "  switch (err?.code) {\n"
                "    case ErrorCodes.CONFLICT:\n"
                '      return "taken";\n'
                "  }\n"
                "}\n"
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(
                repo, languages={"typescript"}
            )
            from test_fastapi_dependencies import scip_index

            def member(path, line, name):
                symbol = (
                    "scip-typescript npm acme 1.0.0 protocol/`errors.ts`/"
                    f"ErrorCodes.{name}."
                )
                return (line, name, 0, symbol, False)

            occurrences = {
                "server/service.ts": [
                    member("server/service.ts", 3, "NOT_FOUND"),
                    member("server/service.ts", 9, "CONFLICT"),
                    member("server/service.ts", 10, "STARTED"),
                ],
                "web/page.tsx": [
                    member("web/page.tsx", 2, "NOT_FOUND"),
                    member("web/page.tsx", 6, "CONFLICT"),
                ],
            }
            with tempfile.TemporaryDirectory() as scratch:
                indexes = (scip_index(files, occurrences, scratch),)
                contracts = await ServiceContractTool(Path(directory)).analyze(
                    repo, scip_indexes=indexes
                )
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        self.assertEqual(
            sorted(
                (
                    r.type,
                    r.source_match["qualified_name"].split("::")[-2],
                    r.target_match["qualified_name"].rpartition("::")[2],
                    r.properties["rule_id"],
                )
                for r in contracts.relationships
                if r.type in ("RAISES", "CATCHES")
            ),
            [
                (
                    "CATCHES",
                    "showError",
                    "ErrorCodes.CONFLICT",
                    "service-contracts.error-code-catch",
                ),
                (
                    "CATCHES",
                    "showError",
                    "ErrorCodes.NOT_FOUND",
                    "service-contracts.error-code-catch",
                ),
                (
                    "RAISES",
                    "findProject",
                    "ErrorCodes.NOT_FOUND",
                    "service-contracts.error-code-raise",
                ),
                (
                    "RAISES",
                    "rename",
                    "ErrorCodes.CONFLICT",
                    "service-contracts.error-code-raise",
                ),
            ],
        )
        (find,) = [
            n.properties["qualified_name"]
            for n in trees.nodes
            if "Symbol" in n.labels and n.properties["name"] == "findProject"
        ]
        radius = await self.service.get_blast_radius(
            find, repo, snapshot_id=snapshot, view="entry_points", failure=False
        )
        chains = sorted(e["chain"] for g in radius["groups"] for e in g["examples"])
        # Its caller is reached, but not through the caller's own CONFLICT.
        self.assertIn(
            "showError > [ErrorCode ErrorCodes.NOT_FOUND] > findProject", chains
        )
        self.assertFalse(any("CONFLICT" in chain for chain in chains), chains)
        self.assertIn("ErrorCode ErrorCodes.NOT_FOUND", radius["crosses_contracts"])

    @unittest.skipUnless(GO_READY, "Provision the go grammar")
    @needs_go
    async def test_contract_impact_separates_message_carriers_from_wrappers(self):
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        with tempfile.TemporaryDirectory() as directory:
            for path, content in GRPC_CLIENT.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"go"})
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        method = next(n.properties for n in contracts.nodes if "GrpcMethod" in n.labels)
        self.assertEqual(
            method["message_types"],
            ["example.com/guide/pb.Feature", "example.com/guide/pb.Point"],
        )
        carriers = sorted(
            (
                r.source_match["qualified_name"].split("::")[2],
                r.properties["message_types"],
            )
            for r in contracts.relationships
            if r.type == "CARRIES_MESSAGE"
        )
        self.assertIn(
            ("lookup", ["example.com/guide/pb.Feature", "example.com/guide/pb.Point"]),
            carriers,
        )
        self.assertNotIn("named", [c[0] for c in carriers])
        self.assertNotIn("report", [c[0] for c in carriers])
        impact = await self.service.get_contract_impact(
            method["qualified_name"], repo, snapshot_id=snapshot, max_depth=5
        )
        actions = {
            item["element"]["name"]: (item["depth"], item["action"])
            for item in impact["items"]
            if item["element"]["name"]
        }
        # lookup requests the method; named builds the Point lookup takes;
        # report and main only reach it through named, whose signature
        # hides the messages, so they re-test.
        self.assertEqual(actions["lookup"], (1, "must_change"))
        self.assertEqual(actions["named"], (2, "must_change"))
        self.assertEqual(actions["report"], (3, "retest"))
        self.assertEqual(actions["main"], (4, "retest"))

    @unittest.skipUnless(TS_READY, "Provision the typescript grammar")
    async def test_typescript_contract_messages_come_from_the_stub_signature(self):
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        with tempfile.TemporaryDirectory() as directory:
            for path, content in TS_GRPC_CLIENT.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(
                repo, languages={"typescript"}
            )
            contracts = await ServiceContractTool(Path(directory)).analyze(repo)
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        method = next(n.properties for n in contracts.nodes if "GrpcMethod" in n.labels)
        self.assertEqual(
            (method["request_message"], method["response_message"]),
            ("guide.Point", "guide.Feature"),
        )
        self.assertNotIn("message_types", method)
        impact = await self.service.get_contract_impact(
            method["qualified_name"], repo, snapshot_id=snapshot, max_depth=5
        )
        actions = {
            item["element"]["name"]: (item["depth"], item["action"])
            for item in impact["items"]
            if item["element"]["name"]
        }
        # named builds the Point lookup's signature takes; report only calls
        # named, whose signature names no message.
        self.assertEqual(actions["lookup"], (1, "must_change"))
        self.assertEqual(actions["named"], (2, "must_change"))
        self.assertEqual(actions["report"], (3, "retest"))

    async def test_contract_impact_action_is_unknown_without_message_types(self):
        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        snapshot = "s-" + uuid4().hex

        def node(labels, name, **extra):
            return NodeData(
                labels,
                {
                    "qualified_name": f"{repo}::{name}",
                    "repo_url": repo,
                    "name": name,
                    **extra,
                },
            )

        def edge(kind, source, target, **extra):
            return RelationshipData(
                kind,
                source.labels,
                {
                    "qualified_name": source.properties["qualified_name"],
                    "repo_url": repo,
                },
                target.labels,
                {
                    "qualified_name": target.properties["qualified_name"],
                    "repo_url": repo,
                },
                {**FIXTURE_EVIDENCE, **extra},
            )

        route = node(["HttpRoute", "Contract"], "GET /x")
        client = node(["Function", "Symbol"], "client", file_path="a.py")
        caller = node(["Function", "Symbol"], "caller", file_path="a.py")
        meta = ToolExecutionMetadata(
            "fixture",
            "1",
            0,
            custom_metrics={"snapshot_id": snapshot, "analysis_status": "succeeded"},
        )
        output = StandardizedOutput(
            [route, client, caller],
            [edge("REQUESTS", client, route), edge("CALLS", caller, client)],
            meta,
        )
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_tool_output("fixture", output, repo)
        self.assertTrue(written.success, written.errors)
        impact = await self.service.get_contract_impact(
            route.properties["qualified_name"], repo, snapshot_id=snapshot
        )
        self.assertEqual(
            [(i["element"]["name"], i["action"]) for i in impact["items"]],
            [("client", "must_change"), ("caller", "unknown")],
        )

    async def test_a_shared_fetch_helper_leads_only_to_the_calls_giving_the_route(
        self,
    ):
        # send sends every request, through doFetch; the address of the one
        # to /x comes from getX's call of doFetch (argument_from), so getX's
        # callers depend on the route and getY's and direct's do not.
        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        snapshot = "s-" + uuid4().hex

        def node(labels, name, **extra):
            return NodeData(
                labels,
                {
                    "qualified_name": f"{repo}::{name}",
                    "repo_url": repo,
                    "name": name,
                    **extra,
                },
            )

        def edge(kind, source, target, **extra):
            return RelationshipData(
                kind,
                source.labels,
                {
                    "qualified_name": source.properties["qualified_name"],
                    "repo_url": repo,
                },
                target.labels,
                {
                    "qualified_name": target.properties["qualified_name"],
                    "repo_url": repo,
                },
                {**FIXTURE_EVIDENCE, **extra},
            )

        def function(name, path, line):
            return node(
                ["Function", "Symbol"],
                name,
                file_path=path,
                start_line=line,
                end_line=line + 3,
            )

        route = node(["HttpRoute", "Contract"], "GET /x")
        handler = function("serveX", "server.py", 1)
        send = function("send", "client.ts", 40)
        fetch = function("doFetch", "client.ts", 1)
        direct = function("direct", "client.ts", 50)
        d_view = function("DView", "views.ts", 30)
        get_x = function("getX", "client.ts", 10)
        get_y = function("getY", "client.ts", 20)
        x_view = function("XView", "views.ts", 1)
        y_view = function("YView", "views.ts", 10)
        # A helper sending its own request too: its callers stay reached.
        other = node(["HttpRoute", "Contract"], "GET /z")
        own = function("zFetch", "client.ts", 30)
        z_caller = function("ZView", "views.ts", 20)
        edges = [
            edge("HANDLES", handler, route),
            edge("REQUESTS", send, route, line=41, argument_from=["client.ts:11"]),
            edge("CALLS", fetch, send, line=2),
            edge("CALLS", direct, send, line=51),
            edge("CALLS", d_view, direct, line=31),
            edge("CALLS", get_x, fetch, line=11),
            edge("CALLS", get_y, fetch, line=21),
            edge("CALLS", x_view, get_x, line=2),
            edge("CALLS", y_view, get_y, line=11),
            edge("HANDLES", handler, other),
            edge("REQUESTS", own, other, line=31),
            edge("CALLS", z_caller, own, line=21),
        ]
        meta = ToolExecutionMetadata(
            "fixture",
            "1",
            0,
            custom_metrics={"snapshot_id": snapshot, "analysis_status": "succeeded"},
        )
        nodes = [route, handler, send, fetch, get_x, get_y, x_view, y_view]
        nodes += [direct, d_view]
        output = StandardizedOutput(nodes + [other, own, z_caller], edges, meta)
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_tool_output("fixture", output, repo)
        self.assertTrue(written.success, written.errors)
        radius = await self.service.get_blast_radius(
            handler.properties["qualified_name"],
            repo,
            snapshot_id=snapshot,
            view="places",
            failure=False,
        )
        text = json.dumps(radius)
        for reached in ("send", "doFetch", "getX", "XView", "zFetch", "ZView"):
            self.assertIn(reached, text)
        for left in ("getY", "YView", "direct", "DView"):
            self.assertNotIn(left, text)

    async def test_a_request_edge_started_at_the_caller_keeps_its_callers(self):
        # The index starts the request at getX, the method whose call of the
        # shared helper gives the address (sent_through names the helper);
        # argument_from lists that call, inside getX itself. Every caller of
        # getX sends the request.
        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        snapshot = "s-" + uuid4().hex

        def function(name, path, line):
            return NodeData(
                ["Function", "Symbol"],
                {
                    "qualified_name": f"{repo}::{name}",
                    "repo_url": repo,
                    "name": name,
                    "file_path": path,
                    "start_line": line,
                    "end_line": line + 3,
                },
            )

        def edge(kind, source, target, **extra):
            return RelationshipData(
                kind,
                source.labels,
                {
                    "qualified_name": source.properties["qualified_name"],
                    "repo_url": repo,
                },
                target.labels,
                {
                    "qualified_name": target.properties["qualified_name"],
                    "repo_url": repo,
                },
                {**FIXTURE_EVIDENCE, **extra},
            )

        route = NodeData(
            ["HttpRoute", "Contract"],
            {"qualified_name": f"{repo}::GET /x", "repo_url": repo, "name": "GET /x"},
        )
        handler = function("serveX", "server.py", 1)
        send = function("send", "client.ts", 40)
        get_x = function("getX", "client.ts", 10)
        x_view = function("XView", "views.ts", 1)
        x_page = function("XPage", "pages.ts", 1)
        edges = [
            edge("HANDLES", handler, route),
            edge(
                "REQUESTS",
                get_x,
                route,
                line=11,
                sent_line=41,
                sent_through=send.properties["qualified_name"],
                argument_from=["client.ts:11"],
            ),
            edge("CALLS", get_x, send, line=11),
            edge("CALLS", x_view, get_x, line=2),
            edge("CALLS", x_page, x_view, line=2),
        ]
        meta = ToolExecutionMetadata(
            "fixture",
            "1",
            0,
            custom_metrics={"snapshot_id": snapshot, "analysis_status": "succeeded"},
        )
        output = StandardizedOutput(
            [route, handler, send, get_x, x_view, x_page], edges, meta
        )
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_tool_output("fixture", output, repo)
        self.assertTrue(written.success, written.errors)
        radius = await self.service.get_blast_radius(
            handler.properties["qualified_name"],
            repo,
            snapshot_id=snapshot,
            view="places",
            failure=False,
        )
        text = json.dumps(radius)
        for reached in ("getX", "XView", "XPage"):
            self.assertIn(reached, text)

    async def test_contract_impact_follows_foreign_keys(self):
        from deepthought.analysis.tools.data_contracts.tool import DataContractTool

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            "pyproject.toml": '[project]\nname = "shop"\n',
            "db/schema.sql": "CREATE TABLE users (id int);\n"
            "CREATE TABLE orders (id int, user_id int REFERENCES users (id));\n",
            "shop/store.py": "import sqlite3\n"
            "\n"
            "def totals(conn):\n"
            '    return conn.execute("SELECT id FROM orders")\n',
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"python"})
            tables = await DataContractTool(Path(directory)).analyze(
                repo, languages=["python"]
            )
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, tables], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        users = next(
            i["qualified_name"]
            for i in (
                await self.service.search_contracts(
                    "users", repo, snapshot_id=snapshot, kind="DbTable"
                )
            )["items"]
        )
        impact = await self.service.get_contract_impact(
            users, repo, snapshot_id=snapshot, max_depth=3
        )
        # orders references users, and totals reads orders.
        self.assertEqual(
            [(row[0], row[1], row[3]) for row in self.rows(impact)],
            [
                ("orders", 1, ["REFERENCES_TABLE"]),
                ("totals", 2, ["READS", "REFERENCES_TABLE"]),
            ],
        )

    async def test_blast_radius_follows_data_written_through_a_helper(self):
        from deepthought.analysis.tools.data_contracts.tool import DataContractTool

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            "pyproject.toml": '[project]\nname = "billing"\n',
            "db/schema.sql": (
                "CREATE TABLE instances (id int, stopped int);\n"
                "CREATE TABLE usage (id int, credits int);\n"
                "CREATE TABLE audit (id int);\n"
            ),
            "billing/jobs.py": "import sqlite3\n"
            "\n"
            "def stop(conn):\n"
            '    conn.execute("UPDATE instances SET stopped = 1")\n'
            "\n"
            "def find_stopped(conn):\n"
            '    return conn.execute("SELECT id FROM instances WHERE stopped = 1")\n'
            "\n"
            "def insert_usage(conn):\n"
            '    conn.execute("INSERT INTO usage (id, credits) VALUES (1, 2)")\n'
            "\n"
            "def log(conn):\n"
            '    conn.execute("INSERT INTO audit (id) VALUES (1)")\n'
            "\n"
            "def reconcile(conn):\n"
            "    find_stopped(conn)\n"
            "    insert_usage(conn)\n"
            "\n"
            "def balance(conn):\n"
            '    return conn.execute("SELECT sum(credits) FROM usage")\n'
            "\n"
            "def audit_count(conn):\n"
            '    return conn.execute("SELECT count(id) FROM audit")\n'
            "\n"
            "def handler(conn):\n"
            "    stop(conn)\n"
            "    log(conn)\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"python"})
            tables = await DataContractTool(Path(directory)).analyze(
                repo, languages=["python"]
            )
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, tables], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        (stop,) = [
            n.properties["qualified_name"]
            for n in trees.nodes
            if n.properties.get("name") == "stop"
        ]
        radius = await self.service.get_blast_radius(
            stop, repo, snapshot_id=snapshot, view="entry_points", failure=False
        )
        chains = sorted(
            e["chain"] for g in radius["groups"] for e in g["examples"] if "chain" in e
        )
        # reconcile reads the stopped instances and writes usage through a
        # helper, so usage's readers change too. The handler that calls stop
        # also writes audit, but reads nothing stop writes: audit's readers
        # are not reached.
        self.assertEqual(
            chains,
            [
                "balance > [DbTable usage] > reconcile > find_stopped ...",
                "handler > stop",
                "reconcile > find_stopped > [DbTable instances] > stop",
            ],
        )
        self.assertFalse(any("audit_count" in chain for chain in chains), chains)

    async def test_column_impact_separates_readers_writers_and_unknown(self):
        from deepthought.analysis.tools.data_contracts.tool import DataContractTool

        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        files = {
            "pyproject.toml": '[project]\nname = "shop"\n',
            "db/schema.sql": "CREATE TABLE users (id int, email text, name text);\n",
            "shop/store.py": "import sqlite3\n"
            "\n"
            "def find(conn, key):\n"
            '    return conn.execute("SELECT email FROM users WHERE id = ?", (key,))\n'
            "\n"
            "def names(conn):\n"
            '    return conn.execute("SELECT name FROM users")\n'
            "\n"
            "def set_email(conn, value):\n"
            '    conn.execute("UPDATE users SET email = ?, name = ?", (value, value))\n'
            "\n"
            "def odd(conn):\n"
            '    return conn.execute("SELECT nope FROM users")\n'
            "\n"
            "def page(conn):\n"
            "    return find(conn, 1)\n"
            "\n"
            "def save(conn):\n"
            '    set_email(conn, "x")\n',
        }
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            trees = await TreeSitterTool(directory).analyze(repo, languages={"python"})
            tables = await DataContractTool(Path(directory)).analyze(
                repo, languages=["python"]
            )
        snapshot = trees.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([trees, tables], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        found = await self.service.search_contracts(
            "users.email", repo, snapshot_id=snapshot, kind="DbColumn"
        )
        self.assertEqual([i["name"] for i in found["items"]], ["users.email"])
        impact = await self.service.get_contract_impact(
            found["items"][0]["qualified_name"], repo, snapshot_id=snapshot
        )
        # The writer and the declaring file are the change set.
        self.assertEqual(
            [
                (p["file_path"] if p["top_level"] else p["name"], p["relations"])
                for p in impact["providers"]
            ],
            [("db/schema.sql", ["DECLARES"]), ("set_email", ["WRITES_COLUMN"])],
        )
        # The reader must change; callers of the reader and of the writer
        # re-test; names reads other columns of users and is not affected.
        self.assertEqual(
            sorted(
                (item["element"]["name"], item["depth"], item["action"])
                for item in impact["items"]
                if item["element"].get("kind") == "Function"
            ),
            [
                ("find", 1, "must_change"),
                ("page", 2, "retest"),
                ("save", 1, "retest"),
            ],
        )
        # The writer's other column (name) is not a dependent, nor a way to
        # its readers (names).
        self.assertEqual(
            [
                item["element"]["name"]
                for item in impact["items"]
                if "DbColumn" in item["element"]["labels"]
                or item["element"]["name"] == "names"
            ],
            [],
        )
        # odd names no column of users: whether it uses email is unknown.
        self.assertEqual(
            [(u["name"], u["relations"]) for u in impact["unresolved_users"]],
            [("odd", ["READS"])],
        )
        self.assertFalse(impact["unresolved_users_truncated"])

    async def test_blast_radius_follows_a_written_column_to_its_readers(self):
        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        snapshot = "s-" + uuid4().hex

        def node(labels, name, **extra):
            return NodeData(
                labels,
                {
                    "qualified_name": f"{repo}::{name}",
                    "repo_url": repo,
                    "name": name,
                    **extra,
                },
            )

        def edge(kind, source, target):
            return RelationshipData(
                kind,
                source.labels,
                {
                    "qualified_name": source.properties["qualified_name"],
                    "repo_url": repo,
                },
                target.labels,
                {
                    "qualified_name": target.properties["qualified_name"],
                    "repo_url": repo,
                },
                {**FIXTURE_EVIDENCE, "line": 1},
            )

        column = node(["DbColumn", "Contract"], "users.email")
        writer = node(["Function", "Symbol"], "set_email", file_path="a/store.go")
        reader = node(["Function", "Symbol"], "find", file_path="b/query.ts")
        page = node(["Function", "Symbol"], "page", file_path="b/page.ts")
        edges = [
            edge("WRITES_COLUMN", writer, column),
            edge("READS_COLUMN", reader, column),
            edge("CALLS", page, reader),
        ]
        meta = ToolExecutionMetadata(
            "fixture",
            "1",
            0,
            custom_metrics={"snapshot_id": snapshot, "analysis_status": "succeeded"},
        )
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_tool_output(
            "fixture",
            StandardizedOutput([column, writer, reader, page], edges, meta),
            repo,
        )
        self.assertTrue(written.success, written.errors)
        radius = await self.service.get_blast_radius(
            writer.properties["qualified_name"],
            repo,
            snapshot_id=snapshot,
            view="entry_points",
            failure=False,
        )
        self.assertIn(
            "page > find > [DbColumn users.email] > set_email",
            [e.get("chain") for g in radius["groups"] for e in g["examples"]],
        )

    async def test_column_impact_reaches_the_payloads_holding_it(self):
        repo = "impact-" + uuid4().hex
        self.repos.append(repo)
        snapshot = "s-" + uuid4().hex

        def node(labels, name, **extra):
            return NodeData(
                labels,
                {
                    "qualified_name": f"{repo}::{name}",
                    "repo_url": repo,
                    "name": name,
                    **extra,
                },
            )

        def edge(kind, source, target, **extra):
            return RelationshipData(
                kind,
                source.labels,
                {
                    "qualified_name": source.properties["qualified_name"],
                    "repo_url": repo,
                },
                target.labels,
                {
                    "qualified_name": target.properties["qualified_name"],
                    "repo_url": repo,
                },
                {**FIXTURE_EVIDENCE, **extra},
            )

        column = node(["DbColumn", "Contract"], "item.title")
        other = node(["DbColumn", "Contract"], "item.id")
        # ItemBase declares title; Item is the table, ItemPublic the
        # response, Page a response that holds only the id.
        base = node(["Class", "Symbol"], "ItemBase", file_path="models.py")
        table = node(["Class", "Symbol"], "Item", file_path="models.py")
        public = node(["Class", "Symbol"], "ItemPublic", file_path="models.py")
        page = node(["Class", "Symbol"], "Page", file_path="models.py")
        route = node(["HttpRoute", "Contract"], "GET /items/{id}")
        listing = node(["HttpRoute", "Contract"], "GET /items")
        handler = node(["Function", "Symbol"], "read_item", file_path="api.py")
        client = node(["Function", "Symbol"], "readItem", file_path="sdk.ts")
        page_client = node(["Function", "Symbol"], "readItems", file_path="sdk.ts")
        view = node(["Function", "Symbol"], "ItemView", file_path="view.tsx")
        # Uses the payload type, but not as what a route carries.
        helper = node(["Function", "Symbol"], "to_public", file_path="api.py")
        nodes = [column, other, base, table, public, page, route, listing]
        nodes += [handler, client, page_client, view, helper]
        edges = [
            edge("MAPS_COLUMN", base, column, field="title"),
            edge("MAPS_COLUMN", table, other, field="id"),
            edge("INHERITS_FROM", table, base),
            edge("INHERITS_FROM", public, base),
            edge("MAPS_COLUMN", page, other, field="id"),
            edge("CARRIES", route, public, direction="response"),
            edge("CARRIES", listing, page, direction="response"),
            edge("HANDLES", handler, route),
            edge("REQUESTS", client, route),
            edge("REQUESTS", page_client, listing),
            edge("CALLS", view, client),
            edge("CALLS", helper, public),
        ]
        meta = ToolExecutionMetadata(
            "fixture",
            "1",
            0,
            custom_metrics={"snapshot_id": snapshot, "analysis_status": "succeeded"},
        )
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_tool_output("fixture", StandardizedOutput(nodes, edges, meta), repo)
        self.assertTrue(written.success, written.errors)
        impact = await self.service.get_contract_impact(
            column.properties["qualified_name"], repo, snapshot_id=snapshot
        )
        # The route carrying a type that holds title must change, and so
        # must its clients; their callers re-test. The handler provides the
        # route rather than depending on it. The listing, its clients and
        # the payload type's other users are not affected.
        self.assertEqual(
            [
                (
                    i["element"]["name"],
                    i["depth"],
                    i["action"],
                    [e["type"] for e in i["edges"]],
                )
                for i in impact["items"]
            ],
            [
                ("GET /items/{id}", 1, "must_change", ["CARRIES"]),
                ("readItem", 2, "must_change", ["REQUESTS", "CARRIES"]),
                ("ItemView", 3, "retest", ["CALLS", "REQUESTS", "CARRIES"]),
            ],
        )

    @staticmethod
    def rows_edges(response):
        return [item["edges"] for item in response["items"]]


if __name__ == "__main__":
    unittest.main()


class ReachedThroughTests(unittest.TestCase):
    def test_what_is_reached_only_through_a_left_out_node_goes_with_it(self):
        from deepthought.query.blast_radius import _reached_through

        # seed <- fake <- table <- reader; seed <- real; a <-> b loop.
        parent = {
            "fake": ("seed", "RECEIVES_VALUE"),
            "table": ("fake", "WRITES"),
            "reader": ("table", "READS"),
            "real": ("seed", "CALLS"),
            "a": ("b", "CALLS"),
            "b": ("a", "CALLS"),
        }
        self.assertEqual(
            _reached_through({"fake"}, parent), {"fake", "table", "reader"}
        )
        self.assertEqual(_reached_through(set(), parent), set())
