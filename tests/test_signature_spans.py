from dataclasses import replace
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deepthought.analysis.tools.scip import signature_types
from deepthought.analysis.engine.orchestrator import analyze_repository

SOURCE = """def outer(a: int) -> str:
    def inner(b):
        return b
    return str(inner(a))


class C:
    def method(self, x: "C") -> None:
        pass


handler = lambda request: request
"""


class SignatureSpanTests(unittest.TestCase):
    def test_looked_up_spans_equal_walking_the_whole_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "m.py").write_text(SOURCE)
            result = analyze_repository(
                root, repository_id="repo", languages=("python",)
            )
            definitions = [d for d in result.definitions if d.file == "m.py"]
            looked_up = signature_types.signature_spans(root, "m.py", definitions)
            self.assertTrue(looked_up)
            walk = signature_types._walked_spans
            # A span no node has sends the file to the whole-tree walk.
            odd = replace(definitions[0], end_column=definitions[0].end_column + 1)
            walked = []

            def counted(root_node, wanted):
                walked.append(True)
                return walk(root_node, wanted)

            with patch.object(signature_types, "_walked_spans", counted):
                self.assertEqual(
                    signature_types.signature_spans(
                        root, "m.py", [odd, *definitions[1:]]
                    ),
                    {k: v for k, v in looked_up.items() if k != odd.id},
                )
            self.assertEqual(walked, [True])


if __name__ == "__main__":
    unittest.main()
