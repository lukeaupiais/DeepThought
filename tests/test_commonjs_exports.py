"""Functions a CommonJS module exports by assignment (``exports.name =
...``): declared by the parser, and found by the TypeScript compiler from a
member access in another file (``ts_facts.TsFacts.assigned``)."""

import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.adapters.languages.typescript import facts as ts_facts
from typescript_ready import needs_typescript

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_javascript"
)

CONTROLLER = b"""exports.index = (req, res) => { res.send('x'); };
module.exports.show = function (req, res) {};
exports.limit = 10;
function helper() { exports.inner = () => {}; }
"""

APP = b"""const home = require('./controller');
app.get('/', home.index);
app.get('/x', home.show);
"""


@unittest.skipUnless(READY, "tree-sitter-javascript is not installed")
class CommonJsExportTests(unittest.TestCase):
    def test_exported_functions_are_declared(self):
        from deepthought.analysis.tools.tree_sitter.syntax import extract, make_parser

        tree = make_parser("javascript", ".js").parse(CONTROLLER)
        found = [
            (d.symbol, d.kind, d.line)
            for d in extract(tree, CONTROLLER, "r", "controller.js")
        ]
        # A value is no function; an assignment inside a function exports
        # nothing the module declares.
        self.assertIn(("index", "Function", 1), found)
        self.assertIn(("show", "Function", 2), found)
        self.assertNotIn("limit", [s for s, _, _ in found])
        self.assertNotIn("inner", [s for s, _, _ in found])

    @needs_typescript
    def test_the_compiler_finds_the_assignment_from_another_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "controller.js").write_bytes(CONTROLLER)
            (root / "app.js").write_bytes(APP)
            facts = ts_facts.collect(root, ["app.js", "controller.js"])
        index = APP.index(b"index")
        show = APP.index(b"show")
        self.assertEqual(
            facts.assigned.get("app.js"),
            {
                (index, index + 5): ("controller.js", 1),
                (show, show + 4): ("controller.js", 2),
            },
        )


if __name__ == "__main__":
    unittest.main()
