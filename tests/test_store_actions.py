"""Redux actions as in-app messages: an object literal's ``type`` publishes,
a reducer's ``case``/``===`` on ``<x>.type`` consumes, linked through the
compiler-folded string or the declaration SCIP resolves the name to."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.adapters.frameworks.redux import actions as store_actions
from test_python_jobs import READY, _Index

SOURCE = b"""import { combineReducers } from 'redux';
import { ChannelTypes } from './action_types';
const ADD = 'todo/add';
export function received(data) {
  return { type: ChannelTypes.RECEIVED_CHANNEL, data };
}
export function add(text) {
  return { type: ADD, text };
}
export const button = { type: 'button', label: 'ok' };
export function channels(state = {}, action) {
  switch (action.type) {
    case ChannelTypes.RECEIVED_CHANNEL:
      return { ...state, [action.data.id]: action.data };
    default:
      return state;
  }
}
export function todos(state = [], action) {
  if (action.type === ADD) {
    return [...state, action.text];
  }
  return state;
}
export function form(field) {
  switch (field.type) {
    case ChannelTypes.RECEIVED_CHANNEL:
      return 1;
  }
}
export default combineReducers({ channels, todos: todos });
"""
REDUX = "scip-typescript npm redux 5.0.1 dist/`redux.d.ts`/combineReducers()."
APP = "scip-typescript npm app 1.0.0 src/`a.ts`/"
RECEIVED = (
    "scip-typescript npm app 1.0.0 src/`action_types.ts`/ChannelTypes.RECEIVED_CHANNEL."
)
SCRIPT_READY = READY and importlib.util.find_spec("tree_sitter_typescript")


class StoreActionTests(unittest.TestCase):
    @unittest.skipUnless(SCRIPT_READY, "tree-sitter grammars are not installed")
    def test_dispatched_types_link_to_the_reducers_handling_them(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        tree = make_parser("typescript", ".ts").parse(SOURCE)
        references = {
            ("a.ts", "RECEIVED_CHANNEL", 0, 0): RECEIVED,
            ("a.ts", "RECEIVED_CHANNEL", 1, 0): RECEIVED,
            ("a.ts", "RECEIVED_CHANNEL", 2, 0): RECEIVED,
            ("a.ts", "combineReducers(", 0, 0): REDUX,
            ("a.ts", "channels, todos", 0, 0): APP + "channels().",
            ("a.ts", "todos }", 0, 0): APP + "todos().",
        }
        definitions = {
            ("a.ts", "channels(", 0, 0): APP + "channels().",
            ("a.ts", "todos(", 0, 0): APP + "todos().",
            ("a.ts", "form(", 0, 0): APP + "form().",
        }
        index = _Index({"a.ts": SOURCE}, references, definitions)
        known = store_actions.reducers("a.ts", tree, SOURCE, index, lambda f, m: None)
        self.assertEqual(known, {APP + "channels().", APP + "todos()."})
        found, unread = store_actions.endpoints(
            "a.ts", tree, SOURCE, index, "r", (), "typescript", known
        )
        name = "app:src/action_types.ts/ChannelTypes.RECEIVED_CHANNEL"
        self.assertEqual(
            sorted(
                (e.role, e.destination, e.line) for e in store_actions.matched(found)
            ),
            [
                ("consume", name, 13),
                ("consume", "todo/add", 20),
                ("publish", name, 5),
                ("publish", "todo/add", 8),
            ],
        )
        self.assertEqual({e.broker for e in found}, {"redux"})
        # A .type test outside the store's reducers (form) is not read; the
        # object that is no action has no consumer and is dropped.
        self.assertIn("button", {e.destination for e in found})
        self.assertEqual(unread, [])

    @unittest.skipUnless(SCRIPT_READY, "tree-sitter grammars are not installed")
    def test_a_test_of_the_state_type_is_no_consume(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        source = b"""import { combineReducers } from 'redux';
