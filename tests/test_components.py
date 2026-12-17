"""Components that build manifests declare, and file membership by root."""

import asyncio
import importlib.util
import os
import shutil
import subprocess
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from deepthought.analysis.tools.components import deploy_facts
from deepthought.analysis.tools.components import history
from deepthought.analysis.tools.components.tool import ComponentsTool
from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool
from deepthought.core.tools.evidence import get_rule
from deepthought.analysis.tools.components.manifests import (
    Component,
    enclosing_components,
    extract_components,
    scan_components,
)
from deepthought.analysis.engine.write_coordinator import (
    WriteCoordinatorConfig,
    _combine,
)
from deepthought.analysis.tools.components.deployments import compose_declarations
from deploy_tools_ready import needs_deploy_tools

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)
YAML = importlib.util.find_spec("yaml")

WORKSPACE = {
    "pyproject.toml": '[build-system]\nrequires = ["hatchling"]\n\n'
    '[project]\nname = "app"\nversion = "1"\n',
    "app/main.py": "from app import util\n",
    "app/util.py": "def helper():\n    return 1\n",
    "web/package.json": '{"name": "@acme/web", "private": true}\n',
    "web/src/index.ts": "export const x = 1;\n",
    "web/nested/package.json": '{"private": true}\n',
    "web/nested/a.ts": "export const y = 2;\n",
    "svc/go.mod": "// service\nmodule example.com/svc\n\ngo 1.22\n",
    "svc/main.go": "package main\n",
    "crates/core/Cargo.toml": '[package]\nname = "core-lib"\nversion = "0.1.0"\n',
    "crates/Cargo.toml": '[workspace]\nmembers = ["core"]\n',
    "java/pom.xml": '<?xml version="1.0"?>\n'
    '<project xmlns="http://maven.apache.org/POM/4.0.0">'
    "<parent><artifactId>parent</artifactId></parent>"
    "<artifactId>billing</artifactId></project>\n",
    "tools/pyproject.toml": "[tool.ruff]\nline-length = 100\n",
    "tools/check.py": "print(1)\n",
}


def write(directory, files):
    for path, content in files.items():
        target = Path(directory) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)


