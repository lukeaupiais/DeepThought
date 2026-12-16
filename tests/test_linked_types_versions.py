"""A workspace package whose unbuilt output directory is linked to its
sources, and whose ``typesVersions`` name declarations in that directory
(``./lib/*.d.ts``), is read through the link without the declaration
extension: with it, the compiler resolves ``pkg/x`` to ``lib/x.ts`` as a
resolution written with a TypeScript extension, fails an internal
assertion, and scip-typescript abandons the importing project part way
through a file."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.adapters.languages.typescript import (
    dependencies as js_dependencies,
)
from deepthought.analysis.tools.scip.proto import scip_pb2
from typescript_ready import needs_typescript

FILES = {
    "package.json": json.dumps(
        {"name": "app", "private": True, "workspaces": ["types", "client"]}
    ),
    "types/package.json": json.dumps(
        {
            "name": "@x/types",
            "version": "1.0.0",
            "exports": {"./*": "./lib/*.js"},
            "typesVersions": {
                ">=3.1": {"*": ["./lib/*.d.ts", "./lib/*/index.d.ts", "./extra.d.ts"]}
            },
        }
    ),
    "types/tsconfig.json": json.dumps(
        {
            "compilerOptions": {"outDir": "lib", "rootDir": "src", "strict": True},
            "include": ["src/**/*"],
        }
    ),
    "types/src/users.ts": "export type User = {id: string};\n",
    "client/package.json": json.dumps({"name": "@x/client", "version": "1.0.0"}),
    "client/tsconfig.json": json.dumps(
        {
            "compilerOptions": {
                "module": "commonjs",
                "moduleResolution": "node",
                "strict": True,
            },
            "include": ["src/**/*"],
        }
    ),
    "client/src/client.ts": (
        'import {User} from "@x/types/users";\n\n'
        "export class Client {\n"
        "    get = (id: string): User => ({id});\n"
        "}\n"
    ),
}


def write(root):
    for name, text in FILES.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    modules = root / "node_modules/@x"
    modules.mkdir(parents=True)
    (modules / "types").symlink_to("../../types", target_is_directory=True)


@needs_typescript
class LinkedTypesVersionsTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name) / "root"
        self.copy = Path(self.directory.name) / "copy"
        write(self.root)
        shutil.copytree(self.root, self.copy, symlinks=True)

    def test_targets_inside_the_link_lose_their_declaration_extension(self):
        links = js_dependencies.link_unbuilt_outputs(self.root, self.copy)
        types = next(link for link in links if link.get("package") == "types")
        self.assertEqual(
            types["types_versions"], ["./lib/*.d.ts", "./lib/*/index.d.ts"]
        )
        manifest = json.loads((self.copy / "types/package.json").read_text())
        self.assertEqual(
            manifest["typesVersions"],
            {">=3.1": {"*": ["./lib/*", "./lib/*/index", "./extra.d.ts"]}},
        )
        # The workspace itself is never changed.
        self.assertEqual(
            json.loads((self.root / "types/package.json").read_text()),
            json.loads(FILES["types/package.json"]),
        )

    @unittest.skipUnless(shutil.which("scip-typescript"), "needs scip-typescript")
    def test_the_importing_project_is_indexed_whole(self):
        js_dependencies.link_unbuilt_outputs(self.root, self.copy)
        output = Path(self.directory.name) / "index.scip"
        subprocess.run(
            ["scip-typescript", "index", "--output", str(output)],
            cwd=self.copy / "client",
            check=True,
            capture_output=True,
        )
        index = scip_pb2.Index()
        index.ParseFromString(output.read_bytes())
        symbols = {
            o.symbol
            for d in index.documents
            if d.relative_path == "src/client.ts"
            for o in d.occurrences
        }
        self.assertTrue(any(s.endswith("Client#get.") for s in symbols), symbols)
        self.assertTrue(
            any("@x/types" in s and s.endswith("User#") for s in symbols), symbols
        )


if __name__ == "__main__":
    unittest.main()
