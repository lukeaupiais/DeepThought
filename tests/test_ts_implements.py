"""A class implementing an interface through a type alias or a mapped type:
the TypeScript checker gives it the interface's members, so each member
DISPATCHES_TO the class method of its name (ts_implements)."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.adapters.languages.typescript import modules as ts_modules
from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool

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

class Pinger {
  ping(): void {}
}

// getUser is its own; ping it inherits, and a call through Server.ping
// runs it too.
export class Inheriting extends Pinger implements Server {
  async getUser(id: string): Promise<string> {
    return id;
  }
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
        # helper is no member of Server; Partial<Server> gives ping; the
        # ping Inheriting inherits from Pinger implements Server's.
        self.assertEqual(
            dispatches,
            [
                ("Server.getUser", "Inheriting.getUser", rule, "resolved"),
                ("Server.getUser", "ServerImpl.getUser", rule, "resolved"),
                ("Server.ping", "Partly.ping", rule, "resolved"),
                ("Server.ping", "Pinger.ping", rule, "resolved"),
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


# Providers bound to tokens, and the places that inject them by token. A
# decorator factory stands in for the framework's.
INJECTION = """\
import { Inject } from "@nestjs/common";

export interface Mailer { send(to: string): void; }
export interface Queue { push(job: string): void; }
export interface Cache { get(key: string): string; }

export const QUEUE = Symbol("QUEUE");
export const MAILER = "MAILER";

export class SmtpMailer { send(to: string): void {} }
export class RedisQueue { push(job: string): void {} }
export class DiskCache { get(key: string): string { return key; } }
export class Other { send(to: string): void {} }

export const providers = [
  { provide: MAILER, useClass: SmtpMailer },
  { provide: QUEUE, useClass: RedisQueue },
  { provide: "CACHE", useClass: DiskCache },
  { provide: "UNUSED", useClass: Other },
];

export class Signup {
  constructor(
    @Inject("MAILER") private readonly mailer: Mailer,
    @Inject(QUEUE) private readonly queue: Queue,
  ) {}

  @Inject(MAILER) other!: Queue;
}
"""

# A dependency injection framework's Inject, re-exported as frameworks do.
FRAMEWORK = {
    "node_modules/@nestjs/common/package.json": (
        '{"name": "@nestjs/common", "types": "index.d.ts"}'
    ),
    "node_modules/@nestjs/common/index.d.ts": 'export * from "./inject";\n',
    "node_modules/@nestjs/common/inject.d.ts": (
        "export declare function Inject(token: unknown): any;\n"
    ),
    "src/local.ts": (
        "export function Inject(token: unknown): any { return () => undefined; }\n"
    ),
    # A decorator of the project's own, named like the framework's.
    "src/reader.ts": (
        'import { Inject } from "./local";\n'
        'import type { Cache } from "./app";\n'
        "export class Reader {\n"
        '  constructor(@Inject("CACHE") private readonly cache: Cache) {}\n'
        "}\n"
    ),
}


class DependencyProviderTests(unittest.TestCase):
    def test_an_injected_token_dispatches_to_its_provider_class(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src").mkdir()
            (root / "src/app.ts").write_text(INJECTION)
            for name, text in FRAMEWORK.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text)
            (root / "tsconfig.json").write_text(
                '{"compilerOptions": {"strict": true, "target": "es2020", '
                '"experimentalDecorators": true}}'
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
        rule = "typescript.checker-di-provider"
        # A string token matches the const holding it; a Symbol token its
        # declaration. CACHE is injected only by a decorator of the
        # project's own, which is not the framework's Inject, and the mailer
        # injected as a Queue does not fit it.
        self.assertEqual(
            dispatches,
            [
                ("Mailer.send", "SmtpMailer.send", rule),
                ("Queue.push", "RedisQueue.push", rule),
            ],
        )


if __name__ == "__main__":
    unittest.main()


# Functions an object literal holds, read back through a generic function
# and a mapped type, and called through the properties.
ACTIONS = """\
export function patchChannel(id: string) { return id; }
export const removeChannel = (id: string) => id;
"""
BIND = """\
export type Bound<M> = { [K in keyof M]: M[K] };
export function bindAll<M>(m: M): Bound<M> { return m as Bound<M>; }
"""
CONNECTED = """\
import { patchChannel, removeChannel } from "./actions";
import { bindAll } from "./bind";
export function actions() {
  return bindAll({ patchChannel, remove: removeChannel });
}
export type Actions = ReturnType<typeof actions>;
"""
MODAL = """\
import type { Actions } from "./connected";
export class Modal {
  constructor(private props: { actions: Actions }) {}
  save() {
    this.props.actions.patchChannel("x");
    const { actions } = this.props;
    return actions.remove("y");
  }
  other(o: { patchChannel(id: string): string }) {
    return o.patchChannel("z");
  }
}
"""


@unittest.skipUnless(
    importlib.util.find_spec("tree_sitter_typescript") and _compiler(),
    "the typescript grammar, node and the pinned TypeScript are required",
)
class CheckerPropertyCallTests(unittest.TestCase):
    def test_a_call_through_a_property_holding_a_function_calls_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src").mkdir()
            for name, text in (
                ("actions", ACTIONS),
                ("bind", BIND),
                ("connected", CONNECTED),
                ("modal", MODAL),
            ):
                (root / f"src/{name}.ts").write_text(text)
            (root / "tsconfig.json").write_text(
                '{"compilerOptions": {"strict": true, "target": "es2020"}}'
            )
            output = asyncio.run(
                TreeSitterTool(directory).analyze(
                    "r", languages={"typescript"}, scip_indexes=()
                )
            )
        calls = sorted(
            (
                r.source_match["qualified_name"].split("::")[2],
                r.target_match["qualified_name"].split("::")[2],
                r.properties["line"],
            )
            for r in output.relationships
            if r.type == "CALLS"
            and r.properties["rule_id"] == "typescript.checker-property-call"
        )
        # A parameter's own type holds no function: other links nothing.
        self.assertEqual(
            calls,
            [
                ("Modal.save", "patchChannel", 5),
                ("Modal.save", "removeChannel", 7),
            ],
        )
