"""Groups a repository declares above its parts: CODEOWNERS, namespaces,
Compose profiles."""

import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.components import codeowners
from deepthought.analysis.tools.components.manifests import Component
from deepthought.analysis.tools.components.declared_areas import (
    declared_areas,
    package_owners,
)


class Patterns(unittest.TestCase):
    def test_gitignore_patterns(self):
        cases = [
            ("/server/", "server/a/b.py", True),
            ("/server/", "x/server/a.py", False),
            ("server/app/**", "server/app/x/y.py", True),
            ("server/app/**", "server/x.py", False),
            ("*.js", "a/b/c.js", True),
            ("docs", "x/docs/a.md", True),
            ("/docs", "x/docs/a.md", False),
            ("**/build.cfg", "a/b/build.cfg", True),
            ("lib/**/main.go", "lib/main.go", True),
            ("lib/**/main.go", "lib/a/b/main.go", True),
            ("*", "anything/at/all", True),
            ("web/", "web", False),
        ]
        for pattern, path, expected in cases:
            with self.subTest(pattern=pattern, path=path):
                self.assertEqual(codeowners.matches(pattern, path), expected)

    def test_last_rule_wins_and_comments_are_skipped(self):
        rules = codeowners.parse(
            "# owners\n* @all\n\n[Section]\n/web/ @web # the site\n/web/docs/\n"
        )
        self.assertEqual(codeowners.owners(rules, "web/a.ts"), ("@web",))
        self.assertEqual(codeowners.owners(rules, "web/docs/a.md"), ())
        self.assertEqual(codeowners.owners(rules, "api/a.go"), ("@all",))


def write(root, files):
    for path, text in files.items():
        target = Path(root) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


class Owners(unittest.TestCase):
    def test_package_owned_when_one_owner_set_holds_most_files(self):
        with tempfile.TemporaryDirectory() as root:
            write(
                root,
                {
                    ".github/CODEOWNERS": "/svc/a/ @x\n/svc/b/x* @y\n/svc/c/ @z @x\n",
                    "svc/a/go.mod": "module a\n",
                    "svc/a/main.go": "",
                    "svc/b/go.mod": "module b\n",
                    "svc/b/x.go": "",
                    "svc/b/y.go": "",
                    "svc/b/z.go": "",
                    "svc/c/package.json": "{}",
                    "svc/c/inner/package.json": "{}",
                    "svc/c/inner/i.js": "",
                },
            )
            parts = [
                Component("go_module", "svc/a/go.mod", "a"),
                Component("go_module", "svc/b/go.mod", "b"),
                Component("node_package", "svc/c/package.json", "c"),
                Component("node_package", "svc/c/inner/package.json", "inner"),
            ]
            rules = codeowners.read_rules(root)[1]
            owned = {c.name: v for c, v in package_owners(root, parts, rules).items()}
            self.assertEqual(owned["a"], (("@x",), 2, 2))
            # One file of four is owned: not the package's owner.
            self.assertNotIn("b", owned)
            # A package holding another is owned by its manifest's owners;
            # owner sets are sorted.
            self.assertEqual(owned["c"], (("@x", "@z"), 1, 1))
            self.assertEqual(owned["inner"], (("@x", "@z"), 2, 2))

            nodes, edges, identity, counts = declared_areas("repo", root, parts)
            self.assertEqual(counts, {"owner": 2})
            names = sorted(n.properties["name"] for n in nodes)
            self.assertEqual(names, ["@x", "@x @z"])
            self.assertTrue(
                all(n.properties["declared_in"] == ".github/CODEOWNERS" for n in nodes)
            )
            self.assertEqual(
                {e.properties["rule_id"] for e in edges}, {"areas.codeowners-owner"}
            )
            self.assertEqual(identity["areas"][0][0], "owner")

    def test_workspace_root_is_owned_by_its_manifest_owners(self):
        with tempfile.TemporaryDirectory() as root:
            write(
                root,
                {
                    "CODEOWNERS": "/app/ @app\n/mobile/ @mobile\n",
                    "package.json": "{}",
                    "app/package.json": "{}",
                    "app/a.ts": "",
                    # A folder without a manifest read here: not the root's own.
                    "mobile/a.dart": "",
                    "mobile/b.dart": "",
                    "mobile/c.dart": "",
                },
            )
            parts = [
                Component("node_package", "package.json", "root"),
                Component("node_package", "app/package.json", "app"),
            ]
            rules = codeowners.read_rules(root)[1]
            owned = {c.name: v for c, v in package_owners(root, parts, rules).items()}
            self.assertEqual(owned, {"app": (("@app",), 2, 2)})
            rules.append(("/package.json", ("@platform",)))
            owned = {c.name: v for c, v in package_owners(root, parts, rules).items()}
            self.assertEqual(owned["root"], (("@platform",), 1, 1))

    def test_no_codeowners_no_owner_areas(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, {"go.mod": "module a\n", "main.go": ""})
            nodes, edges, identity, counts = declared_areas(
                "repo", root, [Component("go_module", "go.mod", "a")]
            )
            self.assertEqual((nodes, edges, counts), ([], [], {}))
            self.assertIsNone(identity["codeowners"])


class DeployGroups(unittest.TestCase):
    def test_namespaces_and_profiles(self):
        with tempfile.TemporaryDirectory() as root:
            parts = [
                Component(
                    "k8s_workload", "k8s/a.yaml", "Deployment/shop/a", namespace="shop"
                ),
                Component(
                    "k8s_service", "k8s/a.yaml", "Service/shop/a", namespace="shop"
                ),
                Component("k8s_workload", "k8s/b.yaml", "Deployment/b"),
                Component(
                    "k8s_workload",
                    "k8s/c.yaml",
                    "Deployment/default/c",
                    namespace="default",
                ),
                Component(
                    "compose_service",
                    "compose.yaml",
                    "worker",
                    profiles=("batch", "dev"),
                ),
                Component("compose_service", "compose.yaml", "api"),
            ]
            nodes, edges, _, counts = declared_areas("repo", root, parts)
            self.assertEqual(counts, {"compose_profile": 2, "namespace": 1})
            grouped = sorted(
                (
                    e.source_match["qualified_name"].split("::")[-1],
                    e.target_match["qualified_name"],
                )
                for e in edges
            )
            self.assertEqual(len(grouped), 4)
            self.assertEqual(
                sorted(n.properties["grouped_by"] for n in nodes),
                ["compose_profile", "compose_profile", "namespace"],
            )


if __name__ == "__main__":
    unittest.main()
