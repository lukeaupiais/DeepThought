"""Redux Toolkit's generated actions: slice case reducers, createAction
creators and createAsyncThunk thunks, linked to the calls making them, and
slice reducers placed in the store by name."""

import importlib.util
import unittest

from deepthought.analysis.adapters.frameworks.redux import actions as store_actions
from deepthought.analysis.adapters.frameworks.redux import slices as store_slices
from test_python_jobs import READY, _Index

SLICE = b"""import { createSlice, createAsyncThunk, createAction } from '@reduxjs/toolkit';
export const fetchMe = createAsyncThunk('users/fetchMe', async () => 1);
export const reset = createAction('app/reset');
const usersSlice = createSlice({
  name: 'users',
  initialState: {},
  reducers: {
    setMe: (state, action) => { state.me = action.payload; },
    logout(state) { state.me = null; },
  },
  extraReducers: (builder) => {
    builder.addCase(fetchMe.fulfilled, (state, action) => { state.me = action.payload; });
    builder.addCase(reset, () => ({}));
  },
});
export const { setMe, logout: signOut } = usersSlice.actions;
export const { reducer } = usersSlice;
"""
STORE = b"""import { configureStore } from '@reduxjs/toolkit';
import { reducer as usersReducer } from './users';
export const store = configureStore({ reducer: { users: usersReducer } });
"""
VIEW = b"""import { setMe, signOut, fetchMe } from './users';
import { useSelector } from 'react-redux';
export function View({ dispatch }) {
  dispatch(setMe(null));
  dispatch(signOut());
  dispatch(fetchMe());
  const setOther = (x) => x;
  setOther(1);
  return useSelector((state) => state.users.me);
}
"""
TOOLKIT = "scip-typescript npm @reduxjs/toolkit 1.8.3 dist/`index.d.ts`/"
APP = "scip-typescript npm app 1.0.0 src/`users.ts`/"
SCRIPT_READY = READY and importlib.util.find_spec("tree_sitter_typescript")
U, S, V = "src/users.ts", "src/store.ts", "src/view.ts"


