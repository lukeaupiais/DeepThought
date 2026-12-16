"""The startup map of what a snapshot's graph holds (graph_map.render)."""

from pathlib import Path
import subprocess
import tempfile
import unittest

from deepthought.query.graph_map import instructions, outside_graph, render

FACTS = {
    "repo_url": "https://example.test/shop",
    "snapshot_id": "s1",
    "completed_at": 1796000000000,
    "commits": ["0123456789abcdef0123"],
    "files": {"go": 3, "python": 2},
    "file_statuses": {"analyzed": 4, "skipped": 1},
    "not_analysed": ["big.py"],
    "diagnostics": {"file_limit": 1},
    "declarations": {"Function": 9, "File": 5, "HttpRoute": 2},
    "edges": {"CALLS": 7, "HANDLES": 2},
    "components": [{"kind": "go_module", "n": 1, "names": ["shop"]}],
    "deployed_services": ["shop-api"],
    "contracts": [{"kind": "HttpRoute", "n": 2, "provided": 2, "used": 1}],
    "entry_points": {"api": 2, "consumers": 0, "main": 1},
    "coverage": [
        {
            "family": "CALLS",
            "language": "go",
            "status": "linked",
            "resolver": ["scip-go@0.1"],
            "files": 3,
            "files_linked": 3,
            "linked": 7,
            "unresolved": 1,
            "ambiguous": 0,
        },
        {"family": "CALLS", "language": "python", "status": "no_sites"},
        {
            "family": "HANDLES",
            "protocol": "http",
            "language": "go",
            "status": "not_linked",
            "reason": "parser_rules",
            "sites": 3,
            "unread": 1,
        },
        {
            "family": "HANDLES",
            "protocol": "graphql",
            "language": "go",
            "status": "not_linked",
            "reason": "not_supported",
            "sites": 0,
        },
        {
            "family": "IMPORTS",
            "language": "python",
            "status": "not_linked",
            "resolver": ["tree-sitter"],
            "reason": "parser_rules",
        },
    ],
    "unresolved_calls": {"scip_external": 4, "scip_no_occurrence": 1},
}