export const show = (name) => ({ type: 'tag', name });
export function collection(state = { type: 'all' }, action) {
  if (state.type === 'tag') {
    return { type: 'tag', name: action.name };
  }
  if (action.type === 'RENAME') {
    return state;
  }
  return state;
}
export const rename = () => ({ type: 'RENAME' });
export default combineReducers({ collection });
"""
        tree = make_parser("typescript", ".ts").parse(source)
        references = {
            ("a.ts", "combineReducers(", 0, 0): REDUX,
            ("a.ts", "collection }", 0, 0): APP + "collection().",
        }
        definitions = {("a.ts", "collection(", 0, 0): APP + "collection()."}
        index = _Index({"a.ts": source}, references, definitions)
        known = store_actions.reducers("a.ts", tree, source, index, lambda f, m: None)
        found, _ = store_actions.endpoints(
            "a.ts", tree, source, index, "r", (), "typescript", known
        )
        # state.type is the state's own tag, not the action's type.
        self.assertEqual(
            sorted(
                (e.role, e.destination, e.line) for e in store_actions.matched(found)
            ),
            [("consume", "RENAME", 7), ("publish", "RENAME", 12)],
        )

    @unittest.skipUnless(SCRIPT_READY, "tree-sitter grammars are not installed")
    def test_a_default_export_wrapping_the_reducer_is_followed(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        ui = b"""import { decorate } from './plugins';
const reducer = (state = {}, action) => {
  switch (action.type) {
    case 'OPEN':
      return state;
  }
  return state;
};
const helper = (state, action) => {
  switch (action.type) {
    case 'CLOSE':
      return state;
  }
};
export default decorate(reducer);
export const open = () => ({ type: 'OPEN' });
export const close = () => ({ type: 'CLOSE' });
"""
        tree = make_parser("typescript", ".ts").parse(ui)
        index = _Index({"ui.ts": ui}, {}, {})
        found, _ = store_actions.endpoints(
            "ui.ts", tree, ui, index, "r", (), "typescript", {("ui.ts", "default")}
        )
        # decorate(reducer) is the store's reducer, so reducer handles OPEN;
        # helper is given to nothing.
        self.assertEqual(
            sorted(
                (e.role, e.destination, e.line) for e in store_actions.matched(found)
            ),
            [("consume", "OPEN", 4), ("publish", "OPEN", 16)],
        )

    def test_imports_resolve_where_the_compiler_resolves_them(self):
        from types import SimpleNamespace

        from deepthought.core.models import Import

        result = SimpleNamespace(
            imports=(
                Import("i1", "src/a.ts", "@/slices/note", "import", 1, 0, 1, 30),
                Import("i2", "src/a.ts", "./b", "import", 2, 0, 2, 20),
            ),
            compiler_modules=SimpleNamespace(runtime={"i1": ("src/slices/note.ts",)}),
        )
        resolve = store_actions.module_resolver(
            result, lambda f, m: "src/b.ts" if m == "./b" else None
        )
        # tsconfig paths ("@/...") as the compiler reads them; relative
        # paths from the fallback.
        self.assertEqual(resolve("src/a.ts", "@/slices/note"), "src/slices/note.ts")
        self.assertEqual(resolve("src/a.ts", "./b"), "src/b.ts")
        self.assertIsNone(resolve("src/a.ts", "@/other"))

    def test_only_packages_depending_on_redux_are_read(self):
        with tempfile.TemporaryDirectory() as root:
            for folder, deps in (
                ("web", {"redux": "5.0.1"}),
                ("api", {"express": "4"}),
            ):
                (Path(root) / folder / "src").mkdir(parents=True)
                (Path(root) / folder / "package.json").write_text(
                    json.dumps({"dependencies": deps})
                )
            cache = {}
            self.assertTrue(store_actions.uses_redux(root, "web/src/a.ts", cache))
            self.assertFalse(store_actions.uses_redux(root, "api/src/a.ts", cache))
            self.assertFalse(store_actions.uses_redux(root, "b.ts", cache))


if __name__ == "__main__":
    unittest.main()
