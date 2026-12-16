"""HTTP calls whose method a value chooses (``axios[method](url)``,
``app[verb](path, handler)``), and the case conversions such a value goes
through (``method.toLowerCase()``, ``method.upper()``,
``strings.ToLower(method)``)."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.analysis.tools.service_contracts.values.folding import Folder
from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from deepthought.analysis.tools.tree_sitter.syntax import make_parser
from typescript_ready import needs_typescript

READY = (
    importlib.util.find_spec("tree_sitter")
    and importlib.util.find_spec("tree_sitter_typescript")
    and importlib.util.find_spec("tree_sitter_javascript")
    and importlib.util.find_spec("tree_sitter_go")
)


def _value(language, suffix, content, expression):
    content = content.encode()
    tree = make_parser(language, suffix).parse(content)
    start = content.rindex(expression.encode())
    node = tree.root_node.descendant_for_byte_range(start, start + len(expression))
    while node.end_byte - node.start_byte < len(expression):
        node = node.parent
    return Folder(language, tree.root_node, content).evaluate(node)


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class CaseConversionTests(unittest.TestCase):
    def test_each_language(self):
        self.assertEqual(
            _value(
                "typescript",
                ".ts",
                'const m = "Post";\nm.toLowerCase();\n',
                "m.toLowerCase()",
            ),
            "post",
        )
        self.assertEqual(
            _value("python", ".py", 'm = "post"\nm.upper()\n', "m.upper()"), "POST"
        )
        self.assertEqual(
            _value(
                "go",
                ".go",
                'package p\nconst m = "post"\nvar x = strings.ToUpper(m)\n',
                "strings.ToUpper(m)",
            ),
            "POST",
        )
        # Unknown text stays unknown; a method of the code's own that has
        # the name but takes arguments is not the conversion.
        self.assertEqual(
            _value("typescript", ".ts", "p.toUpperCase();\n", "p.toUpperCase()"),
            PLACEHOLDER,
        )
        self.assertEqual(
            _value("python", ".py", 'm = "a"\nm.lower(1)\n', "m.lower(1)"),
            PLACEHOLDER,
        )


FILES = {
    "client/hooks/use-request.js": (
        "import axios from 'axios';\n"
        "export default ({ url, method, body }) => {\n"
        "  const doRequest = async () => {\n"
        "    const response = await axios[method](url, body);\n"
        "    return response.data;\n"
        "  };\n"
        "  return { doRequest };\n"
        "};\n"
    ),
    # The hook bound to a name, exported as the default.
    "client/hooks/named.js": (
        "import axios from 'axios';\n"
        "const useNamed = ({ url, method }) => {\n"
        "  const send = () => axios[method](url);\n"
        "  return { send };\n"
        "};\n"
        "export default useNamed;\n"
    ),
    "client/pages/signin.js": (
        "import useNamed from '../hooks/named';\n"
        "export const page = () => useNamed({ url: '/api/users/signin', method: 'post' });\n"
    ),
    "client/pages/signup.js": (
        "import useRequest from '../hooks/use-request';\n"
        "export const page = () => {\n"
        "  const { doRequest } = useRequest({\n"
        "    url: '/api/users/signup', method: 'post', body: {},\n"
        "  });\n"
        "  const other = useRequest({ url: '/api/tickets', method: 'get' });\n"
        "};\n"
    ),
    "client/api.ts": (
        "import axios from 'axios';\n"
        "const api = axios.create({ baseURL: 'http://orders:3000' });\n"
        "export function send(verb: string) {\n"
        "  return api[verb.toLowerCase()]('/api/orders');\n"
        "}\n"
        "send('PUT');\n"
        "for (const each of ['get', 'delete']) axios[each]('/api/items');\n"
        # A name that is no HTTP method (axios.all) is no request.
        "axios['all']([]);\n"
    ),
    "orders/src/app.ts": (
        "import express from 'express';\n"
        "const app = express();\n"
        "for (const verb of ['put', 'delete'] as const) {\n"
        "  app[verb]('/api/orders', (req, res) => res.json({}));\n"
        "}\n"
        "app['get']('/api/items', (req, res) => res.json({}));\n"
        "for (const route of routes) {\n"
        "  app[route.method.toLowerCase()](route.path, (req, res) => res.end());\n"
        "}\n"
    ),
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
class ComputedMethodCallTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        for name, text in FILES.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.tool = ServiceContractTool(root)
        asyncio.run(self.tool.analyze("r"))

    def tearDown(self):
        self.directory.cleanup()

    def test_requests(self):
        _, _, requests, _, _ = self.tool.last_facts
        found = sorted(
            (q.file, q.line, q.method, q.url.replace(PLACEHOLDER, "{?}"))
            for q in requests
        )
        self.assertEqual(
            found,
            [
                ("client/api.ts", 4, "PUT", "http://orders:3000/api/orders"),
                ("client/api.ts", 7, "DELETE", "/api/items"),
                ("client/api.ts", 7, "GET", "/api/items"),
                # The hooks' methods and URLs, from each call of them.
                ("client/hooks/named.js", 3, "POST", "/api/users/signin"),
                ("client/hooks/use-request.js", 4, "GET", "/api/tickets"),
                ("client/hooks/use-request.js", 4, "POST", "/api/users/signup"),
            ],
        )

    def test_routes(self):
        _, routes, _, unread, _ = self.tool.last_facts
        found = sorted((r.line, tuple(r.methods), r.path) for r in routes)
        self.assertEqual(
            found,
            [
                (4, ("DELETE",), "/api/orders"),
                (4, ("PUT",), "/api/orders"),
                (6, ("GET",), "/api/items"),
            ],
        )
        # A method only known at run time is left unread.
        self.assertIn(
            ("orders/src/app.ts", 8, "route", "method"),
            [(u.file, u.line, u.kind, u.reason) for u in unread],
        )

    def test_requests_link(self):
        _, routes, requests, _, resolutions = self.tool.last_facts
        status = {r.request_id: r for r in resolutions}
        linked = sorted((q.file, q.method) for q in requests if status[q.id].route_id)
        self.assertIn(("client/api.ts", "PUT"), linked)


if __name__ == "__main__":
    unittest.main()
