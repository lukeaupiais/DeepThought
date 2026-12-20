"""Which folders a walk of a repository's own files enters."""

import base64
import json
import tempfile
import unittest
from pathlib import Path

from deepthought.common.walk import is_build_output, is_go_vendor, kept_directories


class WalkTest(unittest.TestCase):
    def test_tool_and_dependency_folders_are_left_out(self):
        with tempfile.TemporaryDirectory() as root:
            vendor = Path(root, "vendor")
            vendor.mkdir()
            (vendor / "modules.txt").write_text("# example.com/m v1.0.0\n")
            Path(root, "src").mkdir()
            self.assertTrue(is_go_vendor(vendor))
            self.assertEqual(
                kept_directories(root, ["src", "node_modules", ".git", "vendor"]),
                ["src"],
            )

    def test_a_vendor_folder_without_modules_txt_is_code(self):
        with tempfile.TemporaryDirectory() as root:
            Path(root, "vendor").mkdir()
            self.assertFalse(is_go_vendor(Path(root, "vendor")))
            self.assertEqual(kept_directories(root, ["vendor"]), ["vendor"])

    def test_nested_checkouts_are_left_out(self):
        with tempfile.TemporaryDirectory() as root:
            Path(root, ".git").mkdir()
            Path(root, "src").mkdir()
            clone = Path(root, "third_party", "lib")
            clone.mkdir(parents=True)
            Path(clone, ".git").mkdir()
            worktree = Path(root, ".worktrees", "feature")
            worktree.mkdir(parents=True)
            Path(worktree, ".git").write_text("gitdir: ../../.git/worktrees/feature\n")
            self.assertEqual(
                kept_directories(root, ["src", ".worktrees"]), [".worktrees", "src"]
            )
            self.assertEqual(
                kept_directories(Path(root, ".worktrees"), ["feature"]), []
            )
            self.assertEqual(kept_directories(Path(root, "third_party"), ["lib"]), [])

    def test_build_output_is_left_out(self):
        with tempfile.TemporaryDirectory() as root:
            Path(root, "src").mkdir()
            Path(root, "src", "main.ts").write_text("export const a = 1;\n")
            # tsc with sourceMap: a map beside each file, sources outside.
            dist = Path(root, "dist")
            dist.mkdir()
            Path(dist, "main.js").write_text(
                "exports.a = 1;\n//# sourceMappingURL=main.js.map"
            )
            Path(dist, "main.js.map").write_text(
                json.dumps({"version": 3, "sources": ["../src/main.ts"]})
            )
            # A bundler's inline map, its sources under a sourceRoot.
            bundle = Path(root, "public", "build")
            bundle.mkdir(parents=True)
            inline = base64.b64encode(
                json.dumps(
                    {"version": 3, "sourceRoot": "../../", "sources": ["src/main.ts"]}
                ).encode()
            ).decode()
            Path(bundle, "app.js").write_text(
                "var a=1;\n//# sourceMappingURL=data:application/json;base64,"
                + inline
                + "\n"
            )
            # A folder with a hand-written file beside a compiled one is code.
            mixed = Path(root, "lib")
            mixed.mkdir()
            Path(mixed, "own.js").write_text("module.exports = 2;\n")
            Path(mixed, "copy.js").write_text(
                "exports.a = 1;\n//# sourceMappingURL=../dist/main.js.map"
            )
            self.assertTrue(is_build_output(dist))
            self.assertTrue(is_build_output(bundle))
            self.assertFalse(is_build_output(mixed))
            self.assertFalse(is_build_output(Path(root, "src")))
            self.assertEqual(
                kept_directories(root, ["src", "dist", "lib", "public"]),
                ["lib", "public", "src"],
            )
            self.assertEqual(kept_directories(Path(root, "public"), ["build"]), [])


if __name__ == "__main__":
    unittest.main()
