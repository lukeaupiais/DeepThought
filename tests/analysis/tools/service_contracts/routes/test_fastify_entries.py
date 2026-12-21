"""Fastify applications whose root plugin is the module fastify-cli starts,
and @fastify/autoload directories named from an ES module's URL."""

import asyncio
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from typescript_ready import needs_typescript

from deepthought.analysis.adapters.frameworks.fastify.plugins import cli_entries
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_javascript"
)

FILES = {
    "package.json": json.dumps(
        {
            "type": "module",
            "scripts": {
                "start": "fastify start -l info -p 8080 app.js",
                "dev": "fastify start -w -r ./env.js -l info -P app.js",
            },
        }
    ),
    "env.js": "export default {}\n",
    # Started by fastify-cli: nothing in the repository registers it.
    "app.js": """import AutoLoad from '@fastify/autoload'
import { join } from 'desm'

export default async function (fastify, opts) {
  fastify.get('/status', status)
  fastify.register(AutoLoad, { dir: join(import.meta.url, 'routes') })
}

function status (request, reply) {}
""",
    "routes/books/index.js": """export default async function (fastify) {
  fastify.get('/', list)
}

function list (request, reply) {}
""",
    "admin/package.json": json.dumps({"scripts": {"start": "fastify start server"}}),
    "admin/server.js": """import AutoLoad from '@fastify/autoload'
import { fileURLToPath } from 'node:url'

export default async function (app) {
  app.register(AutoLoad, {
    dir: fileURLToPath(new URL('./api', import.meta.url)),
    options: { prefix: '/admin' }
  })
}
""",
    "admin/api/users.js": """export default async function (app) {
  app.delete('/users/:id', remove)
}

function remove (request, reply) {}
""",
    # join from a package other than desm takes a path, not a module URL.
    "other/app.js": """import Fastify from 'fastify'
import AutoLoad from '@fastify/autoload'
import { join } from 'somewhere'

const app = Fastify()
app.register(AutoLoad, { dir: join(import.meta.url, 'never') })
""",
    "other/never/index.js": """export default async function (fastify) {
  fastify.get('/never', never)
}

function never (request, reply) {}
""",
}


def write(directory):
    for path, text in FILES.items():
        (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
        (Path(directory) / path).write_text(text)


@unittest.skipUnless(READY, "tree-sitter JavaScript grammar is not installed")
@needs_typescript
class FastifyEntryTest(unittest.TestCase):
    def test_started_modules_and_url_directories_give_routes(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory)
            tool = ServiceContractTool(Path(directory))
            asyncio.run(tool.analyze("r", languages={"javascript"}))
            result, found, _, _, _ = tool.last_facts
            names = {d.id: d.symbol.rpartition(".")[2] for d in result.definitions}
            routes = sorted(
                (r.path, r.methods, names.get(r.handler_id), r.file)
                for r in found
                if r.framework == "fastify"
            )
        self.assertEqual(
            routes,
            [
                ("/admin/users/{var}", ("DELETE",), "remove", "admin/api/users.js"),
                ("/books", ("GET",), "list", "routes/books/index.js"),
                ("/status", ("GET",), "status", "app.js"),
            ],
        )


class CliEntryTest(unittest.TestCase):
    def test_flags_and_preloaded_modules_are_not_the_application(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory)
            files = [p for p in FILES if not p.endswith("package.json")]
            self.assertEqual(
                cli_entries(Path(directory), files), ["admin/server.js", "app.js"]
            )


if __name__ == "__main__":
    unittest.main()