class ExtractionTests(unittest.TestCase):
    def test_each_manifest_kind(self):
        cases = {
            "pyproject.toml": [Component("python_project", "pyproject.toml", "app", 4)],
            "web/package.json": [
                Component("node_package", "web/package.json", "@acme/web")
            ],
            "web/nested/package.json": [
                Component("node_package", "web/nested/package.json", None)
            ],
            "svc/go.mod": [Component("go_module", "svc/go.mod", "example.com/svc", 2)],
            "crates/core/Cargo.toml": [
                Component("cargo_package", "crates/core/Cargo.toml", "core-lib", 1)
            ],
            "crates/Cargo.toml": [],
            "java/pom.xml": [Component("maven_module", "java/pom.xml", "billing")],
            "tools/pyproject.toml": [],
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                self.assertEqual(
                    extract_components(path, WORKSPACE[path].encode()), expected
                )

    def test_poetry_name_and_invalid_manifests(self):
        poetry = b'[tool.poetry]\nname = "legacy"\n'
        self.assertEqual(
            extract_components("pyproject.toml", poetry),
            [Component("python_project", "pyproject.toml", "legacy", 1)],
        )
        for path, content in (
            ("package.json", b"{not json"),
            ("package.json", b"[1, 2]"),
            ("pyproject.toml", b"[project\n"),
            ("go.mod", b"go 1.22\n"),
            ("pom.xml", b"<project><parent/></project>"),
            ("Cargo.toml", b"[package]\nversion = 1\n"),
        ):
            with self.subTest(path=path, content=content):
                self.assertIsNone(extract_components(path, content))

    def test_roots(self):
        self.assertEqual(Component("go_module", "go.mod", "m").root, "")
        self.assertEqual(Component("go_module", "a/b/go.mod", "m").root, "a/b")


class MembershipTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        write(directory.name, WORKSPACE)
        self.root = directory.name
        self.scan = scan_components(self.root)

    def names(self, path):
        return [
            (c.kind, c.root) for c in enclosing_components(path, self.scan.components)
        ]

    def test_nearest_root_of_each_kind(self):
        self.assertEqual(self.names("app/main.py"), [("python_project", "")])
        # The nested package.json is its own package root, without a name.
        self.assertEqual(
            self.names("web/nested/a.ts"),
            [("node_package", "web/nested"), ("python_project", "")],
        )
        self.assertEqual(
            self.names("web/src/index.ts"),
            [("node_package", "web"), ("python_project", "")],
        )
        self.assertEqual(
            self.names("svc/main.go"),
            [("go_module", "svc"), ("python_project", "")],
        )
        # A prefix of a directory name is not an enclosing directory.
        self.assertEqual(self.names("svcx/main.go"), [("python_project", "")])

    def test_tool_configuration_and_workspaces_declare_nothing(self):
        roots = {(c.kind, c.root) for c in self.scan.components}
        self.assertNotIn(("python_project", "tools"), roots)
        self.assertNotIn(("cargo_package", "crates"), roots)
        self.assertEqual(len(self.scan.components), 6)
        self.assertEqual(self.scan.diagnostics, ())

    def test_patterns_and_skipped_directories(self):
        write(self.root, {"node_modules/dep/package.json": '{"name":"dep"}'})
        scan = scan_components(self.root, exclude=("web/*",))
        manifests = {c.manifest for c in scan.components}
        self.assertNotIn("node_modules/dep/package.json", manifests)
        self.assertFalse(any(m.startswith("web/") for m in manifests))

    def test_invalid_manifest_is_a_diagnostic(self):
        write(self.root, {"broken/package.json": "{"})
        scan = scan_components(self.root)
        self.assertEqual(
            scan.diagnostics,
            (("broken/package.json", "Manifest is not valid or declares no name"),),
        )

    def test_yaml_with_a_value_its_tag_cannot_build_is_skipped(self):
        # A fixture of invalid input: the YAML parses, but !!int cannot
        # build an integer from "nope" (PyYAML raises ValueError).
        write(self.root, {"testdata/invalid.yaml": "steps:\n  count: !!int nope\n"})
        scan = scan_components(self.root)
        self.assertFalse(
            any(c.manifest == "testdata/invalid.yaml" for c in scan.components)
        )


class ToolTests(unittest.TestCase):
    def analyze(self, files, tool=ComponentsTool, **options):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            return asyncio.run(tool(directory).analyze("repo", **options))

    def test_output_records_evidence_and_identity(self):
        output = self.analyze(WORKSPACE)
        metrics = output.metadata.custom_metrics
        self.assertEqual(metrics["analysis_status"], "succeeded")
        self.assertEqual(metrics["capabilities"], ["components"])
        self.assertEqual(metrics["model_tokens"], 0)
        self.assertEqual(
            metrics["component_counts"],
            {
                "cargo_package": 1,
                "go_module": 1,
                "maven_module": 1,
                "node_package": 2,
                "python_project": 1,
            },
        )
        components = {
            n.properties["manifest"]: n.properties
            for n in output.nodes
            if "Component" in n.labels
        }
        self.assertEqual(
            components["web/package.json"]["qualified_name"],
            "repo::web/package.json::node_package::component",
        )
        self.assertNotIn("name", components["web/nested/package.json"])
        self.assertEqual(
            components["web/nested/package.json"]["display_name"], "web/nested"
        )
        for relationship in output.relationships:
            rule = get_rule(relationship.properties["rule_id"])
            self.assertEqual(rule.evidence_type, "resolved")
            self.assertNotIn("confidence", relationship.properties)
        declares = [r for r in output.relationships if r.type == "DECLARES"]
        self.assertEqual(len(declares), 6)
        # The same inputs give the same snapshot; a changed manifest does not.
        again = self.analyze(WORKSPACE)
        self.assertEqual(
            metrics["snapshot_id"], again.metadata.custom_metrics["snapshot_id"]
        )
        changed = self.analyze({**WORKSPACE, "svc/go.mod": "module example.com/x\n"})
        self.assertNotEqual(
            metrics["snapshot_id"], changed.metadata.custom_metrics["snapshot_id"]
        )

    def test_invalid_manifest_makes_analysis_partial(self):
        output = self.analyze({**WORKSPACE, "bad/package.json": "{"})
        self.assertEqual(output.metadata.custom_metrics["analysis_status"], "partial")
        self.assertEqual(
            output.metadata.warnings,
            ["bad/package.json: Manifest is not valid or declares no name"],
        )

    @unittest.skipUnless(READY, "Provision the python extra")
    def test_combined_revision_links_every_tool_file(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, WORKSPACE)
            outputs = [
                asyncio.run(
                    TreeSitterTool(directory).analyze("repo", languages={"python"})
                ),
                asyncio.run(ComponentsTool(directory).analyze("repo")),
            ]
        combined, _ = _combine(outputs, "repo", "rev", WriteCoordinatorConfig())
        part_of = sorted(
            (
                r.source_match["qualified_name"].split("::")[1],
                r.target_match["qualified_name"].split("::")[1],
            )
            for r in combined.relationships
            if r.type == "PART_OF"
        )
        self.assertIn(("app/main.py", "pyproject.toml"), part_of)
        self.assertIn(("tools/check.py", "pyproject.toml"), part_of)
        self.assertIn(("svc/go.mod", "svc/go.mod"), part_of)
        # Each edge once, though the components tool linked its manifests too.
        self.assertEqual(len(part_of), len(set(part_of)))
        membership = combined.metadata.custom_metrics["component_membership"]
        self.assertEqual(membership["files_outside"], 0)
        # Tree-sitter alone is unchanged: no membership metrics or edges.
        alone, _ = _combine(outputs[:1], "repo", "rev", WriteCoordinatorConfig())
        self.assertNotIn("component_membership", alone.metadata.custom_metrics)


class HistoryTests(unittest.TestCase):
    def test_pairs_weigh_less_in_wide_commits(self):
        commits = [["a.py", "b.py"], ["a.py", "b.py", "c.py"], ["a.py", "gone.py"]]
        commits.append([f"f{i}.py" for i in range(60)] + ["a.py", "c.py"])
        ties = history.changed_together(commits, {"a.py", "b.py", "c.py"})
        self.assertEqual(ties[("a.py", "b.py")], (1.5, 2))
        self.assertEqual(ties[("a.py", "c.py")], (0.5, 1))
        # A file no longer present, and a commit of 62 files, tie nothing.
        self.assertNotIn(("a.py", "gone.py"), ties)
        self.assertEqual(ties[("c.py", "a.py")], (0.5, 1))
        kept = history.changed_together(commits, {"a.py", "b.py", "c.py"}, kept=1)
        self.assertEqual(
            sorted(kept), [("a.py", "b.py"), ("b.py", "a.py"), ("c.py", "a.py")]
        )

    def test_outside_a_work_tree_there_is_no_history(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertIsNone(history.read_commits(directory))
            output = asyncio.run(ComponentsTool(directory).analyze("repo"))
        self.assertEqual(
            output.metadata.custom_metrics["history"],
            {"pairs": 0, "skipped": "no git history to read"},
        )

    @unittest.skipUnless(READY and shutil.which("git"), "Provision the python extra")
    def test_ties_join_only_files_the_graph_holds(self):
        with tempfile.TemporaryDirectory() as directory:

            def git(*args):
                subprocess.run(
                    [
                        "git",
                        "-C",
                        directory,
                        "-c",
                        "user.name=t",
                        "-c",
                        "user.email=t@example.com",
                        *args,
                    ],
                    check=True,
                    capture_output=True,
                )

            git("init", "-q")
            for step, files in enumerate(
                (["app/a.py", "app/b.py", "notes.md"], ["app/a.py", "app/b.py"])
            ):
                write(directory, {f: f"x = {step}\n" for f in files})
                git("add", "-A")
                git("commit", "-qm", f"step {step}")
            outputs = [
                asyncio.run(
                    TreeSitterTool(directory).analyze("repo", languages={"python"})
                ),
                asyncio.run(ComponentsTool(directory).analyze("repo")),
            ]
            alone, _ = _combine(outputs[1:], "repo", None, WriteCoordinatorConfig())
        combined, _ = _combine(outputs, "repo", "rev", WriteCoordinatorConfig())
        ties = sorted(
            (
                r.source_match["qualified_name"].split("::")[1],
                r.target_match["qualified_name"].split("::")[1],
                r.properties["commits"],
            )
            for r in combined.relationships
            if r.type == "CHANGED_WITH"
        )
        # notes.md has no node: its ties are dropped.
        self.assertEqual(
            ties, [("app/a.py", "app/b.py", 2), ("app/b.py", "app/a.py", 2)]
        )
        self.assertFalse([r for r in alone.relationships if r.type == "CHANGED_WITH"])


DEPENDENCIES = {
    "Cargo.toml": '[workspace]\nmembers = ["a", "b", "c"]\n'
    '[workspace.dependencies]\nb = { path = "b" }\n'
    '[patch.crates-io]\nc = { path = "c" }\n',
    "a/Cargo.toml": '[package]\nname = "a"\n[dependencies]\n'
    'b = { workspace = true }\nc = "1"\nserde = "1"\n'
    '[dev-dependencies]\nown-b = { package = "b", path = "../b" }\n',
    "b/Cargo.toml": '[package]\nname = "b"\n',
    "c/Cargo.toml": '[package]\nname = "c"\n',
    "go/app/go.mod": "module example.com/app\n\nrequire (\n"
    "\texample.com/lib v1.0.0\n\texample.com/other v1.0.0\n)\n\n"
    "replace example.com/lib => ../lib\n",
    "go/lib/go.mod": "module example.com/lib\n",
    "go/other/go.mod": "module example.com/other\n",
    "js/web/package.json": '{"name": "web", "dependencies": '
    '{"ui": "workspace:*", "util": "file:../util", "core": "^1.0.0", '
    '"react": "^18"}}',
    "js/ui/package.json": '{"name": "ui"}',
    "js/util/package.json": '{"name": "util"}',
    "js/core/package.json": '{"name": "core"}',
    "py/app/pyproject.toml": '[project]\nname = "app"\n'
    'dependencies = ["Shared_Lib>=1", "models", "requests"]\n'
    "[tool.uv.sources]\nshared-lib = { workspace = true }\n"
    'models = { path = "../models" }\n',
    "py/shared/pyproject.toml": '[project]\nname = "shared.lib"\n',
    "py/models/pyproject.toml": '[project]\nname = "models"\n',
    "java/api/pom.xml": "<project><groupId>org.acme</groupId>"
    "<artifactId>api</artifactId></project>",
    "java/app/pom.xml": "<project><parent><groupId>org.acme</groupId>"
    "<artifactId>parent</artifactId></parent><artifactId>app</artifactId>"
    "<dependencies><dependency><groupId>org.acme</groupId>"
    "<artifactId>api</artifactId><scope>test</scope></dependency>"
    "<dependency><groupId>other</groupId><artifactId>api</artifactId>"
    "</dependency></dependencies></project>",
}


class DependencyTests(unittest.TestCase):
    def test_code_built_kubernetes_objects_take_no_module_dependencies(self):
        # A Go program that builds Kubernetes objects gives them its go.mod
        # as their manifest and no root; the module's replace directories
        # and requirements are the module's, not theirs.
        from deepthought.analysis.tools.components.dependencies import (
            Dependency,
            resolve_dependencies,
        )
        from deepthought.analysis.tools.components.manifests import Component

        app = Component("go_module", "install/installer/go.mod", "example/installer")
        lib = Component("go_module", "common/go.mod", "example/common")
        objects = [
            Component("k8s_workload", "install/installer/go.mod", "Deployment/server"),
            Component("k8s_service", "install/installer/go.mod", "Service/server"),
        ]
        self.assertIsNone(objects[0].root)
        links, counts = resolve_dependencies(
            [app, lib, *objects],
            [
                Dependency(
                    "install/installer/go.mod",
                    "replace",
                    "example/common",
                    "../../common",
                ),
                Dependency("install/installer/go.mod", "require", "example/common"),
            ],
        )
        self.assertEqual(
            sorted((k.source.name, k.target.name) for k in links),
            [("example/installer", "example/common")] * 2,
        )
        self.assertEqual(counts["external"], 0)

    def test_each_rule_and_external_dependencies(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, DEPENDENCIES)
            output = asyncio.run(ComponentsTool(directory).analyze("repo"))
        edges = sorted(
            (
                r.source_match["qualified_name"].split("::")[1],
                r.target_match["qualified_name"].split("::")[1],
                r.properties["rule_id"],
                r.properties["evidence_type"],
                r.properties["section"],
            )
            for r in output.relationships
            if r.type == "REQUIRES"
        )
        self.assertEqual(
            edges,
            [
                (
                    "a/Cargo.toml",
                    "b/Cargo.toml",
                    "components.cargo-path-dependency",
                    "resolved",
                    "dev-dependencies",
                ),
                (
                    "a/Cargo.toml",
                    "b/Cargo.toml",
                    "components.cargo-workspace-dependency",
                    "resolved",
                    "dependencies",
                ),
                (
                    "a/Cargo.toml",
                    "c/Cargo.toml",
                    "components.cargo-patch-path",
                    "resolved",
                    "dependencies",
                ),
                (
                    "go/app/go.mod",
                    "go/lib/go.mod",
                    "components.go-replace-directory",
                    "resolved",
                    "require",
                ),
                (
                    "go/app/go.mod",
                    "go/other/go.mod",
                    "components.dependency-name",
                    "name_matched",
                    "require",
                ),
                (
                    "java/app/pom.xml",
                    "java/api/pom.xml",
                    "components.dependency-name",
                    "name_matched",
                    "dependencies.test",
                ),
                (
                    "js/web/package.json",
                    "js/core/package.json",
                    "components.dependency-name",
                    "name_matched",
                    "dependencies",
                ),
                (
                    "js/web/package.json",
                    "js/ui/package.json",
                    "components.npm-workspace-protocol",
                    "resolved",
                    "dependencies",
                ),
                (
                    "js/web/package.json",
                    "js/util/package.json",
                    "components.npm-file-dependency",
                    "resolved",
                    "dependencies",
                ),
                (
                    "py/app/pyproject.toml",
                    "py/models/pyproject.toml",
                    "components.python-path-source",
                    "resolved",
                    "project.dependencies",
                ),
                (
                    "py/app/pyproject.toml",
                    "py/shared/pyproject.toml",
                    "components.python-workspace-source",
                    "resolved",
                    "project.dependencies",
                ),
            ],
        )
        counts = output.metadata.custom_metrics["dependency_resolution"]
        # serde, react, requests and other:api are not in the repository.
        self.assertEqual(counts, {"linked": 11, "external": 4, "ambiguous": 0})
        api = next(
            n
            for n in output.nodes
            if n.properties.get("manifest") == "java/app/pom.xml"
        )
        self.assertEqual(api.properties["coordinates"], "org.acme:app")

    def test_paths_outside_the_repository_and_ambiguous_names(self):
        files = {
            "a/package.json": '{"name": "a", "dependencies": '
            '{"x": "file:../../x", "dup": "1"}}',
            "b/package.json": '{"name": "dup"}',
            "c/package.json": '{"name": "dup"}',
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(ComponentsTool(directory).analyze("repo"))
        self.assertFalse([r for r in output.relationships if r.type == "REQUIRES"])
        self.assertEqual(
            output.metadata.custom_metrics["dependency_resolution"],
            {"linked": 0, "external": 1, "ambiguous": 1},
        )


COMPOSE = {
    "compose.yaml": "services:\n"
    "  api:\n    build: ./api\n    depends_on: [db, cache]\n"
    "  worker:\n    build:\n      context: api\n      dockerfile: Worker\n"
    "    depends_on:\n      db:\n        condition: service_healthy\n"
    "  web:\n    image: registry.example:5000/acme/web:1.2\n"
    "  db:\n    image: postgres:16\n"
    "  remote:\n    build: https://github.com/acme/x.git\n"
    "  env:\n    build: ${CONTEXT}\n",
    "api/pyproject.toml": '[project]\nname = "api"\n',
    "api/app.py": "print(1)\n",
    "frontend/package.json": '{"name": "@acme/web"}',
    "ops/docker-compose.prod.yml": "services:\n  api:\n    build: ../api\n",
    "notcompose.yaml": "services: {}\n",
}


# Two Maven services joined by one HTTP contract, plus a client in the
# provider's own package, which consumes nothing.
CONTRACTS = {
    "stats/pom.xml": "<project><artifactId>stats</artifactId></project>",
    "stats/src/main/resources/application.properties": "spring.application.name=stats\n",
    "stats/src/main/java/s/StatsController.java": "package s;\n"
    "import org.springframework.web.bind.annotation.*;\n"
    "@RestController\n"
    '@RequestMapping("/stats")\n'
    "public class StatsController {\n"
    '  @GetMapping("/latest")\n'
    '  public String latest() { return ""; }\n'
    "}\n",
    "stats/src/main/java/s/Self.java": "package s;\n"
    "import org.springframework.web.client.RestTemplate;\n"
    "public class Self {\n"
    "  RestTemplate rest;\n"
    '  public String own() { return rest.getForObject("http://stats/stats/latest", String.class); }\n'
    "}\n",
    "web/pom.xml": "<project><artifactId>web</artifactId></project>",
    "web/src/main/java/w/StatsReader.java": "package w;\n"
    "import org.springframework.web.client.RestTemplate;\n"
    "public class StatsReader {\n"
    "  RestTemplate rest;\n"
    '  public String read() { return rest.getForObject("http://stats/stats/latest", String.class); }\n'
    '  public String again() { return rest.getForObject("http://stats/stats/latest", String.class); }\n'
    "}\n",
}
JAVA = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_java"
)


async def contract_outputs(directory, repo):
    from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

    write(directory, CONTRACTS)
    return [
        await TreeSitterTool(directory).analyze(repo, languages={"java"}),
        await ComponentsTool(directory).analyze(repo),
        await ServiceContractTool(Path(directory)).analyze(repo),
    ]


@unittest.skipUnless(JAVA, "Provision the java grammar")
class ConsumerTests(unittest.TestCase):
    def test_packages_joined_by_a_route(self):
        with tempfile.TemporaryDirectory() as directory:
            outputs = asyncio.run(contract_outputs(directory, "repo"))
        combined, _ = _combine(outputs, "repo", "rev", WriteCoordinatorConfig())
        consumes = [r for r in combined.relationships if r.type == "USES_CONTRACT_OF"]
        # Two requests from web to one route make one edge; the request from
        # inside stats makes none.
        self.assertEqual(
            [
                (
                    r.source_match["qualified_name"],
                    r.target_match["qualified_name"],
                    r.properties["contract"].split("::")[1],
                    r.properties["rule_id"],
                    r.properties["evidence_type"],
                )
                for r in consumes
            ],
            [
                (
                    "repo::web/pom.xml::maven_module::component",
                    "repo::stats/pom.xml::maven_module::component",
                    "stats/src/main/java/s/StatsController.java",
                    "components.contract-consumer",
                    "pattern_matched",
                )
            ],
        )
        self.assertEqual(
            combined.metadata.custom_metrics["component_contracts"],
            {"contract_links": 1},
        )
        # Without the components tool there is nothing to join.
        alone, _ = _combine(
            [outputs[0], outputs[2]], "repo", "rev", WriteCoordinatorConfig()
        )
        self.assertFalse(
            [r for r in alone.relationships if r.type == "USES_CONTRACT_OF"]
        )


SHARED_ENV = {
    "compose.yaml": "services:\n"
    "  api:\n    build: ./api\n    env_file: .env\n"
    "  worker:\n    build: ./worker\n    env_file: .env\n"
    "  db:\n    image: postgres:16\n    env_file: .env\n"
    "    environment:\n      REPLICA_OF: http://api:8000\n",
    ".env": "DB_HOST=db:5432\nAPI_URL=http://api:8000\n",
    "api/requirements.txt": "flask\n",
    "api/main.py": "import os\n\nHOST = os.environ['DB_HOST']\n",
    "worker/requirements.txt": "requests\n",
    "worker/run.py": "import os\n\nURL = os.getenv('API_URL')\n",
}


class SharedSettingTests(unittest.TestCase):
    @needs_deploy_tools
    def test_a_shared_env_file_links_only_the_units_reading_it(self):
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        with tempfile.TemporaryDirectory() as directory:
            write(directory, SHARED_ENV)
            outputs = [
                asyncio.run(ComponentsTool(directory).analyze("repo")),
                asyncio.run(ServiceContractTool(Path(directory)).analyze("repo")),
            ]

        def links(output, kind):
            return sorted(
                (
                    r.source_match["qualified_name"].split("::")[-2],
                    r.target_match["qualified_name"].split("::")[-2],
                )
                for r in output.relationships
                if r.type == kind
            )

        # Every service loading .env is given both addresses (none its own).
        self.assertEqual(
            links(outputs[0], "CONNECTS_TO"),
            [
                ("api", "db"),
                ("db", "api"),
                ("db", "api"),
                ("worker", "api"),
                ("worker", "db"),
            ],
        )
        combined, _ = _combine(outputs, "repo", "rev", WriteCoordinatorConfig())
        # Only the services whose code reads a variable connect through it;
        # the db's own environment entry is its alone and stays.
        self.assertEqual(
            links(combined, "CONNECTS_TO"),
            [("api", "db"), ("db", "api"), ("worker", "api")],
        )
        # The variables still name their services.
        self.assertEqual(
            sorted(
                {
                    (
                        r.source_match["qualified_name"].split("::")[-1],
                        r.target_match["qualified_name"].split("::")[-2],
                    )
                    for r in combined.relationships
                    if r.type == "NAMES_SERVICE"
                }
            ),
            [("API_URL", "api"), ("DB_HOST", "db"), ("REPLICA_OF", "api")],
        )
        # Without the code's reads, nothing is left out.
        alone, _ = _combine(outputs[:1], "repo", "rev", WriteCoordinatorConfig())
        self.assertEqual(len(links(alone, "CONNECTS_TO")), 5)


SHARED_CLIENTS = {
    "compose.yaml": "services:\n"
    "  orders:\n    build: ./services/orders\n    env_file: .env\n"
    "  billing:\n    image: nginx\n    env_file: .env\n"
    "  stock:\n    image: nginx\n    env_file: .env\n",
    ".env": "BILLING_ADDR=billing:80\nSTOCK_ADDR=stock:80\n",
    "go.work": "go 1.22\n\nuse (\n\t./common\n\t./services/orders\n)\n",
    "common/go.mod": "module example.com/common\n\ngo 1.22\n",
    "common/clients/clients.go": 'package clients\n\nimport "os"\n\n'
    'func Billing() string { return os.Getenv("BILLING_ADDR") }\n\n'
    'func Stock() string { return os.Getenv("STOCK_ADDR") }\n',
    "services/orders/go.mod": "module example.com/orders\n\ngo 1.22\n\n"
    "require example.com/common v0.0.0\n\n"
    "replace example.com/common => ../../common\n",
    "services/orders/main.go": "package main\n\n"
    'import "example.com/common/clients"\n\n'
    "func main() { println(clients.Billing()) }\n",
}


class SharedClientTests(unittest.TestCase):
    @unittest.skipUnless(
        importlib.util.find_spec("tree_sitter_go") and shutil.which("go"),
        "Install the go grammar and Go",
    )
    @needs_deploy_tools
    def test_a_shared_client_package_counts_only_the_clients_a_unit_calls(self):
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        with tempfile.TemporaryDirectory() as directory:
            write(directory, SHARED_CLIENTS)
            outputs = [
                asyncio.run(TreeSitterTool(directory).analyze("repo")),
                asyncio.run(ComponentsTool(directory).analyze("repo")),
                asyncio.run(ServiceContractTool(Path(directory)).analyze("repo")),
            ]
        combined, _ = _combine(outputs, "repo", "rev", WriteCoordinatorConfig())
        # The client package reads both addresses; orders calls only the
        # billing client, and the images run no code of the repository.
        self.assertEqual(
            sorted(
                (
                    r.source_match["qualified_name"].split("::")[-2],
                    r.target_match["qualified_name"].split("::")[-2],
                )
                for r in combined.relationships
                if r.type == "CONNECTS_TO"
            ),
            [("orders", "billing")],
        )


class MessagingContractTests(unittest.TestCase):
    def test_consumers_use_the_publishers_package(self):
        from deepthought.analysis.tools.components.tool import bind_contract_users
        from deepthought.core.tools.contracts import NodeData, RelationshipData

        def package(root):
            manifest = root + "/go.mod"
            return NodeData(
                ["Component"],
                {
                    "qualified_name": "r::%s::go_module::component" % manifest,
                    "repo_url": "r",
                    "kind": "go_module",
                    "manifest": manifest,
                    "name": root,
                },
            )

        def symbol(name, path):
            return NodeData(
                ["Function", "Symbol"],
                {"qualified_name": "r::" + name, "repo_url": "r", "file_path": path},
            )

        def edge(kind, source):
            return RelationshipData(
                kind,
                ["Symbol"],
                {"qualified_name": "r::" + source, "repo_url": "r"},
                ["MessageDestination", "Contract"],
                {"qualified_name": "r::orders-topic", "repo_url": "r"},
                # Any registered rule; the binding reads only the edge type.
                {
                    "evidence_type": "pattern_matched",
                    "rule_id": "service-contracts.http-path",
                },
            )

        nodes = [
            package("orders"),
            package("billing"),
            package("audit"),
            symbol("publish", "orders/send.go"),
            symbol("bill", "billing/recv.go"),
            symbol("log", "audit/recv.go"),
            symbol("self", "orders/recv.go"),
        ]
        relationships = [
            edge("PUBLISHES", "publish"),
            edge("CONSUMES", "bill"),
            edge("CONSUMES", "log"),
            edge("CONSUMES", "self"),
        ]
        edges, counts = bind_contract_users(nodes, relationships, "r")
        self.assertEqual(
            [
                (r.source_match["qualified_name"], r.target_match["qualified_name"])
                for r in edges
            ],
            [
                (
                    "r::audit/go.mod::go_module::component",
                    "r::orders/go.mod::go_module::component",
                ),
                (
                    "r::billing/go.mod::go_module::component",
                    "r::orders/go.mod::go_module::component",
                ),
            ],
        )
        self.assertEqual(counts, {"contract_links": 2})

    def test_code_in_no_package_counts_in_its_build_context_units(self):
        from deepthought.analysis.tools.components.tool import bind_contract_users
        from deepthought.core.tools.contracts import NodeData, RelationshipData

        def component(kind, manifest, name, root=None):
            properties = {
                "qualified_name": "r::%s::%s::%s::component" % (manifest, kind, name),
                "repo_url": "r",
                "kind": kind,
                "manifest": manifest,
                "name": name,
            }
            if root is not None:
                properties["root"] = root
            return NodeData(["Component"], properties)

        def symbol(name, path):
            return NodeData(
                ["Function", "Symbol"],
                {"qualified_name": "r::" + name, "repo_url": "r", "file_path": path},
            )

        def edge(kind, source, contract):
            return RelationshipData(
                kind,
                ["Symbol"],
                {"qualified_name": "r::" + source, "repo_url": "r"},
                ["GrpcMethod", "Contract"],
                {"qualified_name": "r::" + contract, "repo_url": "r"},
                {
                    "evidence_type": "pattern_matched",
                    "rule_id": "service-contracts.grpc-stub-call",
                },
            )

        nodes = [
            component("go_module", "checkout/go.mod", "checkout"),
            # The email service has no package manifest; two manifests
            # deploy its build context, and one workload builds nothing here.
            component("k8s_workload", "k8s/email.yaml", "Deployment/email", "email"),
            component(
                "k8s_workload", "kustomize/email.yaml", "Deployment/email", "email"
            ),
            component("k8s_workload", "k8s/redis.yaml", "Deployment/redis"),
            component("compose_service", "compose.yaml", "recs", "recs"),
            symbol("send", "email/server.py"),
            symbol("self", "email/client.py"),
            symbol("order", "checkout/main.go"),
            symbol("recommend", "recs/server.py"),
        ]
        relationships = [
            edge("HANDLES", "send", "Email/Send"),
            edge("REQUESTS", "order", "Email/Send"),
            edge("REQUESTS", "self", "Email/Send"),
            edge("REQUESTS", "recommend", "Email/Send"),
        ]
        edges, counts = bind_contract_users(nodes, relationships, "r")
        self.assertEqual(
            [
                (
                    r.source_match["qualified_name"].split("::")[1],
                    r.target_match["qualified_name"].split("::")[1],
                    r.properties["rule_id"],
                )
                for r in edges
            ],
            [
                (
                    "checkout/go.mod",
                    "k8s/email.yaml",
                    "components.contract-consumer-build-context",
                ),
                (
                    "checkout/go.mod",
                    "kustomize/email.yaml",
                    "components.contract-consumer-build-context",
                ),
                (
                    "compose.yaml",
                    "k8s/email.yaml",
                    "components.contract-consumer-build-context",
                ),
                (
                    "compose.yaml",
                    "kustomize/email.yaml",
                    "components.contract-consumer-build-context",
                ),
            ],
        )
        self.assertEqual(counts, {"contract_links": 4})


@unittest.skipUnless(YAML, "Provision PyYAML")
class ComposeTests(unittest.TestCase):
    def analyze(self, files):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            return asyncio.run(ComponentsTool(directory).analyze("repo"))

    @needs_deploy_tools
    def test_services_contexts_and_images(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, COMPOSE)
            declared, errors = compose_declarations(deploy_facts.collect(directory))
        self.assertEqual(errors, {})
        found, _ = declared["compose.yaml"]
        self.assertEqual(
            [(c.name, c.context, c.image) for c in found],
            [
                ("api", "api", None),
                ("db", None, "postgres:16"),
                ("env", None, None),
                ("remote", None, None),
                ("web", None, "registry.example:5000/acme/web:1.2"),
                ("worker", "api", None),
            ],
        )

    @needs_deploy_tools
    def test_edges(self):
        output = self.analyze(COMPOSE)
        edges = sorted(
            (
                r.type,
                "::".join(r.source_match["qualified_name"].split("::")[1:-1]),
                "::".join(r.target_match["qualified_name"].split("::")[1:-1]),
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type in {"REQUIRES", "DEPLOYS"}
        )
        self.assertEqual(
            edges,
            [
                (
                    "DEPLOYS",
                    "compose.yaml::compose_service::api",
                    "api/pyproject.toml::python_project",
                    "components.compose-build-context",
                ),
                (
                    "DEPLOYS",
                    "compose.yaml::compose_service::worker",
                    "api/pyproject.toml::python_project",
                    "components.compose-build-context",
                ),
                (
                    "DEPLOYS",
                    "ops/docker-compose.prod.yml::compose_service::api",
                    "api/pyproject.toml::python_project",
                    "components.compose-build-context",
                ),
                (
                    "REQUIRES",
                    "compose.yaml::compose_service::api",
                    "compose.yaml::compose_service::db",
                    "components.compose-depends-on",
                ),
                (
                    "REQUIRES",
                    "compose.yaml::compose_service::worker",
                    "compose.yaml::compose_service::db",
                    "components.compose-depends-on",
                ),
            ],
        )
        # depends_on naming no service of the file is external.
        self.assertEqual(
            output.metadata.custom_metrics["dependency_resolution"]["external"], 1
        )
        # Files under a build context belong to every service built from it.
        part_of = sorted(
            r.target_match["qualified_name"].split("::")[-2]
            for r in output.relationships
            if r.type == "PART_OF"
            and r.source_match["qualified_name"] == "repo::api/pyproject.toml::file"
        )
        self.assertEqual(part_of, ["api", "api", "python_project", "worker"])

    @needs_deploy_tools
    def test_a_root_context_deploys_the_packages_its_dockerfile_copies(self):
        files = {
            "compose.yaml": "services:\n"
            "  backend:\n    build:\n      context: .\n"
            "      dockerfile: backend/Dockerfile\n"
            "  whole:\n    build:\n      context: .\n"
            "      dockerfile: whole.Dockerfile\n"
            "  payment:\n    build:\n      context: .\n"
            "      dockerfile: payment/Dockerfile\n"
            "  billing:\n    build:\n      context: .\n"
            "      dockerfile: billing/Dockerfile\n"
            "  accounting:\n    build:\n      context: .\n"
            "      dockerfile: accounting/Dockerfile\n"
            "  tools:\n    build:\n      context: .\n"
            "      dockerfile: tools.Dockerfile\n",
            # A folder of the context holding no code (shared schemas) is
            # not the context's package; one holding code is.
            "pb/demo.proto": 'syntax = "proto3";\n',
            "accounting/Dockerfile": "FROM mcr.microsoft.com/dotnet/sdk:8.0\n"
            'COPY ["/pb/", "/pb/"]\n',
            "scripts/run.js": "console.log(1)\n",
            "tools.Dockerfile": "FROM node:20\nCOPY scripts /app/scripts\n",
            # A shared file no package holds names none; an image of only
            # such files (a language no component reads) deploys none.
            "payment/package.json": '{"name": "payment"}',
            "payment/Dockerfile": "FROM node:20\n"
            "COPY ./proto/demo.proto demo.proto\n"
            "COPY ./payment/index.js index.js\n",
            "billing/Dockerfile": "FROM eclipse-temurin:21\nCOPY ./billing/src /src\n",
            "package.json": '{"name": "tooling"}',
            "backend/pyproject.toml": '[project]\nname = "backend"\n',
            "backend/app/main.py": "print(1)\n",
            # The final stage copies from a build stage, which copies the
            # package's sources from the context.
            "backend/Dockerfile": "FROM python:3.12 AS build\n"
            "COPY ./backend/pyproject.toml ./backend/app /src/\n"
            "FROM python:3.12-slim\n"
            "COPY --from=build /src /app\n"
            "COPY backend/scripts/start.sh /start.sh\n",
            "whole.Dockerfile": "FROM node:20\nCOPY . /app\n",
        }
        output = self.analyze(files)
        edges = sorted(
            (
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].split("::")[1],
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type == "DEPLOYS"
        )
        self.assertEqual(
            edges,
            [
                (
                    "backend",
                    "backend/pyproject.toml",
                    "components.compose-dockerfile-copies",
                ),
                (
                    "payment",
                    "payment/package.json",
                    "components.compose-dockerfile-copies",
                ),
                ("tools", "package.json", "components.compose-build-context"),
                ("whole", "package.json", "components.compose-build-context"),
            ],
        )
        # A unit keeps the Dockerfile it builds from, beside its context.
        built = {
            n.properties["display_name"]: n.properties.get("dockerfile")
            for n in output.nodes
            if n.properties.get("kind") == "compose_service"
        }
        self.assertEqual(built["billing"], "billing/Dockerfile")

    @needs_deploy_tools
    def test_a_service_running_mounted_code_deploys_its_package(self):
        files = {
            "compose.yaml": "services:\n"
            # A toolchain image running the repository from a mount, through
            # the script's own variable.
            "  api:\n    image: golang:1.23\n    working_dir: /app\n"
            "    volumes: ['.:/app']\n"
            "    command: >\n"
            '      sh -c "CMD=./cmd/api; exec go run \\"$$CMD\\" serve"\n'
            "  web:\n    image: node:20\n    working_dir: /src/web\n"
            "    volumes: ['./web:/src/web']\n"
            '    command: sh -c "npm ci && npm run dev"\n'
            "  worker:\n    image: python:3.12\n    volumes: ['./jobs:/jobs']\n"
            "    command: [python, -m, jobs.run]\n"
            "    working_dir: /\n"
            # A script, and code no mount holds, run no package.
            "  setup:\n    image: alpine\n    volumes: ['./scripts:/scripts']\n"
            "    command: [sh, /scripts/setup.sh]\n"
            "  other:\n    image: golang:1.23\n    working_dir: /app\n"
            "    command: go run ./cmd/api\n",
            "go.mod": "module example.com/x\n",
            "package.json": '{"name": "tools"}',
            "cmd/api/main.go": "package main\n",
            "web/package.json": '{"name": "web"}',
            "jobs/pyproject.toml": '[project]\nname = "jobs"\n',
            "jobs/run.py": "print(1)\n",
            "scripts/setup.sh": "true\n",
        }
        output = self.analyze(files)
        edges = sorted(
            (
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].split("::")[1],
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type == "DEPLOYS"
        )
        self.assertEqual(
            edges,
            [
                ("api", "go.mod", "components.compose-mounted-run"),
                ("web", "web/package.json", "components.compose-mounted-run"),
                ("worker", "jobs/pyproject.toml", "components.compose-mounted-run"),
            ],
        )

    @needs_deploy_tools
    def test_an_image_running_the_mounted_directory_its_service_names(self):
        # One image for every service: its entrypoint script starts a file
        # watcher whose configuration runs a start script, which runs the
        # mounted directory the service's environment names.
        files = {
            "compose.yaml": "services:\n"
            "  orders:\n    build: docker/app\n    working_dir: /src\n"
            "    volumes: ['./services:/src']\n"
            "    environment:\n      SERVICE: orders\n"
            "  billing:\n    build: docker/app\n    working_dir: /src\n"
            "    volumes: ['./services:/src']\n"
            "    environment:\n      SERVICE: billing\n"
            # A service whose variable is not set runs none.
            "  unknown:\n    build: docker/app\n    working_dir: /src\n"
            "    volumes: ['./services:/src']\n",
            "docker/app/Dockerfile": "FROM golang:1.23\nCOPY watch.conf /etc/\n"
            "COPY start.sh entrypoint.sh /\n"
            'ENTRYPOINT ["/entrypoint.sh"]\n',
            "docker/app/entrypoint.sh": "#!/bin/sh\nwatcher -c /etc/watch.conf\n",
            "docker/app/watch.conf": "-r '\\.go$' -s sh /start.sh\n",
            "docker/app/start.sh": "#!/bin/sh\ncd $SERVICE && go run .\n",
            "services/orders/go.mod": "module example.com/orders\n",
            "services/orders/main.go": "package main\n",
            "services/billing/go.mod": "module example.com/billing\n",
            "services/billing/main.go": "package main\n",
        }
        output = self.analyze(files)
        edges = sorted(
            (
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].split("::")[1],
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type == "DEPLOYS"
        )
        self.assertEqual(
            edges,
            [
                (
                    "billing",
                    "services/billing/go.mod",
                    "components.compose-mounted-run",
                ),
                ("orders", "services/orders/go.mod", "components.compose-mounted-run"),
            ],
        )

    @needs_deploy_tools
    def test_invalid_compose_file(self):
        output = self.analyze({"compose.yaml": "services: [\n"})
        self.assertEqual(output.metadata.custom_metrics["analysis_status"], "partial")

    @needs_deploy_tools
    def test_a_compose_file_declaring_no_services_is_valid(self):
        # An extension point kept empty on purpose, and one of networks only.
        output = self.analyze(
            {
                "compose.yaml": "services:\n  api:\n    image: api\n",
                "compose.extras.yaml": "# Add services here; loaded last.\n",
                "docker-compose.net.yml": "networks:\n  shared: {}\n",
            }
        )
        self.assertEqual(output.metadata.custom_metrics["analysis_status"], "succeeded")


RENDERED = {
    "api/go.mod": "module example.com/api\n",
    "skaffold.yaml": "apiVersion: skaffold/v4beta6\nkind: Config\n"
    "build:\n  artifacts:\n  - image: api\n    context: api\n",
    "chart/Chart.yaml": "apiVersion: v2\nname: shop\nversion: 1.0.0\n",
    "chart/values.yaml": "image: api\n",
    "chart/templates/api.yaml": "apiVersion: apps/v1\nkind: Deployment\n"
    "metadata: {name: '{{ .Release.Name }}-api'}\n"
    "spec:\n  template:\n    metadata: {labels: {app: api}}\n"
    "    spec:\n      containers: [{name: api, image: '{{ .Values.image }}'}]\n"
    "---\napiVersion: v1\nkind: Service\nmetadata: {name: api}\n"
    "spec: {selector: {app: api}}\n",
    "k8s/kustomization.yaml": "resources: [api.yaml]\nnamePrefix: prod-\n",
    "k8s/api.yaml": "apiVersion: apps/v1\nkind: Deployment\nmetadata: {name: api}\n"
    "spec:\n  template:\n    spec:\n      containers: [{name: api, image: api}]\n",
    # Next to the kustomization but not listed: applied on its own.
    "k8s/job.yaml": "apiVersion: batch/v1\nkind: Job\nmetadata: {name: migrate}\n"
    "spec:\n  template:\n    spec:\n      containers: [{name: m, image: api}]\n",
    "broken/Chart.yaml": "apiVersion: v2\nname: broken\nversion: 1.0.0\n"
    "dependencies:\n  - {name: redis, version: 1.0.0, repository: https://x.example}\n",
    "compose.yaml": "services:\n  api:\n    image: ${REGISTRY}/api:${TAG}\n",
    "compose.override.yaml": "services:\n  api:\n    build: ./api\n",
    ".env": "REGISTRY=registry.example\n",
}


@needs_deploy_tools
@unittest.skipUnless(YAML, "Provision PyYAML")
class RenderedDeploymentTests(unittest.TestCase):
    def test_charts_kustomizations_and_override_files(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, RENDERED)
            scan = scan_components(directory)
        self.assertEqual(
            sorted(
                (c.kind, c.manifest, c.name, c.context, c.image, c.images)
                for c in scan.components
                if c.kind in ("compose_service", "k8s_workload", "k8s_service")
            ),
            [
                # The override file's build is the project's; the image is
                # interpolated from .env, the unset tag unknown.
                (
                    "compose_service",
                    "compose.yaml",
                    "api",
                    "api",
                    "registry.example/api:{?}",
                    (),
                ),
                (
                    "k8s_service",
                    "chart/Chart.yaml",
                    "Service/api",
                    None,
                    None,
                    (),
                ),
                (
                    "k8s_workload",
                    "chart/Chart.yaml",
                    "Deployment/release-name-api",
                    "api",
                    None,
                    ("api",),
                ),
                (
                    "k8s_workload",
                    "k8s/job.yaml",
                    "Job/migrate",
                    "api",
                    None,
                    ("api",),
                ),
                (
                    "k8s_workload",
                    "k8s/kustomization.yaml",
                    "Deployment/prod-api",
                    "api",
                    None,
                    ("api",),
                ),
            ],
        )
        manifests = [path for path, _ in scan.manifests]
        self.assertNotIn("k8s/api.yaml", manifests)
        self.assertNotIn("compose.override.yaml", [c.manifest for c in scan.components])
        self.assertEqual(
            [(path, message.split(":")[0]) for path, message in scan.diagnostics],
            [("broken/Chart.yaml", "helm could not render it")],
        )


KUBERNETES = {
    "src/api/go.mod": "module example.com/shop/api\n",
    "src/api/main.go": "package main\n",
    "src/web/package.json": '{"name": "web"}',
    "skaffold.yaml": "apiVersion: skaffold/v4beta6\nkind: Config\n"
    "build:\n  artifacts:\n  - image: api\n    context: src/api\n",
    "deploy/app.yaml": "apiVersion: apps/v1\nkind: Deployment\n"
    "metadata: {name: api, namespace: shop}\n"
    "spec:\n  template:\n    metadata:\n      labels: {app: api, tier: be}\n"
    "    spec:\n      containers:\n      - {name: server, image: api}\n"
    "---\napiVersion: v1\nkind: Service\n"
    "metadata: {name: api, namespace: shop}\nspec:\n  selector: {app: api}\n"
    "---\napiVersion: v1\nkind: Service\n"
    "metadata: {name: other-namespace}\nspec:\n  selector: {app: api}\n"
    "---\napiVersion: v1\nkind: Service\n"
    "metadata: {name: headless, namespace: shop}\nspec: {}\n",
    "deploy/web.yaml": "apiVersion: v1\nkind: List\nitems:\n"
    "- apiVersion: batch/v1\n  kind: CronJob\n"
    "  metadata: {name: web-job, namespace: shop}\n"
    "  spec:\n    jobTemplate:\n      spec:\n        template:\n"
    "          metadata: {labels: {app: web}}\n"
    "          spec: {containers: [{name: c, image: 'gcr.io/x/web:1'}]}\n",
    "elsewhere/svc.yaml": "apiVersion: v1\nkind: Service\n"
    "metadata: {name: api, namespace: shop}\nspec:\n  selector: {app: api}\n",
    "chart/templates/deploy.yaml": "apiVersion: apps/v1\nkind: Deployment\n"
    "metadata:\n  name: {{ .Release.Name }}\n",
    "ci.yml": "on: push\njobs: {}\n",
}


@unittest.skipUnless(YAML, "Provision PyYAML")
class KubernetesTests(unittest.TestCase):
    def test_objects_selectors_and_skaffold_contexts(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, KUBERNETES)
            output = asyncio.run(ComponentsTool(directory).analyze("repo"))
        self.assertEqual(output.metadata.custom_metrics["analysis_status"], "succeeded")
        units = {
            n.properties["name"]: n.properties
            for n in output.nodes
            if n.properties.get("kind") in {"k8s_workload", "k8s_service"}
        }
        self.assertEqual(
            sorted(units),
            [
                "CronJob/shop/web-job",
                "Deployment/shop/api",
                "Service/other-namespace",
                "Service/shop/api",
                "Service/shop/headless",
            ],
        )
        api = units["Deployment/shop/api"]
        self.assertEqual(api["root"], "src/api")
        self.assertEqual(api["labels"], ["app=api", "tier=be"])
        self.assertEqual(api["images"], ["api"])
        self.assertNotIn("root", units["CronJob/shop/web-job"])
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].split("::")[-2],
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type in {"SELECTS", "DEPLOYS"}
        )
        self.assertEqual(
            edges,
            [
                (
                    "DEPLOYS",
                    "Deployment/shop/api",
                    "go_module",
                    "components.k8s-skaffold-context",
                ),
                (
                    "SELECTS",
                    "Service/shop/api",
                    "Deployment/shop/api",
                    "components.k8s-service-selector",
                ),
            ],
        )
        part_of = sorted(
            r.target_match["qualified_name"].split("::")[-2]
            for r in output.relationships
            if r.type == "PART_OF"
            and r.source_match["qualified_name"] == "repo::src/api/go.mod::file"
        )
        self.assertEqual(part_of, ["Deployment/shop/api", "go_module"])


@unittest.skipUnless(
    READY and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j and the python extra",
)
class ComponentQueryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from deepthought.query.service import GraphQueryService
        from deepthought.storage.graph import Neo4jConnectionManager, setup_schema
        from deepthought.analysis.engine.write_coordinator import WriteCoordinator

        self.manager = Neo4jConnectionManager(
            os.environ["DEEPTHOUGHT_NEO4J_URI"],
            os.environ.get("DEEPTHOUGHT_NEO4J_USER", "neo4j"),
            os.environ["DEEPTHOUGHT_NEO4J_PASSWORD"],
            database=os.environ.get("DEEPTHOUGHT_NEO4J_DATABASE", "neo4j"),
        )
        await self.manager.connect()
        self.addAsyncCleanup(self.manager.close)
        await setup_schema(self.manager.driver, database=self.manager.database)
        self.repo = "components-" + uuid4().hex
        self.addAsyncCleanup(self.remove)
        self.service = GraphQueryService(
            self.manager.driver, database=self.manager.database
        )
        with tempfile.TemporaryDirectory() as directory:
            write(directory, WORKSPACE)
            outputs = [
                await TreeSitterTool(directory).analyze(
                    self.repo, languages={"python", "typescript", "go"}
                ),
                await ComponentsTool(directory).analyze(self.repo),
            ]
        self.snapshot = "rev-" + uuid4().hex
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs(outputs, self.repo, snapshot_id=self.snapshot)
        self.assertTrue(written.success, written.errors)

    async def remove(self):
        async with self.manager.driver.session(
            database=self.manager.database
        ) as session:
            await (
                await session.run(
                    "MATCH (n {repo_url:$repo}) DETACH DELETE n", repo=self.repo
                )
            ).consume()

    async def test_list_components_with_file_counts(self):
        listed = await self.service.list_components(
            self.repo, snapshot_id=self.snapshot, limit=50
        )
        rows = [
            (
                item["element"]["properties"]["kind"],
                item["element"]["properties"]["root"],
                item["files"],
            )
            for item in listed["items"]
        ]
        self.assertEqual(
            rows,
            [
                ("python_project", "", 12),
                ("cargo_package", "crates/core", 1),
                ("maven_module", "java", 1),
                ("go_module", "svc", 2),
                ("node_package", "web", 2),
                ("node_package", "web/nested", 2),
            ],
        )
        go = await self.service.list_components(
            self.repo, snapshot_id=self.snapshot, kind="go_module"
        )
        self.assertEqual(
            [item["element"]["properties"]["name"] for item in go["items"]],
            ["example.com/svc"],
        )

    async def test_file_components_and_component_files(self):
        found = await self.service.get_file_components(
            "web/nested/a.ts", self.repo, snapshot_id=self.snapshot
        )
        self.assertEqual(
            sorted(item["element"]["properties"]["root"] for item in found["items"]),
            ["", "web/nested"],
        )
        for item in found["items"]:
            self.assertEqual(
                item["relationship"]["properties"]["rule_id"], "components.nearest-root"
            )
        web = "%s::web/package.json::node_package::component" % self.repo
        first = await self.service.get_component_files(
            web, self.repo, snapshot_id=self.snapshot, limit=1
        )
        self.assertEqual([i["path"] for i in first["items"]], ["web/package.json"])
        rest = await self.service.get_component_files(
            web,
            self.repo,
            snapshot_id=self.snapshot,
            after_path=first["next_after_path"],
        )
        self.assertEqual([i["path"] for i in rest["items"]], ["web/src/index.ts"])

    async def test_dependencies_and_component_impact(self):
        from deepthought.analysis.engine.write_coordinator import WriteCoordinator

        repo = self.repo + "-deps"
        self.addAsyncCleanup(self.remove_repo, repo)
        with tempfile.TemporaryDirectory() as directory:
            write(directory, DEPENDENCIES)
            output = await ComponentsTool(directory).analyze(repo)
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_tool_output("components", output, repo)
        self.assertTrue(written.success, written.errors)
        snapshot = output.metadata.custom_metrics["snapshot_id"]
        b = repo + "::b/Cargo.toml::cargo_package::component"
        required_by = await self.service.get_component_dependencies(
            b, repo, snapshot_id=snapshot, incoming=True
        )
        self.assertEqual(
            [
                (
                    i["element"]["properties"]["manifest"],
                    i["relationship"]["properties"]["rule_id"],
                )
                for i in required_by["items"]
            ],
            # Ordered by section: dependencies, then dev-dependencies.
            [
                ("a/Cargo.toml", "components.cargo-workspace-dependency"),
                ("a/Cargo.toml", "components.cargo-path-dependency"),
            ],
        )
        core = repo + "::js/core/package.json::node_package::component"
        impact = await self.service.get_component_impact(
            core, repo, snapshot_id=snapshot
        )
        self.assertEqual(
            [
                (i["element"]["display_name"], i["evidence_type"])
                for i in impact["items"]
            ],
            [("web", "name_matched")],
        )
        strict = await self.service.get_component_impact(
            core, repo, snapshot_id=snapshot, evidence_types=["resolved"]
        )
        self.assertEqual(strict["items"], [])

    @unittest.skipUnless(JAVA, "Provision the java grammar")
    async def test_component_impact_crosses_http_contracts(self):
        from deepthought.analysis.engine.write_coordinator import WriteCoordinator

        repo = self.repo + "-contracts"
        self.addAsyncCleanup(self.remove_repo, repo)
        with tempfile.TemporaryDirectory() as directory:
            outputs = await contract_outputs(directory, repo)
        snapshot = "rev-" + uuid4().hex
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs(outputs, repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        impact = await self.service.get_component_impact(
            repo + "::stats/pom.xml::maven_module::component",
            repo,
            snapshot_id=snapshot,
        )
        self.assertEqual(
            [
                (
                    i["element"]["display_name"],
                    i["depth"],
                    i["evidence_type"],
                    [e["type"] for e in i["edges"]],
                    [e["rule_id"] for e in i["edges"]],
                )
                for i in impact["items"]
            ],
            [
                (
                    "web",
                    1,
                    "pattern_matched",
                    ["USES_CONTRACT_OF"],
                    ["components.contract-consumer"],
                )
            ],
        )

    @unittest.skipUnless(YAML, "Provision PyYAML")
    async def test_component_impact_reaches_deployments(self):
        from deepthought.analysis.engine.write_coordinator import WriteCoordinator

        found = {}
        for name, files in (("k8s", KUBERNETES), ("compose", COMPOSE)):
            repo = "%s-%s" % (self.repo, name)
            self.addAsyncCleanup(self.remove_repo, repo)
            with tempfile.TemporaryDirectory() as directory:
                write(directory, files)
                output = await ComponentsTool(directory).analyze(repo)
            written = await WriteCoordinator(
                self.manager.driver, database=self.manager.database
            ).write_tool_output("components", output, repo)
            self.assertTrue(written.success, written.errors)
            found[name] = (repo, output.metadata.custom_metrics["snapshot_id"])

        async def impact(name, component):
            repo, snapshot = found[name]
            response = await self.service.get_component_impact(
                "%s::%s" % (repo, component), repo, snapshot_id=snapshot
            )
            return [
                (
                    i["element"]["qualified_name"].split("::", 1)[1],
                    i["depth"],
                    i["evidence_type"],
                    [e["type"] for e in i["edges"]],
                )
                for i in response["items"]
            ]

        # A package reaches the workload that runs it and the Service in
        # front of that workload.
        self.assertEqual(
            await impact("k8s", "src/api/go.mod::go_module::component"),
            [
                (
                    "deploy/app.yaml::k8s_workload::Deployment/shop/api::component",
                    1,
                    "resolved",
                    ["DEPLOYS"],
                ),
                (
                    "deploy/app.yaml::k8s_service::Service/shop/api::component",
                    2,
                    "resolved",
                    ["SELECTS", "DEPLOYS"],
                ),
            ],
        )
        self.assertEqual(
            await impact("compose", "api/pyproject.toml::python_project::component"),
            [
                (
                    "compose.yaml::compose_service::api::component",
                    1,
                    "resolved",
                    ["DEPLOYS"],
                ),
                (
                    "compose.yaml::compose_service::worker::component",
                    1,
                    "resolved",
                    ["DEPLOYS"],
                ),
                (
                    "ops/docker-compose.prod.yml::compose_service::api::component",
                    1,
                    "resolved",
                    ["DEPLOYS"],
                ),
            ],
        )
        self.assertEqual(
            await impact("compose", "compose.yaml::compose_service::db::component"),
            [
                (
                    "compose.yaml::compose_service::api::component",
                    1,
                    "resolved",
                    ["REQUIRES"],
                ),
                (
                    "compose.yaml::compose_service::worker::component",
                    1,
                    "resolved",
                    ["REQUIRES"],
                ),
            ],
        )

    async def remove_repo(self, repo):
        async with self.manager.driver.session(
            database=self.manager.database
        ) as session:
            await (
                await session.run(
                    "MATCH (n {repo_url:$repo}) DETACH DELETE n", repo=repo
                )
            ).consume()


if __name__ == "__main__":
    unittest.main()


class WorkloadPackageTests(unittest.TestCase):
    def _resolve(self, *workloads):
        from deepthought.analysis.tools.components.manifests import Component
        from deepthought.analysis.tools.components.deployments import (
            resolve_workload_deployments,
        )

        packages = [
            Component("node_package", "bridge/package.json", "@acme/bridge"),
            Component("node_package", "proxy/package.json", "@acme/other"),
        ]
        return sorted(
            (w.name, t.name, rule)
            for w, t, rule in resolve_workload_deployments(packages + list(workloads))
        )

    def test_a_workload_is_not_linked_by_its_names(self):
        # An image or workload named like a package is a naming convention,
        # not a build: without a build context nothing links them.
        from deepthought.analysis.tools.components.manifests import Component

        by_image = Component(
            "k8s_workload",
            "deploy/bridge.yaml",
            "Deployment/bridge",
            images=("registry.example/bridge:1",),
        )
        built = Component(
            "k8s_workload",
            "install/go.mod",
            "Deployment/bridge",
            images=("\x00/\x00:\x00",),
        )
        self.assertEqual(self._resolve(by_image, built), [])


class TableOwnerTests(unittest.TestCase):
    def test_the_declaring_code_owns_the_table(self):
        from deepthought.analysis.tools.components.tool import bind_table_owners
        from deepthought.core.tools.contracts import NodeData, RelationshipData

        def component(kind, manifest, name, root=None):
            properties = {
                "qualified_name": "r::%s::%s::%s::component" % (manifest, kind, name),
                "repo_url": "r",
                "kind": kind,
                "manifest": manifest,
                "name": name,
            }
            if root is not None:
                properties["root"] = root
            return NodeData(["Component"], properties)

        def file(path):
            return NodeData(
                ["File"],
                {"qualified_name": "r::" + path, "repo_url": "r", "path": path},
            )

        def table(name):
            return NodeData(
                ["DbTable", "Contract"],
                {"qualified_name": "r::db::" + name, "repo_url": "r"},
            )

        def edge(kind, source, target, evidence):
            return RelationshipData(
                kind,
                ["File"],
                {"qualified_name": "r::" + source, "repo_url": "r"},
                ["DbTable", "Contract"],
                {"qualified_name": "r::db::" + target, "repo_url": "r"},
                # Any registered rule of that evidence; the binding reads the
                # edge type and its evidence.
                {
                    "evidence_type": evidence,
                    "rule_id": "components.table-owner"
                    if evidence == "resolved"
                    else "components.table-owner-pattern",
                },
            )

        nodes = [
            component("python_project", "api/pyproject.toml", "api"),
            # No package manifest: the Compose service building it owns.
            component("compose_service", "compose.yaml", "worker", "worker"),
            file("api/models.py"),
            file("api/migrations/001.py"),
            file("worker/schema.sql"),
            file("schema.sql"),
            table("orders"),
            table("jobs"),
            table("audit"),
            table("unread"),
        ]
        relationships = [
            edge("MAPS_TO", "api/models.py", "orders", "resolved"),
            edge("DECLARES", "api/migrations/001.py", "orders", "pattern_matched"),
            edge("DECLARES", "worker/schema.sql", "jobs", "resolved"),
            edge("DECLARES", "api/migrations/001.py", "audit", "pattern_matched"),
            # Declared outside every package and build context: no owner.
            edge("DECLARES", "schema.sql", "unread", "resolved"),
            edge("READS", "worker/schema.sql", "orders", "resolved"),
        ]
        edges, counts = bind_table_owners(nodes, relationships, "r")
        self.assertEqual(
            [
                (
                    r.type,
                    r.source_match["qualified_name"].split("::")[1],
                    r.target_match["qualified_name"].split("::")[2],
                    r.properties["rule_id"],
                )
                for r in edges
            ],
            [
                (
                    "OWNS",
                    "api/pyproject.toml",
                    "audit",
                    "components.table-owner-pattern",
                ),
                ("OWNS", "api/pyproject.toml", "orders", "components.table-owner"),
                ("OWNS", "compose.yaml", "jobs", "components.table-owner"),
            ],
        )
        self.assertEqual(counts, {"tables_owned": 3, "tables_unowned": 1})
