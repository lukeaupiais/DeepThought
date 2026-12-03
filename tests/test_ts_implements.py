"""A class implementing an interface through a type alias or a mapped type:
the TypeScript checker gives it the interface's members, so each member
DISPATCHES_TO the class method of its name (ts_implements)."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought import ts_modules
from deepthought.analysis_tools import TreeSitterTool

API = """export interface Server {
  getUser(id: string): Promise<string>;
  ping(): void;
}
export type WithContext<T> = {
  [K in keyof T]: T[K] extends (...args: infer A) => infer R
    ? (ctx: object, ...args: A) => R
    : never;
};
"""

IMPL = """import { Server, WithContext } from "./api";

type Traced = WithContext<Server>;

export class ServerImpl implements Traced {
  async getUser(ctx: object, id: string): Promise<string> {
    return id;
  }
  ping(ctx: object): void {}
  helper(): void {}
}

export class Partly implements Partial<Server> {
  ping(): void {}
}
"""

CLIENT = """import { Server } from "./api";

export function show(server: Server) {
  return server.getUser("x");
}
"""


def _compiler():
    try:
        ts_modules.locate_typescript()
    except ts_modules.TypeScriptUnavailable:
        return False
    return True


@unittest.skipUnless(
    importlib.util.find_spec("tree_sitter_typescript") and _compiler(),
    "the typescript grammar, node and the pinned TypeScript are required",
)
class CheckerImplementationTests(unittest.TestCase):
    def test_members_through_aliases_and_mapped_types_dispatch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src").mkdir()
            (root / "src/api.ts").write_text(API)
            (root / "src/impl.ts").write_text(IMPL)
            (root / "src/client.ts").write_text(CLIENT)
            (root / "tsconfig.json").write_text(
                '{"compilerOptions": {"strict": true, "target": "es2020"}}'
            )
            output = asyncio.run(
                TreeSitterTool(directory).analyze(
                    "r", languages={"typescript"}, scip_indexes=()
                )
            )
        dispatches = sorted(
            (
                r.source_match["qualified_name"].split("::")[2],
                r.target_match["qualified_name"].split("::")[2],
                r.properties["rule_id"],
                r.properties["evidence_type"],
            )
            for r in output.relationships
            if r.type == "DISPATCHES_TO"
        )
        rule = "typescript.checker-implementation"
        # helper is no member of Server; Partial<Server> gives ping.
        self.assertEqual(
            dispatches,
            [
                ("Server.getUser", "ServerImpl.getUser", rule, "resolved"),
                ("Server.ping", "Partly.ping", rule, "resolved"),
                ("Server.ping", "ServerImpl.ping", rule, "resolved"),
            ],
        )


STORE = """export interface Store {
  get(key: string): string;
  put(key: string, value: string): void;
}
export type Clock = { now(): number };
"""

MEMORY = """export class Base {
  put(key: string, value: string): void {}
}
export class MemoryStore extends Base {
  get(key: string): string { return key; }
  size(): number { return 0; }
}
export class SystemClock {
  now(): number { return 0; }
}
export class Unused {
  get(key: string): string { return key; }
  put(key: string, value: string): void {}
}
"""

WIRING = """import { Store, Clock } from "./store";
import { MemoryStore, SystemClock } from "./memory";

function serve(store: Store, clock?: Clock) {
  return store.get("x") + clock?.now();
}
export function main(): Store {
  const clock = new SystemClock();
  serve(new MemoryStore(), clock);
  return new MemoryStore();
}
"""


@unittest.skipUnless(
    importlib.util.find_spec("tree_sitter_typescript") and _compiler(),
    "the typescript grammar, node and the pinned TypeScript are required",
)
class CheckerConversionTests(unittest.TestCase):
    def test_a_class_value_converted_to_an_interface_dispatches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src").mkdir()
            (root / "src/store.ts").write_text(STORE)
            (root / "src/memory.ts").write_text(MEMORY)
            (root / "src/wiring.ts").write_text(WIRING)
            (root / "tsconfig.json").write_text(
                '{"compilerOptions": {"strict": true, "target": "es2020"}}'
            )
            output = asyncio.run(
                TreeSitterTool(directory).analyze(
                    "r", languages={"typescript"}, scip_indexes=()
                )
            )
        dispatches = sorted(
            (
                r.source_match["qualified_name"].split("::")[2],
                r.target_match["qualified_name"].split("::")[2],
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type == "DISPATCHES_TO"
        )
        rule = "typescript.checker-conversion"
        # MemoryStore's inherited put counts; Unused is never converted.
        self.assertEqual(
            dispatches,
            [
                ("Clock.now", "SystemClock.now", rule),
                ("Store.get", "MemoryStore.get", rule),
                ("Store.put", "Base.put", rule),
            ],
        )


if __name__ == "__main__":
    unittest.main()
