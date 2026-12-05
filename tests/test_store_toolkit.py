"""Redux Toolkit's generated actions: slice case reducers, createAction
creators and createAsyncThunk thunks, linked to the calls making them, and
slice reducers placed in the store by name."""

import importlib.util
import unittest

from deepthought.service_contracts import store_actions, store_slices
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
        from deepthought.syntax import make_parser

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
                ("publish", "users/fetchMe/fulfilled", V, 6),
                ("publish", "users/fetchMe/pending", V, 6),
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
            [("consume", ".:users", V, 9), ("publish", ".:users", U, 4)],
        )


if __name__ == "__main__":
    unittest.main()
