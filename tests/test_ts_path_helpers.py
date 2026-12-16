"""A call of a function with parameters that returns one expression folds
when that expression holds known text: each plain parameter has the value
of its argument at the call, unknown text where the argument has none. Path
helpers kept in a const object (``user.get: (id) => `/users/${id}` ``) or
as const functions name their paths at every call."""

import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.adapters.languages.typescript import facts as ts_facts
from typescript_ready import needs_typescript

PATHS = """const BASE = '/api';
export const UserPaths = {
  list: () => `${BASE}/users`,
  get: (id: string) => `${BASE}/users/${id}`,
  child(id: string, part: string) {
    return `${BASE}/users/${id}/${part}`;
  },
};
export const joined = (path: string) => BASE + path;
export const same = (text: string) => text;
"""
USE = """import { UserPaths, joined, same } from './paths';
declare const id: string;
export const a = UserPaths.get(id);
export const b = UserPaths.child(id, 'posts');
export const c = joined('/teams');
export const d = same(id);
"""


@needs_typescript
class PathHelperTests(unittest.TestCase):
    def test_path_helpers_fold_at_their_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "paths.ts").write_text(PATHS)
            (root / "use.ts").write_text(USE)
            facts = ts_facts.collect(root, ["paths.ts", "use.ts"])
        values = facts.values.get("use.ts", {})
        content = USE.encode()
        found = {content[s:e].decode(): v for (s, e), v in values.items()}
        self.assertEqual(found.get("UserPaths.get(id)"), "/api/users/\x00")
        self.assertEqual(
            found.get("UserPaths.child(id, 'posts')"), "/api/users/\x00/posts"
        )
        self.assertEqual(found.get("joined('/teams')"), "/api/teams")
        # Nothing known: no value.
        self.assertNotIn("same(id)", found)


if __name__ == "__main__":
    unittest.main()
