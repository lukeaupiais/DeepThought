"""Which folders a walk of a repository's own files enters."""

from pathlib import Path
import tempfile
import unittest

from deepthought.common.walk import is_go_vendor, kept_directories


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


if __name__ == "__main__":
    unittest.main()