@unittest.skipUnless(SCRIPT_READY, "tree-sitter grammars are not installed")
class ToolkitTests(unittest.TestCase):
    def setUp(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        self.sources = {U: SLICE, S: STORE, V: VIEW}
        references = {
            (U, "createAsyncThunk(", 0, 0): TOOLKIT + "createAsyncThunk().",
            (U, "createAction(", 0, 0): TOOLKIT + "createAction().",
            (U, "createSlice(", 0, 0): TOOLKIT + "createSlice().",
            (U, "fetchMe.fulfilled", 0, 0): APP + "fetchMe.",
            (U, "reset, ()", 0, 0): APP + "reset.",
            (U, "usersSlice.actions", 0, 0): APP + "usersSlice.",
            (U, "usersSlice;", 0, 0): APP + "usersSlice.",
            (S, "configureStore(", 0, 0): TOOLKIT + "configureStore().",
            # scip-typescript gives destructured exports and renamed
            # imports local symbols only.
            (S, "usersReducer }", 0, 0): "local 1",
            (V, "setMe(", 0, 0): "local 2",
            (V, "signOut(", 0, 0): "local 3",
            (V, "fetchMe(", 0, 0): APP + "fetchMe.",
        }
        definitions = {
            (U, "fetchMe =", 0, 0): APP + "fetchMe.",
            (U, "reset =", 0, 0): APP + "reset.",
            (U, "usersSlice =", 0, 0): APP + "usersSlice.",
            (U, "setMe,", 0, 0): "local 4",
            (U, "signOut }", 0, 0): "local 5",
            (U, "reducer }", 0, 0): "local 6",
        }
        self.index = _Index(self.sources, references, definitions)
        self.trees = {
            f: make_parser("typescript", ".ts").parse(c)
            for f, c in self.sources.items()
        }

    @staticmethod
    def resolve(file, specifier):
        return {"./users": U}.get(specifier)

    def test_creators_and_thunks_link_to_case_reducers(self):
        toolkit = store_actions.Toolkit(self.resolve)
        for file, content in self.sources.items():
            toolkit.read(file, self.trees[file], content, self.index, "typescript")
        self.assertTrue(toolkit.finish())
        found = []
        for file, content in self.sources.items():
            found += toolkit.endpoints(
                file, self.trees[file], content, self.index, "r", (), "typescript"
            )[0]
        self.assertEqual(
            sorted((e.role, e.destination, e.file, e.line) for e in found),
            [
                ("consume", "app/reset", U, 13),
                ("consume", "users/fetchMe/fulfilled", U, 12),
                ("consume", "users/logout", U, 9),
                ("consume", "users/setMe", U, 8),
                # The thunk's payload creator sends what its actions carry.
                ("publish", "users/fetchMe/fulfilled", U, 2),
                ("publish", "users/fetchMe/fulfilled", V, 6),
                ("publish", "users/fetchMe/pending", V, 6),
                ("publish", "users/fetchMe/rejected", U, 2),
                ("publish", "users/fetchMe/rejected", V, 6),
                ("publish", "users/logout", V, 5),
                ("publish", "users/setMe", V, 4),
            ],
        )

    def test_slice_reducer_writes_its_store_key(self):
        facts = store_slices.Facts()
        for file, content in self.sources.items():
            facts.read(file, self.trees[file], content, self.index, self.resolve)
        facts.finish()
        found = []
        for file, content in self.sources.items():
            found += store_slices.endpoints(
                file, self.trees[file], content, self.index, "r", (), facts, "."
            )[0]
        self.assertEqual(
            sorted((e.role, e.destination, e.file, e.line) for e in found),
            [
                ("consume", ".:users.me", V, 9),
                ("publish", ".:users", U, 4),
                ("publish", ".:users", U, 13),
                ("publish", ".:users.me", U, 8),
                ("publish", ".:users.me", U, 9),
                ("publish", ".:users.me", U, 12),
            ],
        )


if __name__ == "__main__":
    unittest.main()


WRAPPER = b"""import { buildCreateSlice, asyncThunkCreator } from '@reduxjs/toolkit';
export const createAppSlice = buildCreateSlice({ creators: { asyncThunk: asyncThunkCreator } });
"""
APP_SLICE = b"""import { createAppSlice } from './wrapper';
const counter = createAppSlice({
  name: 'counter',
  initialState: 0,
  reducers: { increment: (state) => state + 1 },
});
export const { increment } = counter.actions;
export function bump(dispatch) { dispatch(increment()); }
"""
W, C = "src/wrapper.ts", "src/counter.ts"


@unittest.skipUnless(SCRIPT_READY, "tree-sitter grammars are not installed")
class WrappedToolkitTests(unittest.TestCase):
    def test_slices_made_by_an_apps_own_create_slice(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        sources = {W: WRAPPER, C: APP_SLICE}
        own = "scip-typescript npm app 1.0.0 src/`wrapper.ts`/createAppSlice."
        counter = "scip-typescript npm app 1.0.0 src/`counter.ts`/counter."
        index = _Index(
            sources,
            {
                (W, "buildCreateSlice(", 0, 0): TOOLKIT + "buildCreateSlice().",
                (C, "createAppSlice(", 0, 0): own,
                (C, "counter.actions", 0, 0): counter,
                (C, "increment()", 0, 0): "local 1",
            },
            {
                (W, "createAppSlice =", 0, 0): own,
                (C, "counter =", 0, 0): counter,
                (C, "increment }", 0, 0): "local 2",
            },
        )
        trees = {
            f: make_parser("typescript", ".ts").parse(c) for f, c in sources.items()
        }
        toolkit = store_actions.Toolkit(lambda f, m: None)
        for file, content in sources.items():
            toolkit.read_aliases(file, trees[file], content, index)
        for file, content in sources.items():
            toolkit.read(file, trees[file], content, index, "typescript")
        toolkit.finish()
        found = []
        for file, content in sources.items():
            found += toolkit.endpoints(
                file, trees[file], content, index, "r", (), "typescript"
            )[0]
        self.assertEqual(
            sorted((e.role, e.destination, e.line) for e in found),
            [("consume", "counter/increment", 5), ("publish", "counter/increment", 8)],
        )


POSTS = b"""import { createSlice } from '@reduxjs/toolkit';
const postsSlice = createSlice({
  name: 'posts',
  initialState: { items: [] },
  reducers: {
    added(state, action) { state.items.push(action.payload); },
  },
});
export default postsSlice.reducer;
"""
POSTS_STORE = b"""import { configureStore } from '@reduxjs/toolkit';
import postsReducer from './posts';
export const store = configureStore({ reducer: { posts: postsReducer } });
export type RootState = ReturnType<typeof store.getState>;
"""
P, PS = "src/posts.ts", "src/store.ts"


@unittest.skipUnless(SCRIPT_READY, "tree-sitter grammars are not installed")
class DefaultExportedReducerTests(unittest.TestCase):
    def test_store_key_of_a_default_imported_slice_reducer(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        sources = {P: POSTS, PS: POSTS_STORE}
        posts = "scip-typescript npm app 1.0.0 src/`posts.ts`/"
        store = "scip-typescript npm app 1.0.0 src/`store.ts`/"
        references = {
            (P, "createSlice(", 0, 0): TOOLKIT + "createSlice().",
            (P, "postsSlice.reducer", 0, 0): posts + "postsSlice.",
            (PS, "configureStore(", 0, 0): TOOLKIT + "configureStore().",
            # scip-typescript resolves a default import of `slice.reducer`
            # to the library property the value has the type of.
            (PS, "postsReducer }", 0, 0): TOOLKIT + "Slice#reducer.",
        }
        definitions = {
            (P, "postsSlice =", 0, 0): posts + "postsSlice.",
            (PS, "RootState =", 0, 0): store + "RootState#",
        }
        index = _Index(sources, references, definitions)
        trees = {
            f: make_parser("typescript", ".ts").parse(c) for f, c in sources.items()
        }
        facts = store_slices.Facts()
        resolve = {"./posts": P}.get
        for file, content in sources.items():
            facts.read(file, trees[file], content, index, lambda f, s: resolve(s))
        facts.finish()
        found = []
        for file, content in sources.items():
            found += store_slices.endpoints(
                file, trees[file], content, index, "r", (), facts, "."
            )[0]
        self.assertEqual(
            sorted((e.role, e.destination, e.file, e.line) for e in found),
            [
                ("publish", ".:posts", P, 2),
                ("publish", ".:posts.items", P, 6),
            ],
        )