class RenderTests(unittest.TestCase):
    def test_says_what_is_there_and_what_is_not(self):
        text = render(FACTS)
        for expected in (
            "repository_id: https://example.test/shop",
            "snapshot_id: s1",
            "commit 0123456789ab.",
            "Files: 5 (go 3, python 2); not fully analysed: skipped 1 (big.py).",
            "Analysis diagnostics: file_limit 1.",
            "Nodes: Function 9, File 5, HttpRoute 2.",
            "Edges: CALLS 7, HANDLES 2.",
            "Calls: go linked by scip-go@0.1 in 3/3 files",
            "IMPORTS python not_linked (tree-sitter, parser_rules)",
            "4 into code outside the repository; scip_no_occurrence 1.",
            "Components: 1 go_module (shop). Each name is a getBlastRadius subject",
            "Deployed services, each a getBlastRadius subject that takes the "
            "service's package and every unit that deploys it: shop-api.",
            "HttpRoute 2 (2 with a provider, 1 with a client)",
            "None extracted: DbTable, GraphqlField, GrpcMethod, JsonRpcMethod, MessageDestination.",
            "API handlers 2, message consumers 0, main functions 1, tests 0.",
            "search those as text",
            "Contract sites, read by parser rules: HANDLES http 3; seen but not "
            "read (a non-literal path or name): HANDLES http 1.",
            "No contract reader: graphql in go.",
        ):
            self.assertIn(expected, text)
        self.assertNotIn("python no_sites", text)
        self.assertNotIn("INCOMPLETE CALL GRAPH", text)

    def test_counts_http_requests_called_in_the_repository(self):
        request = {
            "family": "REQUESTS",
            "protocol": "http",
            "status": "not_linked",
            "reason": "parser_rules",
        }
        coverage = [
            {**request, "language": "go", "sites": 4, "linked": 2, "no_path": 1},
            {
                **request,
                "language": "typescript",
                "sites": 9,
                "linked": 4,
                "ambiguous": 1,
                "unresolved": 4,
                "no_path": 2,
                "external": 1,
            },
        ]
        text = render({**FACTS, "coverage": FACTS["coverage"] + coverage})
        self.assertIn(
            "HTTP requests with a literal path, called in the repository: 9, "
            "linked to a route: 6, ambiguous: 1, no route found: 2; besides, 1 "
            "go to outside hosts and 3 build their whole URL at run time.",
            text,
        )

    def test_counts_deployed_configuration(self):
        text = render(
            {
                **FACTS,
                "configuration": {"keys": 9, "deployed": 7, "read": 3, "files": 2},
            }
        )
        self.assertIn(
            "Deployed configuration: 2 files (manifests, Helm values and "
            "templates, Compose and .env files); 7 ConfigKey nodes set by the "
            "workloads that mount them (SETS_CONFIG), 3 of them read by code "
            "(READS_CONFIG); 9 ConfigKey nodes in all.",
            text,
        )

    def test_names_shared_resources_as_subjects(self):
        shared = [
            {
                "kind": "ConfigKey",
                "n": 2,
                "top": [{"name": "redis.address", "users": 5}],
            },
            {"kind": "Datastore", "n": 1, "top": [{"name": "redis", "users": 37}]},
            {
                "kind": "MessageDestination",
                "n": 3,
                "top": [
                    {"name": "chan:prebuilds", "users": 4},
                    {"name": "chan:headless", "users": 2},
                ],
            },
        ]
        services = [
            {"name": "shop::k8s:Service/redis", "keys": 1, "datastore": True},
            {"name": "shop::k8s:Service/server", "keys": 9, "datastore": False},
        ]
        text = render({**FACTS, "shared": shared, "named_services": services})
        self.assertIn(
            "Shared resources (a getBlastRadius subject that reaches every place "
            "using it, across files and services, in one call, instead of one "
            "call per file): Datastore 1 (redis used by 37); MessageDestination 3 "
            "(chan:prebuilds used by 4, chan:headless used by 2); deployed "
            "Service named by a client address (shop::k8s:Service/redis, "
            "shop::k8s:Service/server); ConfigKey set by the deployment and read "
            "by code 2 (redis.address used by 5). "
            'Example: getBlastRadius(subject="redis").',
            text,
        )
        self.assertNotIn("Shared resources", render(FACTS))
        # Infrastructure comes first in the example: a service before a key.
        text = render({**FACTS, "shared": shared[:1], "named_services": services[1:]})
        self.assertIn(
            'Example: getBlastRadius(subject="shop::k8s:Service/server")', text
        )

    def test_says_when_calls_are_unlinked_for_missing_dependencies(self):
        text = render(
            {
                **FACTS,
                "unresolved_calls": {
                    "go_builtin": 3,
                    "scip_external": 4,
                    "scip_dependencies_unavailable": 9,
                    "scip_package_not_loaded": 2,
                },
            }
        )
        self.assertIn(
            "7 into code outside the repository; scip_dependencies_unavailable 9, "
            "scip_package_not_loaded 2.",
            text,
        )
        self.assertIn(
            "INCOMPLETE CALL GRAPH: call sites the indexer could not type, 9 "
            "because the indexer ran without the project's dependencies "
            "(diagnostic dependencies_unavailable); 2 because the indexer could "
            "not load the called package.",
            text,
        )

    def test_names_go_packages_the_call_graph_could_not_load(self):
        metric = {
            "sites": 5,
            "edges": 6,
            "packages": 3,
            "failed_packages": {
                "svc/api": "panic: unexpected expr: *ast.KeyValueExpr\n\ngoroutine 1"
            },
        }
        text = render({**FACTS, "go_dynamic_calls": metric})
        self.assertIn(
            "INCOMPLETE GO CALL GRAPH: Go calls through interfaces and function "
            "values (call graph "
            "analysis): 6 edges at 5 sites; 1 of 3 packages not loaded, so their "
            "dynamic calls are missing: search those as text (svc/api; first "
            "error: panic: unexpected expr: *ast.KeyValueExpr).",
            text,
        )
        self.assertNotIn("not loaded", render({**FACTS, "go_dynamic_calls": None}))
        self.assertNotIn(
            "INCOMPLETE GO CALL GRAPH",
            render({**FACTS, "go_dynamic_calls": {**metric, "failed_packages": {}}}),
        )

    def test_instructions_point_to_the_tools(self):
        text = instructions([FACTS], query_tool=False, more=["https://x.test/y"])
        self.assertIn("getBlastRadius", text)
        self.assertNotIn("queryGraph", text)
        self.assertIn(
            "Other repositories with complete snapshots: https://x.test/y", text
        )
        self.assertIn("queryGraph", instructions([FACTS], query_tool=True))
        self.assertIn("No complete snapshot", instructions([]))

    def test_names_tracked_files_the_graph_lacks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("a.go", "b.go", "c.py", "Dockerfile", "d.yaml"):
                (root / name).write_text("x\n")
            subprocess.run(["git", "init", "-q", directory], check=True)
            subprocess.run(["git", "-C", directory, "add", "."], check=True)
            outside = outside_graph(root, {"c.py"})
            self.assertEqual(outside, {".go": 2, "Dockerfile": 1, ".yaml": 1})
            text = render({**FACTS, "outside_graph": outside})
            self.assertIn(
                "Tracked files not in the graph, none of them read as deployed "
                "configuration (CI, build and lint files among them), so search "
                "them as text: 4 (.go 2, .yaml 1, Dockerfile 1).",
                text,
            )
        self.assertIsNone(outside_graph(Path(directory), set()))


if __name__ == "__main__":
    unittest.main()
