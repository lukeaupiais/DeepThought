"""An import of a workspace package whose entry points name build output
that does not exist (``dist/``, never built in the checkout) reads the
entry's source, so a constant another package declares folds where it is
imported, as it would through the built declarations."""

import json
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.adapters.languages.typescript import (
    dependencies as js_dependencies,
    facts as ts_facts,
)
from typescript_ready import needs_typescript

SHARED = {
    "name": "@acme/shared",
    "exports": {
        "./src/server": {"import": "./dist/src/server/index.js"},
        "./built": "./dist/built.js",
    },
}
FILES = {
    "packages/shared/package.json": json.dumps(SHARED),
    "packages/shared/src/server/index.ts": 'export * from "./queues";\n',
    "packages/shared/src/server/queues.ts": (
        'export enum QueueName {\n  Emails = "emails-queue",\n}\n'
    ),
    "packages/shared/src/built.ts": "export const B = 'b';\n",
    "packages/shared/dist/built.js": "",
    "worker/package.json": '{"name": "worker"}',
    "worker/src/app.ts": (
        'import { QueueName } from "@acme/shared/src/server";\n'
        "export const name = QueueName.Emails;\n"
    ),
}


def write(root):
    for name, text in FILES.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


class UnbuiltEntriesTest(unittest.TestCase):
    def test_entries_without_their_build_output_name_their_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write(root)
            found = js_dependencies.unbuilt_entries(root)
            self.assertEqual(
                found,
                {
                    "@acme/shared/src/server": str(
                        (root / "packages/shared/src/server/index.ts").resolve()
                    )
                },
            )

    def test_built_entries_name_their_source_too_when_asked(self):
        # Committed build output declares types only (a .d.ts widens
        # `() => '/a'` to `() => string`): values come from the source.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write(root)
            found = js_dependencies.unbuilt_entries(root, built_too=True)
            self.assertEqual(
                found.get("@acme/shared/built"),
                str((root / "packages/shared/src/built.ts").resolve()),
            )
            self.assertIn("@acme/shared/src/server", found)


@needs_typescript
class UnbuiltEntryConstantsTest(unittest.TestCase):
    def test_an_imported_constant_folds_through_the_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write(root)
            files = [
                "worker/src/app.ts",
                "packages/shared/src/server/index.ts",
                "packages/shared/src/server/queues.ts",
            ]
            without = ts_facts.collect(root, files)
            facts = ts_facts.collect(
                root, files, unbuilt=js_dependencies.unbuilt_entries(root)
            )
        content = FILES["worker/src/app.ts"].encode()

        def values(found):
            return {
                content[s:e].decode(): v
                for (s, e), v in found.values.get("worker/src/app.ts", {}).items()
            }

        self.assertNotIn("QueueName.Emails", values(without))
        self.assertEqual(values(facts).get("QueueName.Emails"), "emails-queue")


# A service maps the shared package to its committed build output through
# tsconfig paths; the declarations there widen the constant to a string.
MAPPED = {
    "libs/package.json": json.dumps(
        {"name": "@acme/types", "main": "dist/index.js", "types": "dist/index.d.ts"}
    ),
    "libs/src/index.ts": 'export const PATTERNS = { LOGIN: "auth.login" };\n',
    "libs/dist/index.d.ts": "export declare const PATTERNS: { LOGIN: string };\n",
    "libs/dist/index.js": "",
    "gateway/package.json": '{"name": "gateway"}',
    "gateway/tsconfig.json": json.dumps(
        {
            "compilerOptions": {
                "baseUrl": "./",
                "paths": {"@acme/types": ["../libs/dist"]},
            }
        }
    ),
    "gateway/src/app.ts": (
        'import { PATTERNS } from "@acme/types";\n'
        "export const login = PATTERNS.LOGIN;\n"
    ),
}


@needs_typescript
class MappedBuildOutputTest(unittest.TestCase):
    def test_a_path_into_the_build_output_reads_the_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in MAPPED.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
            files = ["gateway/src/app.ts", "libs/src/index.ts"]
            facts = ts_facts.collect(
                root,
                files,
                unbuilt=js_dependencies.unbuilt_entries(root, built_too=True),
            )
        self.assertEqual(
            facts.modules.get(("gateway/src/app.ts", "@acme/types")),
            "libs/src/index.ts",
        )
        content = MAPPED["gateway/src/app.ts"].encode()
        values = {
            content[s:e].decode(): v
            for (s, e), v in facts.values.get("gateway/src/app.ts", {}).items()
        }
        self.assertEqual(values.get("PATTERNS.LOGIN"), "auth.login")


if __name__ == "__main__":
    unittest.main()
