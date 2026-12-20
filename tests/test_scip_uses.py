"""Uses other than calls, from SCIP references
(deepthought.analysis.tools.scip.uses)."""

import asyncio
import importlib.util
import shutil
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.scip import indexers
from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool

PYTHON = """\
class Item:
    def __init__(self):
        self.price = 0


def handler(x):
    return x


HANDLERS = {"a": handler}


def update(item: Item):
    item.price = 3
    item.price += 1
    handler(item)
    return item.price


class Special(Item):
    pass


class Store[T]:
    pass


class Bound(Store[Item]):
    pass
"""

GO = """\
package shop

type Item struct {
	Price int
}

func handler(x int) int { return x }

var handlers = map[string]func(int) int{"a": handler}

func update(item *Item) int {
	item.Price = 3
	handler(item.Price)
	return item.Price
}

func make() Item {
	return Item{Price: 1}
}
"""


def _edges(root, languages):
    report = indexers.index_workspace(
        root, Path(root).parent / "out", languages=languages
    )
    assert not indexers.failed_files(report), report
    indexes = indexers.ingest_indexed(report, "r", root)
    output = asyncio.run(
        TreeSitterTool(root).analyze(
            "r", languages=list(languages), scip_indexes=indexes
        )
    )
    names = {
        n.properties["qualified_name"]: n.properties.get("name")
        or n.properties.get("path")
        for n in output.nodes
    }
    edges = {
        (
            r.type,
            names.get(r.source_match["qualified_name"], "?"),
            names.get(r.target_match["qualified_name"], "?"),
        ): r.properties
        for r in output.relationships
        if r.type
        in {
            "USES_TYPE",
            "REFERENCES_FUNCTION",
            "READS_FIELD",
            "WRITES_FIELD",
            "READS_VALUE",
            "WRITES_VALUE",
            "COPIES_FIELD",
            "DISPATCHES_TO",
            "CONTAINS",
            "DEFINES",
        }
    }
    return output, edges


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-python"])
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-python and the scip extra",
)
class PythonUsesTest(unittest.TestCase):
    def test_types_function_values_and_fields_become_edges(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            root.mkdir()
            (root / "shop.py").write_text(PYTHON)
            output, edges = _edges(root, ("python",))
            self.assertIn(("USES_TYPE", "update", "Item"), edges)
            # The dict entry passes the function; the call is a CALLS edge.
            # The module-level value holding it is the reference's source.
            value = edges[("REFERENCES_FUNCTION", "HANDLERS", "handler")]
            self.assertEqual((value["line"], value["sites"]), (10, 1))
            self.assertEqual(value["rule_id"], "scip.use-function-value")
            self.assertEqual(value["evidence_type"], "resolved")
            self.assertTrue(value["producer"].startswith("scip-python@"))
            self.assertNotIn(("REFERENCES_FUNCTION", "update", "handler"), edges)
            self.assertEqual(
                edges[("WRITES_FIELD", "update", "Item.price")]["sites"], 2
            )
            self.assertEqual(edges[("READS_FIELD", "update", "Item.price")]["sites"], 1)
            self.assertIn(("CONTAINS", "Item", "Item.price"), edges)
            # A named base is the INHERITS_FROM edge's, not a type use; the
            # type arguments a base is given are the class's uses.
            self.assertNotIn(("USES_TYPE", "Special", "Item"), edges)
            self.assertIn(("USES_TYPE", "Bound", "Item"), edges)
            self.assertNotIn(("USES_TYPE", "Bound", "Store"), edges)
            self.assertNotIn(("USES_TYPE", "shop.py", "Item"), edges)
            self.assertEqual(output.metadata.custom_metrics["scip_fields"], 1)


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-go"])
    and shutil.which("go")
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-go, Go and the scip extra",
)
class GoUsesTest(unittest.TestCase):
    def test_keyed_literal_and_assignment_write_a_field(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            root.mkdir()
            (root / "go.mod").write_text("module example.com/shop\n\ngo 1.21\n")
            (root / "shop.go").write_text(GO)
            _, edges = _edges(root, ("go",))
            self.assertIn(("USES_TYPE", "update", "Item"), edges)
            self.assertIn(("USES_TYPE", "make", "Item"), edges)
            self.assertIn(("REFERENCES_FUNCTION", "handlers", "handler"), edges)
            self.assertNotIn(("REFERENCES_FUNCTION", "update", "handler"), edges)
            self.assertIn(("WRITES_FIELD", "update", "Item.Price"), edges)
            self.assertEqual(edges[("READS_FIELD", "update", "Item.Price")]["sites"], 2)
            self.assertIn(("WRITES_FIELD", "make", "Item.Price"), edges)
            self.assertIn(("CONTAINS", "Item", "Item.Price"), edges)


class ModuleValueUsesTest(unittest.TestCase):
    """A module-level value (a schema object, a constant, a registry) is a
    node its readers and writers link to, in every focus language."""

    @unittest.skipUnless(
        indexers.locate(indexers.INDEXERS["scip-typescript"])
        and importlib.util.find_spec("google.protobuf"),
        "Install scip-typescript and the scip extra",
    )
    def test_typescript_consts_and_lets(self):
        files = {
            "package.json": '{"name": "app"}',
            "tsconfig.json": '{"compilerOptions": {"strict": true}}',
            "schema.ts": (
                "export class Schema { constructor(public d: object) {} }\n"
                "export const jobSchema = new Schema({ name: 1 });\n"
                "export let counter = 0;\n"
                "export const make = () => jobSchema;\n"
            ),
            "use.ts": (
                "import { jobSchema, counter } from './schema';\n"
                "import * as s from './schema';\n"
                "export function f() { s.counter; return jobSchema; }\n"
                "export function g() { return counter; }\n"
            ),
        }
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            for path, text in files.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)
            output, edges = _edges(root, ("typescript",))
        self.assertIn(("DEFINES", "schema.ts", "jobSchema"), edges)
        self.assertEqual(
            edges[("DEFINES", "schema.ts", "jobSchema")]["rule_id"],
            "scip.value-definition",
        )
        read = edges[("READS_VALUE", "f", "jobSchema")]
        self.assertEqual((read["line"], read["rule_id"]), (3, "scip.use-value-read"))
        self.assertIn(("READS_VALUE", "make", "jobSchema"), edges)
        self.assertIn(("READS_VALUE", "f", "counter"), edges)
        self.assertIn(("READS_VALUE", "g", "counter"), edges)
        # A function held in a const is the parsed Function, not a value.
        values = sorted(
            n.properties["name"] for n in output.nodes if n.labels[0] == "Value"
        )
        self.assertEqual(values, ["counter", "jobSchema"])
        self.assertEqual(output.metadata.custom_metrics["scip_values"], 2)

    @unittest.skipUnless(
        indexers.locate(indexers.INDEXERS["scip-python"])
        and importlib.util.find_spec("google.protobuf"),
        "Install scip-python and the scip extra",
    )
    def test_python_module_assignments(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            root.mkdir()
            (root / "conf.py").write_text(
                "LIMIT = 10\nNAMES = ['a']\n\n\ndef reset():\n    NAMES.clear()\n"
            )
            (root / "use.py").write_text(
                "from conf import LIMIT\nimport conf\n\n\ndef go():\n"
                "    conf.NAMES = []\n"
                "    return LIMIT\n"
            )
            _, edges = _edges(root, ("python",))
        self.assertIn(("DEFINES", "conf.py", "LIMIT"), edges)
        self.assertIn(("READS_VALUE", "go", "LIMIT"), edges)
        self.assertIn(("READS_VALUE", "reset", "NAMES"), edges)
        self.assertIn(("WRITES_VALUE", "go", "NAMES"), edges)
        # The import names the value; the import edge covers it.
        self.assertNotIn(("READS_VALUE", "use.py", "LIMIT"), edges)

    @unittest.skipUnless(
        indexers.locate(indexers.INDEXERS["scip-go"])
        and shutil.which("go")
        and importlib.util.find_spec("google.protobuf"),
        "Install scip-go, Go and the scip extra",
    )
    def test_go_package_vars_and_consts(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            root.mkdir()
            (root / "go.mod").write_text("module example.com/v\n\ngo 1.21\n")
            (root / "v.go").write_text(
                'package v\n\nconst Max = 3\n\nvar Names = []string{"a"}\n\n'
                "func F() int { Names = nil; return Max }\n"
            )
            _, edges = _edges(root, ("go",))
        self.assertIn(("READS_VALUE", "F", "Max"), edges)
        self.assertIn(("WRITES_VALUE", "F", "Names"), edges)
        self.assertIn(("DEFINES", "v.go", "Names"), edges)


class CalledValuesTest(unittest.TestCase):
    """Calling what a module value or a field holds (a function a factory
    made) reads that value or field; calling a declared function stays the
    call's alone."""

    def _write(self, scratch, files):
        root = Path(scratch) / "work"
        for path, text in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text)
        return root

    @unittest.skipUnless(
        indexers.locate(indexers.INDEXERS["scip-typescript"])
        and importlib.util.find_spec("google.protobuf"),
        "Install scip-typescript and the scip extra",
    )
    def test_typescript(self):
        files = {
            "package.json": '{"name": "app"}',
            "tsconfig.json": '{"compilerOptions": {"strict": true}}',
            "make.ts": (
                "export function decorate(n: string) { return () => n; }\n"
                "export const Session = decorate('session');\n"
                "export function plain() { return 1; }\n"
                "export class Box { run = decorate('box'); go() { return this.run(); } }\n"
            ),
            "use.ts": (
                "import { Session, plain } from './make';\n"
                "export function f() { plain(); return Session(); }\n"
            ),
        }
        with tempfile.TemporaryDirectory() as scratch:
            _, edges = _edges(self._write(scratch, files), ("typescript",))
        self.assertIn(("READS_VALUE", "f", "Session"), edges)
        self.assertIn(("READS_FIELD", "Box.go", "Box.run"), edges)
        self.assertNotIn(("REFERENCES_FUNCTION", "f", "plain"), edges)

    @unittest.skipUnless(
        indexers.locate(indexers.INDEXERS["scip-python"])
        and importlib.util.find_spec("google.protobuf"),
        "Install scip-python and the scip extra",
    )
    def test_python(self):
        files = {
            "make.py": (
                "def decorate(n):\n    return lambda: n\n\n\n"
                "session = decorate('session')\n\n\n"
                "def plain():\n    return 1\n"
            ),
            "use.py": (
                "from make import session, plain\n\n\n"
                "def f():\n    plain()\n    return session()\n"
            ),
        }
        with tempfile.TemporaryDirectory() as scratch:
            _, edges = _edges(self._write(scratch, files), ("python",))
        self.assertIn(("READS_VALUE", "f", "session"), edges)
        self.assertNotIn(("REFERENCES_FUNCTION", "f", "plain"), edges)

    @unittest.skipUnless(
        indexers.locate(indexers.INDEXERS["scip-go"])
        and shutil.which("go")
        and importlib.util.find_spec("google.protobuf"),
        "Install scip-go, Go and the scip extra",
    )
    def test_go(self):
        files = {
            "go.mod": "module example.com/v\n\ngo 1.21\n",
            "v.go": (
                "package v\n\nfunc decorate(n string) func() string "
                "{ return func() string { return n } }\n\n"
                'var Session = decorate("session")\n\n'
                "func Plain() int { return 1 }\n\n"
                "func F() string { Plain(); return Session() }\n"
            ),
        }
        with tempfile.TemporaryDirectory() as scratch:
            _, edges = _edges(self._write(scratch, files), ("go",))
        self.assertIn(("READS_VALUE", "F", "Session"), edges)
        self.assertNotIn(("REFERENCES_FUNCTION", "F", "Plain"), edges)


class ContainerHoldsTest(unittest.TestCase):
    """A function or type stored into a module-level or field container is
    held by the container, whose readers look it up by a key; passing it to
    any other call (``map(f, xs)``) holds nothing."""

    @unittest.skipUnless(
        indexers.locate(indexers.INDEXERS["scip-python"])
        and importlib.util.find_spec("google.protobuf"),
        "Install scip-python and the scip extra",
    )
    def test_python_dicts_lists_and_fields(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            root.mkdir()
            (root / "reg.py").write_text(
                "def a():\n    return 1\n\n\n"
                "def b():\n    return 2\n\n\n"
                "class Plugin:\n    pass\n\n\n"
                "HANDLERS = {}\n"
                "HANDLERS['a'] = a\n"
                "LIST = []\n"
                "LIST.append(b)\n\n\n"
                "class Registry:\n"
                "    def __init__(self):\n"
                "        self.items = {}\n"
                "        self.items.update({'p': Plugin})\n\n"
                "    def run(self, k):\n"
                "        return self.items[k]()\n\n\n"
                "def dispatch(k):\n"
                "    return HANDLERS[k]() + LIST[0]()\n\n\n"
                "def noise(xs):\n"
                "    return list(map(a, xs))\n"
            )
            _, edges = _edges(root, ("python",))
        self.assertIn(("REFERENCES_FUNCTION", "HANDLERS", "a"), edges)
        self.assertIn(("REFERENCES_FUNCTION", "LIST", "b"), edges)
        self.assertIn(("USES_TYPE", "Registry.items", "Plugin"), edges)
        self.assertIn(("READS_VALUE", "dispatch", "HANDLERS"), edges)
        self.assertIn(("READS_FIELD", "Registry.run", "Registry.items"), edges)
        self.assertIn(("REFERENCES_FUNCTION", "noise", "a"), edges)
        self.assertEqual(
            {k for k in edges if k[0] == "REFERENCES_FUNCTION" and k[2] == "a"},
            {
                ("REFERENCES_FUNCTION", "reg.py", "a"),
                ("REFERENCES_FUNCTION", "HANDLERS", "a"),
                ("REFERENCES_FUNCTION", "noise", "a"),
            },
        )

    @unittest.skipUnless(
        indexers.locate(indexers.INDEXERS["scip-typescript"])
        and importlib.util.find_spec("google.protobuf"),
        "Install scip-typescript and the scip extra",
    )
    def test_typescript_maps_records_and_arrays(self):
        files = {
            "package.json": '{"name": "app"}',
            "tsconfig.json": '{"compilerOptions": {"strict": true}}',
            "reg.ts": (
                "export function a() { return 1; }\n"
                "export class Plugin {}\n"
                "export const handlers = new Map<string, () => number>();\n"
                "handlers.set('a', a);\n"
                "export const table: Record<string, () => number> = {};\n"
                "table['a'] = a;\n"
                "export class Registry {\n"
                "  private plugins: object[] = [];\n"
                "  constructor() { this.plugins.push({ kind: Plugin }); }\n"
                "}\n"
                "export function noise(xs: number[]) { return xs.map(a); }\n"
            ),
        }
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            for path, text in files.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)
            _, edges = _edges(root, ("typescript",))
        self.assertIn(("REFERENCES_FUNCTION", "handlers", "a"), edges)
        self.assertIn(("REFERENCES_FUNCTION", "table", "a"), edges)
        self.assertIn(("USES_TYPE", "Registry.plugins", "Plugin"), edges)
        self.assertNotIn(("REFERENCES_FUNCTION", "xs", "a"), edges)

    @unittest.skipUnless(
        indexers.locate(indexers.INDEXERS["scip-go"])
        and shutil.which("go")
        and importlib.util.find_spec("google.protobuf"),
        "Install scip-go, Go and the scip extra",
    )
    def test_go_maps_slices_and_fields(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            root.mkdir()
            (root / "go.mod").write_text("module example.com/r\n\ngo 1.21\n")
            (root / "r.go").write_text(
                "package r\n\n"
                "func A() int { return 1 }\n\n"
                "func B() int { return 2 }\n\n"
                "var handlers = map[string]func() int{}\n\n"
                "var list []func() int\n\n"
                "type S struct{ m map[string]func() int }\n\n"
                "func init() {\n"
                '\thandlers["a"] = A\n'
                "\tlist = append(list, B)\n"
                "}\n\n"
                'func (s *S) Reg() { s.m["a"] = A }\n'
            )
            _, edges = _edges(root, ("go",))
        self.assertIn(("REFERENCES_FUNCTION", "handlers", "A"), edges)
        self.assertIn(("REFERENCES_FUNCTION", "list", "B"), edges)
        self.assertIn(("REFERENCES_FUNCTION", "S.m", "A"), edges)


class CallbackMembersTest(unittest.TestCase):
    """A function given to a member as the whole value of a keyed entry (a
    JSX attribute, an object literal property, a Go keyed element, a Python
    keyword argument) is what a call of that member can run: the member
    dispatches to it. Each value pairs with its own key, however many
    entries a line holds."""

    @unittest.skipUnless(
        indexers.locate(indexers.INDEXERS["scip-typescript"])
        and importlib.util.find_spec("google.protobuf"),
        "Install scip-typescript and the scip extra",
    )
    def test_typescript_attributes_and_object_properties(self):
        files = {
            "package.json": '{"name": "app"}',
            "tsconfig.json": (
                '{"compilerOptions": {"strict": true, "jsx": "preserve"}}'
            ),
            "child.tsx": (
                "export type Props = {\n"
                "  onSubmit: (t: string) => void;\n"
                "  onCancel?: () => void;\n"
                "};\n"
                "export function Child(props: Props) {\n"
                "  props.onSubmit('x');\n"
                "  return null;\n"
                "}\n"
                "export function open(hooks: Props) { hooks.onSubmit('y'); }\n"
            ),
            "parent.tsx": (
                "import {Child, open} from './child';\n"
                "export function save(t: string) {}\n"
                "export function close() {}\n"
                "export function onSubmit(t: string) {}\n"
                "export function Parent() {\n"
                "  open({onSubmit: save});\n"
                "  open({onSubmit});\n"
                "  return <Child onSubmit={save} onCancel={close}/>;\n"
                "}\n"
                "export function noise() { return [save].map((f) => f); }\n"
            ),
        }
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            for path, text in files.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)
            _, edges = _edges(root, ("typescript",))
        dispatched = {(k[1], k[2]) for k in edges if k[0] == "DISPATCHES_TO"}
        self.assertEqual(
            dispatched,
            {
                ("Props.onSubmit", "save"),
                ("Props.onSubmit", "onSubmit"),
                ("Props.onCancel", "close"),
            },
        )
        self.assertNotIn("line", edges[("DISPATCHES_TO", "Props.onSubmit", "save")])
        self.assertTrue(
            edges[("DISPATCHES_TO", "Props.onSubmit", "save")]["passed_at"].startswith(
                "parent.tsx:"
            )
        )

    @unittest.skipUnless(
        indexers.locate(indexers.INDEXERS["scip-go"])
        and shutil.which("go")
        and importlib.util.find_spec("google.protobuf"),
        "Install scip-go, Go and the scip extra",
    )
    def test_go_keyed_elements(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            root.mkdir()
            (root / "go.mod").write_text("module example.com/r\n\ngo 1.21\n")
            (root / "r.go").write_text(
                "package r\n\n"
                "type Hooks struct {\n"
                "\tOnSave func(string) error\n"
                "\tName   string\n"
                "}\n\n"
                "func Save(string) error { return nil }\n\n"
                "func Run(h Hooks) error { return h.OnSave(h.Name) }\n\n"
                'func Main() error { return Run(Hooks{OnSave: Save, Name: "n"}) }\n'
            )
            _, edges = _edges(root, ("go",))
        dispatched = {(k[1], k[2]) for k in edges if k[0] == "DISPATCHES_TO"}
        self.assertEqual(dispatched, {("Hooks.OnSave", "Save")})


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-typescript"])
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-typescript and the scip extra",
)
class SkippedFileUsesTest(unittest.TestCase):
    def test_uses_in_files_the_analysis_left_out_are_not_edges(self):
        # The index's project covers the whole tsconfig, a Next.js page in
        # route-group and dynamic-segment folders included; the analysis
        # skips the page, whose uses then have no File to start from.
        page = "src/(all)/[slug]/index.tsx"
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            for name, text in {
                "package.json": '{"name": "w", "version": "1.0.0"}',
                "tsconfig.json": (
                    '{"compilerOptions": {"strict": true, "module": "esnext",'
                    ' "moduleResolution": "bundler", "jsx": "preserve"},'
                    ' "include": ["src"]}'
                ),
                "src/a.ts": (
                    "export interface Props { slug: string }\n"
                    "export function helper(p: Props) { return p.slug; }\n"
                ),
                page: (
                    'import { Props, helper } from "../../a";\n'
                    "export default function Page(p: Props) {\n"
                    "  const f = helper;\n"
                    "  return f(p);\n"
                    "}\n"
                ),
                "src/main.ts": (
                    'import { helper, Props } from "./a";\n'
                    "const p: Props = { slug: 's' };\n"
                    "export const f = helper;\n"
                ),
            }.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
            output = asyncio.run(
                TreeSitterTool(root).analyze(
                    "r", languages=["typescript"], skip_patterns=["src/(all)/*"]
                )
            )
        sources = {
            r.source_match["qualified_name"]
            for r in output.relationships
            if r.type in {"USES_TYPE", "REFERENCES_FUNCTION", "READS_FIELD"}
        }
        # main.ts's module-level values are the sources of its uses.
        self.assertTrue(any("src/main.ts" in source for source in sources), sources)
        self.assertFalse(any(page in source for source in sources), sources)


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-typescript"])
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-typescript and the scip extra",
)
class PackageUsesTest(unittest.TestCase):
    def test_declarations_using_a_librarys_symbols_link_to_its_package(self):
        files = {
            "package.json": '{"name": "app", "dependencies": {"extlib": "1.0.0"}}',
            "tsconfig.json": '{"compilerOptions": {"strict": true}}',
            "node_modules/extlib/package.json": (
                '{"name": "extlib", "version": "1.0.0", "types": "index.d.ts"}'
            ),
            "node_modules/extlib/index.d.ts": (
                "export declare class Status { code: number }\n"
                "export declare function connect(url: string): Status;\n"
                "export declare const Codes: { NotFound: number };\n"
            ),
            "app.ts": (
                'import { connect, Status, Codes } from "extlib";\n'
                "export function open(url: string): Status {\n"
                "  return connect(url);\n"
                "}\n"
                "export function missing(s: Status): boolean {\n"
                "  return s.code === Codes.NotFound;\n"
                "}\n"
                "export function local(n: number): number {\n"
                "  return Math.max(n, 1);\n"
                "}\n"
            ),
        }
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            for path, text in files.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)
            report = indexers.index_workspace(
                root, Path(scratch) / "out", languages=("typescript",)
            )
            indexes = indexers.ingest_indexed(report, "r", root)
            output = asyncio.run(
                TreeSitterTool(root).analyze(
                    "r", languages=["typescript"], scip_indexes=indexes
                )
            )
        names = {
            n.properties["qualified_name"]: n.properties.get("name")
            for n in output.nodes
        }
        uses = {
            names[r.source_match["qualified_name"]]: (
                names[r.target_match["qualified_name"]],
                r.properties["symbols"],
                r.properties["sites"],
            )
            for r in output.relationships
            if r.type == "USES_PACKAGE"
        }
        # Each declaration once per package, with the symbols it names; the
        # import is the file's IMPORTS_PACKAGE; the language's own Math is
        # not a package use.
        self.assertEqual(
            uses,
            {
                "open": ("extlib", ["Status", "connect"], 2),
                "missing": (
                    "extlib",
                    ["Status", "Status.code", "Codes", "Codes.NotFound"],
                    4,
                ),
            },
        )


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-typescript"])
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-typescript and the scip extra",
)
class FieldTypeUsesTest(unittest.TestCase):
    """A field's declared type is the field's own use, so a type or library
    change reaches the field (and its readers), not just the class."""

    def test_typescript_fields_use_their_declared_types(self):
        files = {
            "package.json": '{"name": "app", "dependencies": {"extlib": "1.0.0"}}',
            "tsconfig.json": '{"compilerOptions": {"strict": true}}',
            "node_modules/extlib/package.json": (
                '{"name": "extlib", "version": "1.0.0", "types": "index.d.ts"}'
            ),
            "node_modules/extlib/index.d.ts": (
                "export declare class ChannelCredentials { secure: boolean }\n"
            ),
            "app.ts": (
                'import { ChannelCredentials } from "extlib";\n'
                "export class Stream { id: number = 0 }\n"
                "export interface ClientOptions {\n"
                "  credentials: ChannelCredentials;\n"
                "}\n"
                "export class Worker {\n"
                "  stream: Stream = new Stream();\n"
                "}\n"
                "export class Store<T> { items: T[] = [] }\n"
                "export class StreamStore extends Store<Stream> {}\n"
            ),
        }
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            for path, text in files.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)
            report = indexers.index_workspace(
                root, Path(scratch) / "out", languages=("typescript",)
            )
            indexes = indexers.ingest_indexed(report, "r", root)
            output = asyncio.run(
                TreeSitterTool(root).analyze(
                    "r", languages=["typescript"], scip_indexes=indexes
                )
            )
        labels = {
            n.properties["qualified_name"]: (
                n.labels[0],
                n.properties.get("name"),
            )
            for n in output.nodes
        }
        edges = {
            (
                r.type,
                labels[r.source_match["qualified_name"]],
                labels[r.target_match["qualified_name"]][1],
            )
            for r in output.relationships
            if r.type in {"USES_TYPE", "USES_PACKAGE"}
        }
        self.assertIn(
            ("USES_PACKAGE", ("Field", "ClientOptions.credentials"), "extlib"),
            edges,
            edges,
        )
        self.assertIn(("USES_TYPE", ("Field", "Worker.stream"), "Stream"), edges, edges)
        # The class no longer stands in for its field's type.
        self.assertNotIn(("USES_TYPE", ("Class", "Worker"), "Stream"), edges)
        # A base's type argument is the class's use; the base is its
        # INHERITS_FROM edge's.
        self.assertIn(("USES_TYPE", ("Class", "StreamStore"), "Stream"), edges)
        self.assertNotIn(("USES_TYPE", ("Class", "StreamStore"), "Store"), edges)

    def test_typescript_string_keyed_members_are_fields(self):
        # A member keyed by a string literal, in an interface or in the
        # object type a type alias names, is a field named by the string;
        # members of a member's own object type belong to that member.
        files = {
            "package.json": '{"name": "app"}',
            "tsconfig.json": '{"compilerOptions": {"strict": true}}',
            "app.ts": (
                "export type Routes = {\n"
                "  '/v1/rooms': { GET: () => string[] };\n"
                "  plain: number;\n"
                "};\n"
                "export interface Events {\n"
                '  "user.changed": string;\n'
                "}\n"
            ),
        }
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            for path, text in files.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)
            report = indexers.index_workspace(
                root, Path(scratch) / "out", languages=("typescript",)
            )
            indexes = indexers.ingest_indexed(report, "r", root)
            output = asyncio.run(
                TreeSitterTool(root).analyze(
                    "r", languages=["typescript"], scip_indexes=indexes
                )
            )
        names = {
            n.properties["qualified_name"]: (n.labels[0], n.properties.get("name"))
            for n in output.nodes
        }
        contained = {
            (
                names[r.source_match["qualified_name"]][1],
                names[r.target_match["qualified_name"]],
            )
            for r in output.relationships
            if r.type == "CONTAINS" and r.source_match["qualified_name"] in names
        }
        for member in (
            ("Routes", ("Field", "Routes./v1/rooms")),
            ("Routes", ("Field", "Routes.plain")),
            ("Routes", ("Method", "Routes./v1/rooms.GET")),
            ("Events", ("Field", "Events.user.changed")),
        ):
            self.assertIn(member, contained, contained)

    def test_typescript_parameter_properties_are_fields(self):
        # `constructor(private readonly x: T)` declares a field the class
        # holds: its type is the field's, the constructor sets it, and the
        # members reading `this.x` read it. A plain parameter is no field.
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            root.mkdir()
            (root / "package.json").write_text('{"name": "app"}')
            (root / "tsconfig.json").write_text('{"compilerOptions": {"strict": true}}')
            (root / "app.ts").write_text(
                "export class Store { load(): number { return 1 } }\n"
                "export class Clock { now(): number { return 2 } }\n"
                "export class Log { write(): void {} }\n"
                "export class Service {\n"
                "  constructor(\n"
                "    private readonly store: Store,\n"
                "    public clock: Clock, log: Log,\n"
                "  ) { log.write() }\n"
                "  read(): number { return this.store.load() + this.clock.now() }\n"
                "}\n"
            )
            _, edges = _edges(root, ("typescript",))
        self.assertIn(("CONTAINS", "Service", "Service.store"), edges, edges)
        self.assertIn(("USES_TYPE", "Service.store", "Store"), edges)
        self.assertIn(("USES_TYPE", "Service.clock", "Clock"), edges)
        self.assertIn(("WRITES_FIELD", "Service.constructor", "Service.store"), edges)
        self.assertIn(("READS_FIELD", "Service.read", "Service.store"), edges)
        self.assertIn(("READS_FIELD", "Service.read", "Service.clock"), edges)
        # `log` has no modifier: a parameter, read by the constructor only.
        self.assertNotIn(("CONTAINS", "Service", "Service.log"), edges)
        self.assertIn(("USES_TYPE", "Service.constructor", "Log"), edges)
        self.assertNotIn(("USES_TYPE", "Service.clock", "Log"), edges)

    @unittest.skipUnless(
        indexers.locate(indexers.INDEXERS["scip-python"]),
        "Install scip-python",
    )
    def test_python_fields_stored_from_annotated_parameters(self):
        # `self.store = store` where `store: Store`: the field holds a Store,
        # as a class-level `store: Store` says. A computed value is not the
        # parameter's type, and the method keeps its own signature use.
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            root.mkdir()
            (root / "app.py").write_text(
                "class Store:\n"
                "    def load(self) -> int:\n"
                "        return 1\n"
                "\n"
                "\n"
                "class Clock:\n"
                "    pass\n"
                "\n"
                "\n"
                "class Service:\n"
                "    def __init__(self, store: Store, clock: Clock, *, other: Clock):\n"
                "        self.store = store\n"
                "        self.clock = make(clock)\n"
                "        self.other = other\n"
                "\n"
                "    def read(self) -> int:\n"
                "        return self.store.load()\n"
                "\n"
                "\n"
                "def make(x):\n"
                "    return x\n"
            )
            _, edges = _edges(root, ("python",))
        self.assertIn(("USES_TYPE", "Service.store", "Store"), edges, edges)
        self.assertIn(("USES_TYPE", "Service.other", "Clock"), edges)
        self.assertNotIn(("USES_TYPE", "Service.clock", "Clock"), edges)
        self.assertIn(("USES_TYPE", "Service.__init__", "Store"), edges)
        self.assertIn(("READS_FIELD", "Service.read", "Service.store"), edges)

    @unittest.skipUnless(
        indexers.locate(indexers.INDEXERS["scip-go"]) and shutil.which("go"),
        "Install scip-go and Go",
    )
    def test_go_struct_fields_use_their_declared_types(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            root.mkdir()
            (root / "go.mod").write_text("module example.com/srv\n\ngo 1.21\n")
            (root / "srv.go").write_text(
                "package srv\n\n"
                "type Stream struct{ ID int }\n\n"
                "type Interceptor func(int) int\n\n"
                "type Worker struct {\n"
                "\tstream Stream\n"
                "\tInterceptors []Interceptor\n"
                "}\n"
            )
            _, edges = _edges(root, ("go",))
        self.assertIn(("USES_TYPE", "Worker.stream", "Stream"), edges)
        self.assertIn(("USES_TYPE", "Worker.Interceptors", "Interceptor"), edges)
        self.assertNotIn(("USES_TYPE", "Worker", "Stream"), edges)

    @unittest.skipUnless(
        indexers.locate(indexers.INDEXERS["scip-go"]) and shutil.which("go"),
        "Install scip-go and Go",
    )
    def test_go_anonymous_struct_fields_are_named_by_their_path(self):
        # A field of an anonymous struct that is a field's type belongs to
        # the named struct, under the fields leading down to it.
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            root.mkdir()
            (root / "go.mod").write_text("module example.com/srv\n\ngo 1.21\n")
            (root / "srv.go").write_text(
                "package srv\n\n"
                "type Bar struct {\n"
                "\tID   int\n"
                "\tMeta struct {\n"
                "\t\tLabel string\n"
                "\t\tDeep  struct{ X int }\n"
                "\t}\n"
                "\tItems []struct{ Note string }\n"
                "}\n\n"
                "func Show(b Bar) (string, int, string) {\n"
                "\treturn b.Meta.Label, b.Meta.Deep.X, b.Items[0].Note\n"
                "}\n"
            )
            _, edges = _edges(root, ("go",))
        for field in ("Bar.Meta.Label", "Bar.Meta.Deep.X", "Bar.Items.Note"):
            self.assertIn(("READS_FIELD", "Show", field), edges, edges)
            self.assertIn(("CONTAINS", "Bar", field), edges, edges)
        self.assertNotIn(("READS_FIELD", "Show", "Bar.Label"), edges)

    def test_typescript_inline_object_type_members_are_named_by_their_path(self):
        # A member of an object type literal that is a member's type belongs
        # to the declared type, under the members leading down to it.
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            root.mkdir()
            (root / "package.json").write_text('{"name": "app"}')
            (root / "tsconfig.json").write_text('{"compilerOptions": {"strict": true}}')
            (root / "app.ts").write_text(
                "export interface Bar {\n"
                "  id: number\n"
                "  meta?: {\n"
                "    label: string\n"
                "    deep: { x: number }\n"
                "  }\n"
                "}\n"
                "export type Row = { kind: string; extra: { note: string } }\n"
                "export function show(b: Bar, r: Row) {\n"
                "  return [b.meta?.label, b.meta?.deep.x, r.extra.note]\n"
                "}\n"
            )
            _, edges = _edges(root, ("typescript",))
        for field in ("Bar.meta.label", "Bar.meta.deep.x", "Row.extra.note"):
            self.assertIn(("READS_FIELD", "show", field), edges, edges)

    def test_typescript_filter_keys_read_the_field(self):
        # A key of a query filter (its type maps the member to values it
        # could not hold) reads the field; a patch of the type writes it.
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            root.mkdir()
            (root / "package.json").write_text('{"name": "app"}')
            (root / "tsconfig.json").write_text('{"compilerOptions": {"strict": true}}')
            (root / "app.ts").write_text(
                "export class User {\n"
                "  name!: string\n"
                "}\n"
                "class Operator<T> { constructor(readonly value: T) {} }\n"
                "type Where<T> = { [P in keyof T]?: T[P] | Operator<T[P]> }\n"
                "type Patch<T> = { [P in keyof T]?: T[P] }\n"
                "declare function find(where: Where<User>): User[]\n"
                "declare function save(patch: Patch<User>): void\n"
                "export function lookup(name: string) {\n"
                "  return find({ name: name })\n"
                "}\n"
                "export function store(name: string) {\n"
                "  save({ name })\n"
                "}\n"
            )
            _, edges = _edges(root, ("typescript",))
        self.assertIn(("READS_FIELD", "lookup", "User.name"), edges, edges)
        self.assertNotIn(("WRITES_FIELD", "lookup", "User.name"), edges)
        self.assertIn(("WRITES_FIELD", "store", "User.name"), edges, edges)

    @unittest.skipUnless(
        indexers.locate(indexers.INDEXERS["scip-python"]), "Install scip-python"
    )
    def test_python_annotated_class_fields_use_their_types(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            root.mkdir()
            (root / "opts.py").write_text(
                "class Credentials:\n"
                "    secure = True\n\n\n"
                "class Options:\n"
                "    credentials: Credentials\n"
            )
            _, edges = _edges(root, ("python",))
        self.assertIn(("USES_TYPE", "Options.credentials", "Credentials"), edges)


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-go"])
    and shutil.which("go")
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-go, Go and the scip extra",
)
class GoEnvironmentTagTest(unittest.TestCase):
    def test_a_tagged_field_reads_its_variable(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            root.mkdir()
            (root / "go.mod").write_text("module example.com/sup\n\ngo 1.21\n")
            (root / "config.go").write_text(
                "package sup\n\n"
                "type Config struct {\n"
                '\tClass string `env:"WORKSPACE_CLASS"`\n'
                '\tURL   string `json:"url" env:"WORKSPACE_URL,required"`\n'
                '\tPlain string `json:"plain"`\n'
                "}\n\n"
                "func describe(c Config) string { return c.Class + c.URL }\n"
            )
            report = indexers.index_workspace(
                root, Path(scratch) / "out", languages=("go",)
            )
            indexes = indexers.ingest_indexed(report, "r", root)
            output = asyncio.run(
                TreeSitterTool(root).analyze(
                    "r", languages=["go"], scip_indexes=indexes
                )
            )
        names = {
            n.properties["qualified_name"]: n.properties.get("name")
            for n in output.nodes
        }

        def edges(kind):
            return {
                (
                    names[r.source_match["qualified_name"]],
                    names[r.target_match["qualified_name"]],
                )
                for r in output.relationships
                if r.type == kind
            }

        self.assertEqual(
            edges("READS_ENV"),
            {("Config.Class", "WORKSPACE_CLASS"), ("Config.URL", "WORKSPACE_URL")},
        )
        self.assertIn(("describe", "Config.Class"), edges("READS_FIELD"))


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-typescript"])
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-typescript and the scip extra",
)
class PutValueTest(unittest.TestCase):
    FILES = {
        "package.json": '{"name": "app", "dependencies": {"streams": "1.0.0"}}',
        "tsconfig.json": '{"compilerOptions": {"strict": true}}',
        "node_modules/streams/package.json": (
            '{"name": "streams", "version": "1.0.0", "types": "index.d.ts"}'
        ),
        "node_modules/streams/index.d.ts": (
            "export declare class Stream<T> {\n"
            "  constructor(initial: T);\n"
            "  emit(value: T): void;\n"
            "  find(value: T): boolean;\n"
            "  watch(listener: (value: T) => void): void;\n"
            "}\n"
        ),
        "app.ts": (
            'import { Stream } from "streams";\n'
            "export class Store {\n"
            "  public items: Stream<string[]> = new Stream<string[]>([]);\n"
            "  public load(found: string[]): void {\n"
            "    this.items.emit(found);\n"
            "  }\n"
            "  public has(name: string[]): boolean {\n"
            "    return this.items.find(name);\n"
            "  }\n"
            "}\n"
            "export class View {\n"
            "  constructor(private readonly store: Store) {}\n"
            "  public show(): void {\n"
            "    this.store.items.watch((v) => console.log(v));\n"
            "  }\n"
            "}\n"
        ),
    }

    def test_a_value_put_into_a_held_object_writes_the_field(self):
        files = self.FILES
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            for path, text in files.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)
            _, edges = _edges(root, ("typescript",))
        kinds = {
            (kind, source)
            for kind, source, target in edges
            if target == "Store.items" and kind in ("READS_FIELD", "WRITES_FIELD")
        }
        self.assertIn(("WRITES_FIELD", "Store.load"), kinds)
        self.assertIn(("READS_FIELD", "Store.has"), kinds)
        self.assertNotIn(("WRITES_FIELD", "Store.has"), kinds)
        # A listener is not a value of the held type.
        self.assertIn(("READS_FIELD", "View.show"), kinds)
        self.assertNotIn(("WRITES_FIELD", "View.show"), kinds)

    def test_the_answer_is_kept_when_the_packages_are_gone(self):
        # A workspace without node_modules has its packages installed into
        # a copy that is gone when the uses are bound: the index's receipt
        # keeps what the declarations said.
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            for path, text in self.FILES.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)
            report = indexers.index_workspace(
                root, Path(scratch) / "out", languages=("typescript",)
            )
            assert not indexers.failed_files(report), report
            indexes = indexers.ingest_indexed(report, "r", root)
            shutil.rmtree(root / "node_modules")
            self.assertEqual(
                [sorted(index.put_methods) for index, _ in indexes],
                [["scip-typescript npm streams 1.0.0 `index.d.ts`/Stream#emit()."]],
            )
            output = asyncio.run(
                TreeSitterTool(root).analyze(
                    "r", languages=["typescript"], scip_indexes=indexes
                )
            )
        names = {
            n.properties["qualified_name"]: n.properties.get("name")
            for n in output.nodes
        }
        self.assertIn(
            ("WRITES_FIELD", "Store.load", "Store.items"),
            {
                (
                    r.type,
                    names.get(r.source_match["qualified_name"]),
                    names.get(r.target_match["qualified_name"]),
                )
                for r in output.relationships
            },
        )


