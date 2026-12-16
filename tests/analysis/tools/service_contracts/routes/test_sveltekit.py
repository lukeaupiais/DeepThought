"""SvelteKit endpoints: +server files under src/routes, their exported verbs,
groups, parameters and the configured base path."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from typescript_ready import needs_typescript

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

FILES = {
    "web/package.json": '{"devDependencies": {"@sveltejs/kit": "^2.0.0"}}',
    "web/svelte.config.js": """
export default { kit: { paths: { base: '/site' } } };
""",
    "web/src/routes/(app)/api/items/[id].json/+server.ts": """
export async function GET({ params }) {
    return new Response('{}');
}

export const DELETE = async () => new Response(null);
""",
    "web/src/routes/docs/[[lang]]/[...path=page]/+server.js": """
async function handle() {
    return new Response('');
}

export { handle as POST };
export const fallback = handle;
""",
    "web/src/routes/+page.svelte": "<h1>home</h1>",
    "web/src/routes/+page.server.ts": "export async function load() {}",
    # A client in the same app.
    "web/src/lib/items.ts": """
export async function remove(id: string) {
    await fetch(`/site/api/items/${id}.json`, { method: 'DELETE' });
}
""",
    # Not SvelteKit: a +server file in a package without the dependency.
    "other/package.json": '{"dependencies": {}}',
    "other/src/routes/x/+server.js": "export function GET() {}",
}


@unittest.skipUnless(READY, "tree-sitter-typescript is not installed")
@needs_typescript
class SvelteKitRouteTests(unittest.TestCase):
    def test_routes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in FILES.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            tool = ServiceContractTool(root)
            output = asyncio.run(tool.analyze("r"))
        result, routes, requests, _, _ = tool.last_facts
        names = {d.id: d.symbol.rpartition(".")[2] for d in result.definitions}
        found = sorted(
            (r.methods, r.path, names.get(r.handler_id))
            for r in routes
            if r.framework == "sveltekit"
        )
        self.assertEqual(
            found,
            [
                (("*",), "/site/docs/{*path}", "handle"),
                (("*",), "/site/docs/{lang}/{*path}", "handle"),
                (("DELETE",), "/site/api/items/{id}.json", "DELETE"),
                (("GET",), "/site/api/items/{id}.json", "GET"),
                (("POST",), "/site/docs/{*path}", "handle"),
                (("POST",), "/site/docs/{lang}/{*path}", "handle"),
            ],
        )
        self.assertEqual({r.framework for r in routes}, {"sveltekit"})
        rules = {
            r.properties["rule_id"] for r in output.relationships if r.type == "HANDLES"
        }
        self.assertEqual(rules, {"service-contracts.sveltekit-route"})
        linked = [
            r.target_match["qualified_name"].split("::")[1]
            for r in output.relationships
            if r.type == "REQUESTS" and "remove" in r.source_match["qualified_name"]
        ]
        self.assertEqual(
            linked, ["web/src/routes/(app)/api/items/[id].json/+server.ts"]
        )


if __name__ == "__main__":
    unittest.main()
