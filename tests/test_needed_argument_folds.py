"""A call whose arguments fix what the folded value reads gives the value
itself: other arguments it leaves unknown do not send the fold further out
to its own callers."""

import types
import unittest

from deepthought.analysis.tools.service_contracts.values.script_constants import (
    _NEEDED,
    ScriptCalls,
    ScriptConstants,
)
from test_python_jobs import READY

SOURCE = b"""function emit(event, payload) {
  return send(event, payload);
}
function progress(room, event) {
  return emit(event, { room });
}
export function run(room) {
  return progress(room, 'started');
}
export function main() {
  return run('lobby');
}
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class NeededArgumentTests(unittest.TestCase):
    def setUp(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        tree = make_parser("javascript", ".js").parse(SOURCE)
        self.calls = ScriptCalls(
            ScriptConstants(
                {"m.js": (tree, SOURCE, "javascript")},
                types.SimpleNamespace(modules={}),
            )
        )

    def _sites(self, needed):
        token = _NEEDED.set(needed)
        try:
            return [(v.get(0), site) for v, site in self.calls.calls("m.js", "emit")]
        finally:
            _NEEDED.reset(token)

    def test_the_call_fixing_the_needed_argument_gives_it(self):
        self.assertEqual(self._sites(frozenset({0})), [("started", "m.js:8")])

    def test_without_needed_arguments_every_unknown_one_is_followed(self):
        self.assertEqual(self._sites(None), [("started", "m.js:11")])


if __name__ == "__main__":
    unittest.main()