if __name__ == "__main__":
    unittest.main()


def _copies(edges):
    return sorted((s, t) for kind, s, t in edges if kind == "COPIES_FIELD")


class FieldCopyTest(unittest.TestCase):
    """A write whose value is a read of another field copies that field:
    record-to-view converters, in every focus language."""

    @unittest.skipUnless(
        indexers.locate(indexers.INDEXERS["scip-go"])
        and shutil.which("go")
        and importlib.util.find_spec("google.protobuf"),
        "Install scip-go, Go and the scip extra",
    )
    def test_go(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            root.mkdir()
            (root / "go.mod").write_text("module example.com/shop\n\ngo 1.21\n")
            (root / "shop.go").write_text(
                "package shop\n\n"
                "type Row struct {\n\tTitle string\n\tCount int64\n\tTags []string\n}\n\n"
                "type View struct {\n\tTitle string\n\tCount int\n\tSize int\n}\n\n"
                "func toView(r Row) View {\n"
                "\treturn View{\n\t\tTitle: r.Title,\n\t\tCount: int(r.Count),\n"
                "\t\tSize: len(r.Tags) + 1,\n\t}\n}\n\n"
                "func fill(v *View, r Row) {\n\tv.Title, v.Size = r.Title, 0\n}\n\n"
                "func index(r Row) map[string]int64 {\n"
                "\treturn map[string]int64{r.Title: r.Count}\n}\n"
            )
            _, edges = _edges(root, ("go",))
            # A value computed from a field (int(r.Count), len(r.Tags) + 1)
            # is not a copy of it, nor is a map literal's key a field
            # written.
            self.assertEqual(_copies(edges), [("Row.Title", "View.Title")])
            copy = edges[("COPIES_FIELD", "Row.Title", "View.Title")]
            self.assertEqual(copy["rule_id"], "scip.use-field-copy")
            self.assertEqual(copy["sites"], 2)

    @unittest.skipUnless(
        indexers.locate(indexers.INDEXERS["scip-python"])
        and importlib.util.find_spec("google.protobuf"),
        "Install scip-python and the scip extra",
    )
    def test_python(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            root.mkdir()
            (root / "shop.py").write_text(
                "class Row:\n"
                "    def __init__(self):\n"
                "        self.title = ''\n"
                "        self.count = 0\n\n\n"
                "class View:\n"
                "    def __init__(self):\n"
                "        self.title = ''\n"
                "        self.total = 0\n\n\n"
                "def to_view(row: Row) -> View:\n"
                "    view = View()\n"
                "    view.title = (row.title)\n"
                "    view.total = row.count * 2\n"
                "    return view\n"
            )
            _, edges = _edges(root, ("python",))
            self.assertEqual(_copies(edges), [("Row.title", "View.title")])

    @unittest.skipUnless(
        indexers.locate(indexers.INDEXERS["scip-typescript"])
        and importlib.util.find_spec("google.protobuf"),
        "Install scip-typescript and the scip extra",
    )
    def test_typescript(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            root.mkdir()
            (root / "package.json").write_text('{"name": "shop", "version": "1.0.0"}')
            (root / "tsconfig.json").write_text('{"compilerOptions": {"strict": true}}')
            (root / "shop.ts").write_text(
                "export class Row { title = ''; count = 0; }\n"
                "export class View { title = ''; label = ''; }\n"
                "export async function toView(row: Promise<Row>): Promise<View> {\n"
                "  const view = new View();\n"
                "  view.title = (await row).title;\n"
                "  view.label = `${(await row).count}`;\n"
                "  return view;\n"
                "}\n"
            )
            _, edges = _edges(root, ("typescript",))
            self.assertEqual(_copies(edges), [("Row.title", "View.title")])


class GoChannelSendTest(unittest.TestCase):
    """A Go send puts a value in the channel a field holds: a write of the
    field, so the code taking from the channel (a read) gets the value."""

    def test_a_send_writes_the_channel_field_and_a_receive_reads_it(self):
        from deepthought.analysis.tools.scip.uses import _Writes

        source = (
            "package hub\n\n"
            "type Hub struct{ queue chan int }\n\n"
            "func (h *Hub) Put(v int) {\n"
            "\th.queue <- v\n"
            "\tselect {\n"
            "\tcase h.queue <- v:\n"
            "\tdefault:\n"
            "\t}\n"
            "}\n\n"
            "func (h *Hub) Take() int {\n"
            "\tv := <-h.queue\n"
            "\treturn v + len(h.queue)\n"
            "}\n"
        )
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "hub.go").write_text(source)
            writes = _Writes(root)
            lines = source.splitlines()

            def at(line, text):
                return line, lines[line - 1].index(text)

            self.assertTrue(writes("hub.go", *at(6, "queue")))
            self.assertTrue(writes("hub.go", *at(8, "queue")))
            # The receive and len() read the field; the sent value is read too.
            self.assertFalse(writes("hub.go", *at(14, "queue")))
            self.assertFalse(writes("hub.go", *at(15, "queue")))
            self.assertFalse(writes("hub.go", *at(6, "v")))


class ScriptKeyedWritesTest(unittest.TestCase):
    """A TypeScript/JavaScript object literal key, shorthand property or JSX
    attribute names the field the value is built with, as a Go keyed
    element does; a destructuring pattern reads it."""

    def test_object_keys_and_jsx_attributes_write_their_field(self):
        from deepthought.analysis.tools.scip.uses import _Writes

        source = (
            "type Props = {postId: string; list: string[]};\n"
            "function make(list: string[]): Props {\n"
            "  return {postId: 'a', list};\n"
            "}\n"
            "const el = <Item postId={x} list={y} />;\n"
            "function Item({postId}: Props) {\n"
            "  const {list} = props;\n"
            "  return use(props.postId, {[key]: 1});\n"
            "}\n"
        )
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "item.tsx").write_text(source)
            writes = _Writes(root)
            lines = source.splitlines()

            def at(line, text):
                return line, lines[line - 1].index(text)

            self.assertTrue(writes("item.tsx", *at(3, "postId")))
            self.assertTrue(writes("item.tsx", *at(3, "list")))
            self.assertTrue(writes("item.tsx", *at(5, "postId")))
            self.assertTrue(writes("item.tsx", *at(5, "list")))
            # Type members, destructuring and plain member reads are reads.
            self.assertFalse(writes("item.tsx", *at(1, "postId")))
            self.assertFalse(writes("item.tsx", *at(6, "postId")))
            self.assertFalse(writes("item.tsx", *at(7, "list")))
            self.assertFalse(writes("item.tsx", *at(8, "postId")))
            # A computed key reads the expression.
            self.assertFalse(writes("item.tsx", *at(8, "key")))


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-go"])
    and shutil.which("go")
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-go, Go and the scip extra",
)
class NullWritesTest(unittest.TestCase):
    """A write of a null literal leaves the field without a value; a field
    whose every write the index has is marked so."""

    def test_go(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            root.mkdir()
            (root / "go.mod").write_text("module example.com/shop\n\ngo 1.21\n")
            (root / "main.go").write_text(
                "package main\n\n"
                "type S struct {\n\th func()\n\tg func()\n\tp func()\n}\n\n"
                "func f() {}\n\n"
                "func reset(s *S) {\n\ts.h = nil\n\ts.g = f\n}\n\n"
                "func main() {\n\tq := &S{}\n\t_ = &q.p\n}\n"
            )
            output, edges = _edges(root, ("go",))
            self.assertEqual(
                edges[("WRITES_FIELD", "reset", "S.h")].get("empty_sites"), 1
            )
            self.assertNotIn("empty_sites", edges[("WRITES_FIELD", "reset", "S.g")])
            complete = {
                n.properties["name"]: n.properties.get("writes_complete", False)
                for n in output.nodes
                if "Field" in n.labels
            }
            # p's address is taken: anything may write it.
            self.assertEqual(complete, {"S.h": True, "S.g": True, "S.p": False})
