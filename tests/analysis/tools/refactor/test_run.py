import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.refactor.contributions import (
    ENGINES,
    FORMATTERS,
    Formatter,
    RefactorEngine,
)
from deepthought.analysis.tools.refactor.model import EditRequest, Outcome, Parameter
from deepthought.analysis.tools.refactor.run import run
from deepthought.core.plugins import Plugin, plugin_registry


def _rename(root, request):
    path = Path(root) / request.file
    text = path.read_text()
    if request.name not in text:
        return Outcome(False, "not found")
    path.write_text(text.replace(request.name, request.new_name))
    return Outcome(True)


def _move(root, request):
    (Path(root) / request.file).rename(Path(root) / request.destination)
    return Outcome(True)


plugin_registry.load(
    Plugin(
        name="refactor_test_engine",
        kind="language",
        languages=("refactor-test",),
        register=lambda registry: registry.contribute(
            ENGINES,
            RefactorEngine(
                tool="fake",
                suffixes=(".fake",),
                operations=frozenset({"rename", "move"}),
                edit=lambda root, request: (
                    _rename if request.op == "rename" else _move
                )(root, request),
            ),
        ),
    )
)


plugin_registry.load(
    Plugin(
        name="refactor_test_formatter",
        kind="language",
        languages=("refactor-test",),
        register=lambda registry: registry.contribute(
            FORMATTERS,
            Formatter(
                tool="strip",
                suffixes=(".fake",),
                format=lambda root, path, text: "".join(
                    line.rstrip() + "\n" for line in text.splitlines()
                ),
            ),
        ),
    )
)


class RunTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "a.fake").write_text("old\nkeep\n")
        (self.root / ".gitignore").write_text("ignored/\n")
        (self.root / "ignored").mkdir()

    def test_edits_become_one_patch(self):
        result = run(
            self.root,
            [EditRequest("rename", "a.fake", 1, "old", new_name="new")],
        )
        self.assertEqual(result.files, ["a.fake"])
        self.assertIn("-old\n+new\n", result.patch)
        self.assertTrue(result.outcomes[0][1].done)
        self.assertEqual((self.root / "a.fake").read_text(), "new\nkeep\n")

    def test_moves_and_ignored_files(self):
        (self.root / "ignored" / "x.fake").write_text("built")
        result = run(self.root, [EditRequest("move", "a.fake", destination="b.fake")])
        self.assertEqual(sorted(result.files), ["a.fake", "b.fake"])
        self.assertIn("rename from a.fake", result.patch.replace("similarity", ""))

    def test_requests_without_an_engine_are_left_with_the_reason(self):
        result = run(
            self.root,
            [
                EditRequest(
                    "add_parameter", "a.fake", 1, "old", parameter=Parameter("x")
                ),
                EditRequest("rename", "a.unknown", 1, "old", new_name="new"),
                EditRequest("rename", "a.fake", 1, "missing", new_name="new"),
            ],
        )
        reasons = [o.reason for _, o in result.outcomes]
        self.assertIn("add_parameter", reasons[0])
        self.assertIn("a.unknown", reasons[1])
        self.assertEqual(reasons[2], "not found")
        self.assertEqual(result.patch, "")

    def test_a_request_names_what_its_op_needs(self):
        with self.assertRaises(ValueError):
            EditRequest("rename", "a.fake", 1, "old")
        with self.assertRaises(ValueError):
            EditRequest("explode", "a.fake")

    def test_files_kept_formatted_are_formatted_again(self):
        (self.root / "b.fake").write_text("trailing  \nold\n")
        run(
            self.root,
            [
                EditRequest("rename", "a.fake", 1, "old", new_name="new  "),
                EditRequest("rename", "b.fake", 2, "old", new_name="new  "),
            ],
        )
        self.assertEqual((self.root / "a.fake").read_text(), "new\nkeep\n")
        self.assertEqual((self.root / "b.fake").read_text(), "trailing  \nnew  \n")


if __name__ == "__main__":
    unittest.main()
