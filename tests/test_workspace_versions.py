"""A package the workspace holds is the workspace's code under every version
the indexes give it (indexers.unify_workspace_versions)."""

import asyncio
import importlib.util
import shutil
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.scip import indexers
from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool

FILES = {
    "public/go.mod": "module example.com/mm/public\n\ngo 1.21\n",
    "public/model/user.go": (
        "package model\n\ntype User struct{ Name string }\n\n"
        "func NewUser() *User { return &User{} }\n"
    ),
    "server/go.mod": (
        "module example.com/mm/server\n\ngo 1.21\n\n"
        "require example.com/mm/public v0.1.0\n"
    ),
    "server/app/app.go": (
        "package app\n\n"
        'import "example.com/mm/public/model"\n\n'
        "func Make() string { u := model.NewUser(); return u.Name }\n"
    ),
    # scip-go names the joined module's symbols with version ".", and the
    # module itself under the engine's fixed version.
    "go.work": "go 1.21\n\nuse (\n\t./public\n\t./server\n)\n",
}


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-go"])
    and shutil.which("go")
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-go, Go and the scip extra",
)
class JoinedGoModulesTest(unittest.TestCase):
    def test_a_call_into_another_module_binds_to_its_declaration(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            for path, text in FILES.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)
            report = indexers.index_workspace(
                root, Path(scratch) / "out", languages=("go",)
            )
            indexes = indexers.ingest_indexed(report, "r", root)
            versions = {
                r.native_id.split(" ")[3]
                for index, _ in indexes
                for r in index.references
                if "mm/public" in r.native_id
            }
            self.assertEqual(versions, {"0"})
            output = asyncio.run(
                TreeSitterTool(root).analyze(
                    "r", languages=["go"], scip_indexes=indexes
                )
            )
        names = {
            n.properties["qualified_name"]: n.properties.get("name")
            or n.properties.get("path")
            for n in output.nodes
        }
        edges = {
            (
                r.type,
                names.get(r.source_match["qualified_name"]),
                names.get(r.target_match["qualified_name"]),
            )
            for r in output.relationships
        }
        self.assertIn(("CALLS", "Make", "NewUser"), edges)
        self.assertIn(("READS_FIELD", "Make", "User.Name"), edges)
        # The import reaches the package's file, not a downloaded copy.
        self.assertIn(("IMPORTS", "server/app/app.go", "public/model/user.go"), edges)


if __name__ == "__main__":
    unittest.main()
