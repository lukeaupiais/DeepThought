"""A member the checker types only by an interface or through a spread
reads from the object literal the code builds: ``config.api.prefix`` of a
module exporting ``{...config}``, where ``config: Config = {api: {prefix:
'/api'}}``, is "/api". A later property or a spread the code fixes wins;
a spread it does not fix may hold the member, and code may write it:
the member then has no value."""

import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.adapters.languages.typescript import facts as ts_facts
from typescript_ready import needs_typescript

CONFIG = """interface Config {
  api: { prefix: string };
  name: string;
}
const config: Config = {
  api: { prefix: '/api' },
  name: 'one',
};
declare const other: Config;
export const unknown = { ...other, kept: '/kept' };
export default {
  ...config,
  name: 'two',
};
const style: { width: string; height: string } = { width: '1px', height: '2px' };
if (Math.random() > 0.5) style.width = '100%';
export const shown = style;
const plain = { a: '/a', b: '/b' };
plain.b += '/more';
export { plain };
"""
USE = """import config, { unknown, shown, plain } from './config';
export const a = config.api.prefix;
export const b = config.name;
export const c = unknown.api.prefix;
export const d = unknown.kept;
export const e = shown.width;
export const f = shown.height;
export const g = plain.a;
export const h = plain.b;
"""


@needs_typescript
class SpreadObjectMemberTests(unittest.TestCase):
    def test_members_read_from_the_built_object(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config.ts").write_text(CONFIG)
            (root / "use.ts").write_text(USE)
            facts = ts_facts.collect(root, ["config.ts", "use.ts"])
        values = facts.values.get("use.ts", {})
        content = USE.encode()
        found = {content[s:e].decode(): v for (s, e), v in values.items()}
        self.assertEqual(found.get("config.api.prefix"), "/api")
        self.assertEqual(found.get("config.name"), "two")
        # A spread of an object the code does not build: unknown.
        self.assertNotIn("unknown.api.prefix", found)
        self.assertEqual(found.get("unknown.kept"), "/kept")
        # A member code writes has no one value; the others keep theirs.
        self.assertNotIn("shown.width", found)
        self.assertEqual(found.get("shown.height"), "2px")
        self.assertEqual(found.get("plain.a"), "/a")
        self.assertNotIn("plain.b", found)


if __name__ == "__main__":
    unittest.main()
