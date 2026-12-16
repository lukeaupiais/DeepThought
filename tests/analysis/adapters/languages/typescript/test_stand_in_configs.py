"""A tsconfig that extends a configuration a framework generates (absent
from the repository) still resolves the path aliases its imports show:
the compiler facts read a stand-in with those aliases in its place."""

from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.adapters.languages.typescript import facts as ts_facts
from deepthought.analysis.tools.scip.indexers import stand_in_configs
from typescript_ready import needs_typescript

TYPES = "export interface Item { id: number }\n"
FILES = {
    "web/tsconfig.json": '{"extends": "./.generated/tsconfig.json"}',
    "web/package.json": '{"name": "web"}',
    "web/src/types/item.ts": TYPES,
    "web/src/types/order.ts": "export interface Order { id: number }\n",
    "web/src/types/user.ts": "export interface User { id: number }\n",
    "web/src/api.ts": """import type { Item } from "~/types/item";
import type { Order } from "~/types/order";
import type { User } from "~/types/user";
declare const http: { get<T>(url: string): T };
export const item = () => http.get<Item>("/items/1");
export const order = () => http.get<Order>("/orders/1");
export const user = () => http.get<User>("/users/1");
""",
}


@needs_typescript
class StandInConfigTest(unittest.TestCase):
    def test_aliases_the_imports_show_resolve(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in FILES.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            stand_ins = stand_in_configs(root)
            files = [f for f in FILES if f.endswith(".ts")]
            without = ts_facts.collect(root, files)
            facts = ts_facts.collect(root, files, stand_ins=stand_ins)
        self.assertEqual(list(stand_ins), ["web/.generated/tsconfig.json"])
        self.assertEqual(
            stand_ins["web/.generated/tsconfig.json"]["compilerOptions"]["paths"],
            {"~/*": [f"{root.resolve()}/web/src/*"]},
        )
        resolved = lambda found: sorted(  # noqa: E731
            target
            for (file, _), target in found.modules.items()
            if file == "web/src/api.ts"
        )
        self.assertEqual(resolved(without), [])
        self.assertEqual(
            resolved(facts),
            [
                "web/src/types/item.ts",
                "web/src/types/order.ts",
                "web/src/types/user.ts",
            ],
        )


if __name__ == "__main__":
    unittest.main()
