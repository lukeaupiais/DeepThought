"""Redux state fields: what each case of a reducer writes, the code each
handled action leads to, and whole-slice sites standing for every field."""

import importlib.util
import unittest

from deepthought.analysis.adapters.frameworks.redux import actions as store_actions
from deepthought.analysis.adapters.frameworks.redux import slices as store_slices
from deepthought.analysis.tools.service_contracts.brokers.messaging import (
    MessageEndpoint,
)
from test_python_jobs import READY

SCRIPT_READY = READY and importlib.util.find_spec("tree_sitter_typescript")

CLASSIC = b"""export default function ui(state = initial, action) {
  switch (action.type) {
  case OPEN:
    return { ...state, open: true };
  case RESIZE:
  case ZOOM:
    return { ...state, width: action.width, [action.key]: 1 };
  case RESET:
    return initial;
  default:
    return state;
  }
}
"""
TOOLKIT = b"""createSlice({
  name: 'users',
  reducers: {
    add(state, action) {
      action.payload.forEach((u) => { state.byId[u.id] = u; });
      state.count++;
    },
    clear: (state) => { delete state.byId; state.list.splice(0); },
    load: (state, action) => ({ ...state, list: action.payload }),
    swap: (state, action) => action.payload,
  },
});
"""
IF = b"""function ui(state, action) {
  if (action.type === OPEN && ready) {
    return { ...state, open: true };
  }
  return state;
}
"""


def _parse(content):
    from deepthought.analysis.tools.tree_sitter.syntax import make_parser

    return make_parser("typescript", ".ts").parse(content)


def _writes(content, kind):
    tree = _parse(content)
    target = next(n for n in store_slices._walk(tree.root_node) if n.type == kind)
    return [
        (node.start_point[0] + 1, field)
        for node, field in store_slices._writes(target, content)
    ]


def _endpoint(role, broker, destination, line, scope=()):
    return MessageEndpoint(
        id=f"{role} {destination} {line}",
        file="f.ts",
        line=line,
        column=0,
        declaration_id="d",
        role=role,
        broker=broker,
        destination=destination,
        client="redux",
        scope=scope,
    )


@unittest.skipUnless(SCRIPT_READY, "tree-sitter grammars are not installed")
class StoreFieldTests(unittest.TestCase):
    def test_switch_cases_write_fields_or_the_whole_slice(self):
        # A computed key could be any field: the case writes the slice.
        self.assertEqual(
            _writes(CLASSIC, "function_declaration"),
            [(4, "open"), (7, ""), (9, "")],
        )
        self.assertEqual(
            _writes(CLASSIC.replace(b", [action.key]: 1", b""), "function_declaration"),
            [(4, "open"), (7, "width"), (9, "")],
        )

    def test_toolkit_cases_write_the_fields_they_change(self):
        self.assertEqual(
            _writes(TOOLKIT, "call_expression"),
            [
                (5, "byId"),
                (6, "count"),
                (8, "byId"),
                (8, "list"),
                (9, "list"),
                (10, ""),
            ],
        )

    def test_a_case_spans_the_cases_falling_into_it(self):
        tree = _parse(CLASSIC)
        cases = [
            n for n in store_slices._walk(tree.root_node) if n.type == "switch_case"
        ]
        self.assertEqual(
            [store_actions._case_lines(c) for c in cases],
            [(3, 4), (5, 7), (6, 7), (8, 9)],
        )
        tree = _parse(IF)
        test = next(
            n
            for n in store_slices._walk(tree.root_node)
            if n.type == "binary_expression"
            and n.child_by_field_name("operator").type == "==="
        )
        self.assertEqual(store_actions._lines(store_actions._branch(test)), (2, 4))

    def test_whole_slice_sites_stand_for_its_fields(self):
        facts = store_slices.Facts()
        facts.paths = {"ui": {(None, "ui")}}
        found = store_slices.scoped(
            [
                _endpoint("consume", "redux", "OPEN", 3, (3, 4)),
                _endpoint("consume", "redux", "RESET", 8, (8, 9)),
                _endpoint("publish", "redux-state", ".:ui", 1),
                _endpoint("publish", "redux-state", ".:ui.open", 4),
                _endpoint("consume", "redux-state", ".:ui.open", 20),
                _endpoint("consume", "redux-state", ".:ui", 30),
            ],
            facts,
        )
        self.assertEqual(
            sorted(
                (e.role, e.destination, e.line)
                for e in found
                if e.broker == "redux-state"
            ),
            [
                ("consume", ".:ui", 30),
                ("consume", ".:ui.open", 20),
                ("publish", ".:ui", 1),
                # A field write is a write of its slice too.
                ("publish", ".:ui", 4),
                # RESET's case writes nothing the reader saw: the slice.
                ("publish", ".:ui", 8),
                ("publish", ".:ui.open", 1),
                ("publish", ".:ui.open", 4),
                ("publish", ".:ui.open", 8),
            ],
        )

    def test_a_thunk_result_comes_from_the_lines_it_returns(self):
        content = b"""createAsyncThunk('load', async () => {
  const [me, team] = await Promise.all([
    getMe(),
    getTeam(),
  ]);
  if (!me) throw new Error('out');
  return {team};
});
"""
        tree = _parse(content)
        creator = next(
            n for n in store_slices._walk(tree.root_node) if n.type == "arrow_function"
        )
        # getMe (line 3) only decides whether it fails: the payload is team.
        self.assertEqual(store_actions._returned_lines(creator, content), (4, 7))


if __name__ == "__main__":
    unittest.main()
