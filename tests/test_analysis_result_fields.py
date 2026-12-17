from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.engine.orchestrator import analyze_repository


class PlainFieldsTests(unittest.TestCase):
    def test_plain_fields_are_to_dicts_own(self):
        root = tempfile.mkdtemp()
        Path(root, "a.py").write_text(
            "import os\n\ndef f(x):\n    return os.path.join(x)\n"
        )
        Path(root, "b.go").write_text("package b\n\nfunc G() int { return 1 }\n")
        Path(root, "c.ts").write_text("export const c = (x: number) => x + ;\n")
        result = analyze_repository(root, repository_id="fixture")
        whole = result.to_dict()
        names = result.PLAIN_FIELDS
        self.assertEqual(
            result.plain_fields(*names), {name: whole[name] for name in names}
        )
        self.assertTrue(whole["coverage"])

    def test_only_plain_fields_are_served(self):
        root = tempfile.mkdtemp()
        Path(root, "a.py").write_text("x = 1\n")
        result = analyze_repository(root, repository_id="fixture")
        with self.assertRaises(ValueError):
            result.plain_fields("definitions")


if __name__ == "__main__":
    unittest.main()
