"""scip-typescript runs keep the compiler defaults a project was written
against (``native/scip_typescript.js``): a project on a TypeScript before 6.0
that leaves ``types`` and ``moduleResolution`` unset is compiled with the
earlier defaults, one on TypeScript 6 or later with the new ones."""

import json
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.scip import indexers
from deepthought.analysis.tools.scip.proto import scip_pb2

# A package whose exports map lists its entry under a "node" condition only:
# bundler resolution (TypeScript 6's default for CommonJS) finds no
# declarations in it, node10 resolution (the earlier default) reads its
# "types" field.
PACKAGE = {
    "name": "lib",
    "version": "1.0.0",
    "main": "./index.js",
    "types": "./index.d.ts",
    "exports": {".": {"node": {"require": "./index.js"}}},
}
SOURCE = 'import { hello } from "lib";\n\nhello();\nglobalThing.ping();\n'


def workspace(root, typescript, options=None):
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.ts").write_text(SOURCE)
    (root / "package.json").write_text(
        json.dumps({"name": "app", "devDependencies": {"typescript": typescript}})
    )
    (root / "tsconfig.json").write_text(
        json.dumps(
            {
                "compilerOptions": {"module": "commonjs", **(options or {})},
                "include": ["src"],
            }
        )
    )
    lib = root / "node_modules" / "lib"
    lib.mkdir(parents=True)
    (lib / "package.json").write_text(json.dumps(PACKAGE))
    (lib / "index.js").write_text("exports.hello = () => 'hi';\n")
    (lib / "index.d.ts").write_text("export declare function hello(): string;\n")
    # A global declared by an @types package, read without an import.
    types = root / "node_modules" / "@types" / "globalthing"
    types.mkdir(parents=True)
    (types / "package.json").write_text(
        json.dumps({"name": "@types/globalthing", "version": "1.0.0"})
    )
    (types / "index.d.ts").write_text("declare const globalThing: { ping(): void };\n")


def resolved(typescript, options=None):
    """The packages the calls to hello and ping resolve to."""
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch) / "work"
        workspace(root, typescript, options)
        report = indexers.index_workspace(
            root, Path(scratch) / "out", languages=("typescript",)
        )
        run = report["runs"][0]
        assert run["status"] == "indexed", run
        index = scip_pb2.Index()
        index.ParseFromString(Path(run["index"]).read_bytes())
    found = {}
    for document in index.documents:
        lines = SOURCE.split("\n")
        for occurrence in document.occurrences:
            line, start, end = occurrence.range[:3]
            name = lines[line][start:end]
            if name in ("hello", "ping") and line >= 2:
                parts = occurrence.symbol.split(" ")
                found[name] = parts[2] if len(parts) > 2 else occurrence.symbol
    return found


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-typescript"]),
    "Install the pinned scip-typescript",
)
class EarlierCompilerDefaultsTest(unittest.TestCase):
    def test_a_project_before_typescript_6_keeps_the_earlier_defaults(self):
        self.assertEqual(
            resolved("^5.4.0"), {"hello": "lib", "ping": "@types/globalthing"}
        )

    def test_a_project_on_typescript_6_keeps_the_new_defaults(self):
        found = resolved("^6.0.0")
        self.assertNotEqual(found.get("hello"), "lib")
        self.assertNotEqual(found.get("ping"), "@types/globalthing")

    def test_options_the_configuration_sets_are_left_alone(self):
        found = resolved("^5.4.0", {"moduleResolution": "bundler", "types": []})
        self.assertNotEqual(found.get("hello"), "lib")
        self.assertNotEqual(found.get("ping"), "@types/globalthing")


if __name__ == "__main__":
    unittest.main()
