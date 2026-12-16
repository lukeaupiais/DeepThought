"""hapi routes: route configs in a package depending on hapi, plugin
prefixes from server.register, and requests reaching them."""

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
    "svc/package.json": '{"dependencies": {"@hapi/hapi": "^21.0.0"}}',
    "svc/index.js": """const Hapi = require('@hapi/hapi');
const users = require('./routes/users');

const start = async () => {
  const server = Hapi.server({ port: 3000 });
  await server.register({ plugin: users, routes: { prefix: '/api' } });
  server.route({ method: 'GET', path: '/', handler: () => 'ok' });
  await server.start();
};
start();
""",
    "svc/routes/users.js": """function list(request, h) {
  return [];
}

exports.plugin = {
  name: 'users',
  register(server) {
    server.route([
      { method: 'GET', path: '/users', handler: list },
      { method: ['PUT', 'PATCH'], path: '/users/{id}', options: { handler: list } },
      { method: '*', path: '/files/{rest*}', handler: () => null },
    ]);
  },
};
""",
    "web/package.json": '{"dependencies": {"express": "^4.0.0"}}',
    "web/app.js": """fetch('/api/users');
fetch('/api/users/7', { method: 'PATCH' });
router.route({ path: '/not-hapi', method: 'GET' });
""",
}


@unittest.skipUnless(READY, "tree-sitter TypeScript grammar is not installed")
@needs_typescript
class HapiRouteTest(unittest.TestCase):
    def test_routes_and_prefixes(self):
        with tempfile.TemporaryDirectory() as directory:
            for path, text in FILES.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(text)
            tool = ServiceContractTool(Path(directory))
            output = asyncio.run(tool.analyze("r", scip_indexes=[]))
        routes = tool.last_facts[1]
        self.assertEqual(
            sorted((r.file, r.methods, r.path) for r in routes),
            [
                ("svc/index.js", ("GET",), "/"),
                ("svc/routes/users.js", ("*",), "/api/files/{*rest}"),
                ("svc/routes/users.js", ("GET",), "/api/users"),
                ("svc/routes/users.js", ("PATCH", "PUT"), "/api/users/{id}"),
            ],
        )
        self.assertEqual(
            sum(r.handler_id is not None for r in routes),
            2,
        )
        linked = sorted(
            r.properties["request"]
            for r in output.relationships
            if r.type == "REQUESTS" and "http-route" in r.target_match["qualified_name"]
        )
        self.assertEqual(linked, ["GET /api/users", "PATCH /api/users/7"])


if __name__ == "__main__":
    unittest.main()
