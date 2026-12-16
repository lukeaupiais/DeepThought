"""Redux store slices: the reducer writing each slice path, from nested
combineReducers calls and reducers maps, and the selectors reading it."""

import importlib.util
import unittest

from deepthought.analysis.adapters.frameworks.redux import slices as store_slices
from test_python_jobs import READY, _Index

ROOT = b"""import { combineReducers } from 'redux';
import entities from './entities';
import ui from './ui';
export default { entities, ui };
"""
ENTITIES = b"""import { combineReducers } from 'redux';
function channels(state = {}, action) { return state; }
function members(state = {}, action) { return state; }
export default combineReducers({ channels: combineReducers({ channels, members }) });
"""
UI = b"""export default (state = {}, action) => state;
"""
VIEW = b"""import { useSelector } from 'react-redux';
import { connect } from 'react-redux';
export function getChannels(state: GlobalState) {
  return state.entities.channels.channels;
}
export function getOther(state: Other) {
  return state.entities.channels.members;
}
export function View() {
  const members = useSelector((state: GlobalState) => state.entities.channels.members[0]);
  const routes = { home: members };
  return routes;
}
const mapStateToProps = state => ({ open: state.ui.open, all: state.entities });
export default connect(mapStateToProps)(View);
"""
HOOKS = b"""import { useSelector } from 'react-redux';
export const useAppSelector: TypedUseSelectorHook<RootState> = useSelector;
export function Panel() {
  return useAppSelector(state => state.ui.width);
}
"""
REDUX = "scip-typescript npm redux 5.0.1 dist/`redux.d.ts`/combineReducers()."
APP = "scip-typescript npm app 1.0.0 "
STATE = APP + "src/`types.ts`/GlobalState#"
SCRIPT_READY = READY and importlib.util.find_spec("tree_sitter_typescript")


@unittest.skipUnless(SCRIPT_READY, "tree-sitter grammars are not installed")
class StoreSliceTests(unittest.TestCase):
    def test_reducers_write_slice_paths_selectors_read(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        sources = {
            "src/reducers/index.ts": ROOT,
            "src/reducers/entities.ts": ENTITIES,
            "src/reducers/ui.ts": UI,
            "src/view.ts": VIEW,
            "src/hooks.ts": HOOKS,
        }
        e, v = "src/reducers/entities.ts", "src/view.ts"
        references = {
            (e, "combineReducers(", 0, 0): REDUX,
            (e, "combineReducers(", 1, 0): REDUX,
            (e, "channels, members", 0, 0): APP + "entities/channels().",
            (e, "members }", 0, 0): APP + "entities/members().",
            (v, "GlobalState", 1, 0): STATE,
            (v, "GlobalState", 0, 0): STATE,
            (v, "mapStateToProps)", 0, 0): APP + "view/mapStateToProps.",
            ("src/hooks.ts", "useAppSelector(", 0, 0): APP + "hooks/useAppSelector.",
        }
        definitions = {
            (e, "channels(", 0, 0): APP + "entities/channels().",
            (e, "members(", 0, 0): APP + "entities/members().",
            (v, "mapStateToProps =", 0, 0): APP + "view/mapStateToProps.",
            ("src/hooks.ts", "useAppSelector:", 0, 0): APP + "hooks/useAppSelector.",
        }
        index = _Index(sources, references, definitions)
        trees = {
            f: make_parser("typescript", ".ts").parse(c) for f, c in sources.items()
        }

        def resolve(file, specifier):
            return {"./entities": e, "./ui": "src/reducers/ui.ts"}.get(specifier)

        facts = store_slices.Facts()
        for file, content in sources.items():
            facts.read(file, trees[file], content, index, resolve)
        facts.finish()
        found = []
        for file, content in sources.items():
            found += store_slices.endpoints(
                file, trees[file], content, index, "r", (), facts, "."
            )[0]
        self.assertEqual(
            sorted((x.role, x.destination, x.file, x.line) for x in found),
            [
                ("consume", ".:entities.channels.channels", v, 4),
                ("consume", ".:entities.channels.members", v, 10),
                ("consume", ".:ui.open", v, 14),
                ("consume", ".:ui.width", "src/hooks.ts", 4),
                ("publish", ".:entities.channels.channels", e, 2),
                ("publish", ".:entities.channels.members", e, 3),
                ("publish", ".:ui", "src/reducers/ui.ts", 1),
            ],
        )


if __name__ == "__main__":
    unittest.main()
