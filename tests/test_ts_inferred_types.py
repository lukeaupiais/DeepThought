"""The compiler infers a value's type through the standard library's
Promise and utility types: what an awaited call of a repository function
gives is that function's declared result."""

import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.adapters.languages.typescript import facts as ts_facts
from typescript_ready import needs_typescript

ITEMS = """export interface Item { id: string; }
export async function loadItems(): Promise<Item[]> {
  return [];
}
"""
SEND = """import { loadItems } from './items';
export async function send() {
  const items = await loadItems();
  return JSON.stringify(items);
}
"""


@needs_typescript
class InferredTypeTests(unittest.TestCase):
    def test_an_awaited_calls_result_has_the_functions_type(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "items.ts").write_text(ITEMS)
            (root / "send.ts").write_text(SEND)
            facts = ts_facts.collect(root, ["items.ts", "send.ts"])
        content = SEND.encode()
        found = {
            content[s:e].decode(): [t[1] for t in types]
            for (s, e), types in facts.types.get("send.ts", {}).items()
        }
        self.assertEqual(found, {"items": ["Item"]})
