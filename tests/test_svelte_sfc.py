"""Svelte components read as their script blocks
(deepthought.analysis.adapters.frameworks.svelte.sfc)."""

import asyncio
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from deepthought.analysis.adapters.frameworks.svelte import sfc as svelte_sfc
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.analysis.engine.orchestrator import analyze_repository
from deepthought.analysis.adapters.languages.typescript.modules import (
    with_compiler_modules,
)
from typescript_ready import needs_typescript


def _available():
    try:
        svelte_sfc.locate()
    except svelte_sfc.SvelteUnavailable:
        return False
    return True


# Markup with text that is not ASCII before the scripts, a module script
# and an instance script, and a style.
CARD = """<h2>Grüße — ✓</h2>

<script module lang="ts">
export const kind: string = "card";
</script>

<script lang="ts">
  import { formatName } from "$lib/helper";

  let { name } = $props();
  async function save(): Promise<void> {
    await fetch(`/api/cards/${name}`, { method: "PUT" });
  }
  const shown = formatName(name);
</script>

<p>{shown}</p>

<style>
  p { color: red; }
</style>
"""

FILES = {
    "tsconfig.json": json.dumps(
        {
            "compilerOptions": {
                "module": "esnext",
                "moduleResolution": "bundler",
                "baseUrl": ".",
                "paths": {"$lib/*": ["src/lib/*"]},
            },
            "include": ["src/**/*.ts", "src/**/*.svelte"],
        }
    ),
    "src/lib/helper.ts": (
        "export function formatName(name: string): string {\n  return name.trim();\n}\n"
    ),
    "src/lib/Card.svelte": CARD,
    # A component with no script at all.
    "src/lib/Plain.svelte": "<p>plain</p>\n",
    "src/main.ts": (
        'import Card from "./lib/Card.svelte";\nexport const parts = [Card];\n'
    ),
}


class LocateTests(unittest.TestCase):
    def test_a_missing_parser_is_an_error(self):
        environ = {
            "PATH": os.environ.get("PATH", ""),
            svelte_sfc.ENVIRONMENT_VARIABLE: "/nonexistent/svelte",
        }
        if shutil.which("node") is None:
            self.skipTest("node is not installed")
        with self.assertRaisesRegex(svelte_sfc.SvelteUnavailable, "svelte@"):
            svelte_sfc.locate(environ)


@unittest.skipUnless(_available(), f"Install {svelte_sfc.SVELTE_TOOL}")
class ComponentTests(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name, text in FILES.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, "utf-8")

    def test_svelte_parser_finds_the_script_blocks(self):
        source = CARD.encode()
        component = svelte_sfc.component(source)
        self.assertEqual(
            [(b.lang, b.setup) for b in component.blocks],
            [("ts", False), ("ts", True)],
        )
        first, second = component.blocks
        self.assertEqual(
            source[first.start : first.end].strip(),
            b'export const kind: string = "card";',
        )
        self.assertTrue(source[second.start : second.end].strip().startswith(b"import"))
        self.assertEqual(
            svelte_sfc.component(FILES["src/lib/Plain.svelte"].encode()).blocks, ()
        )

    def test_declarations_calls_and_imports_are_read_at_component_lines(self):
        result = analyze_repository(self.root, repository_id="r")
        coverage = {c.file: (c.language, c.status) for c in result.coverage}
        card = "src/lib/Card.svelte"
        self.assertEqual(coverage[card], ("typescript", "analyzed"))
        self.assertEqual(coverage["src/lib/Plain.svelte"], ("typescript", "analyzed"))
        self.assertIn(
            ("save", "Function", 11, 2, 13, 3),
            [
                (d.symbol, d.kind, d.line, d.column, d.end_line, d.end_column)
                for d in result.definitions
                if d.file == card
            ],
        )
        calls = {
            (c.callee, c.line, c.column) for c in result.call_sites if c.file == card
        }
        self.assertTrue({("fetch", 12, 10), ("formatName", 14, 16)} <= calls)
        self.assertEqual(
            [(i.specifier, i.line) for i in result.imports if i.file == card],
            [("$lib/helper", 8)],
        )

    @needs_typescript
    def test_requests_in_a_component_are_read(self):
        tool = ServiceContractTool(self.root)
        asyncio.run(tool.analyze("r", languages=["typescript"]))
        _, _, requests, _, _ = tool.last_facts
        requests = [
            (r.file, r.method, r.line)
            for r in requests
            if r.file == "src/lib/Card.svelte"
        ]
        self.assertEqual(requests, [("src/lib/Card.svelte", "PUT", 12)])

    @unittest.skipUnless(
        os.environ.get("DEEPTHOUGHT_SCIP_TYPESCRIPT")
        or shutil.which("scip-typescript"),
        "Install the pinned scip-typescript",
    )
    def test_the_compiler_resolves_imports_of_and_from_components(self):
        result = analyze_repository(self.root, repository_id="r")
        result = with_compiler_modules(result, self.root)
        imports = {i.id: i for i in result.imports}
        links = {
            (imports[r.import_id].file, imports[r.import_id].specifier): tuple(
                link.target_file for link in r.links
            )
            for r in result.compiler_modules.resolutions
        }
        self.assertEqual(
            links[("src/main.ts", "./lib/Card.svelte")], ("src/lib/Card.svelte",)
        )
        self.assertEqual(
            links[("src/lib/Card.svelte", "$lib/helper")], ("src/lib/helper.ts",)
        )


if __name__ == "__main__":
    unittest.main()
