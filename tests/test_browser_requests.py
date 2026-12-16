"""Requests that browser code sends without naming an HTTP verb: an axios
config object sent through ``axios.request`` or an instance made in the
same expression, and page loads (``location.href = url``,
``location.assign(url)``, ``window.open(url)``)."""

import importlib.util
import unittest

from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from deepthought.analysis.tools.service_contracts.routes.web import extract_web
from deepthought.analysis.tools.tree_sitter.syntax import make_parser

READY = (
    importlib.util.find_spec("tree_sitter")
    and importlib.util.find_spec("tree_sitter_typescript")
    and importlib.util.find_spec("tree_sitter_javascript")
)

SOURCE = """import axios from 'axios';
const base = 'http://api.local/';
export function send(id: string) {
  axios.create().request({url: base + 'auth/login', method: 'POST'});
  axios.request({url: '/api/items/' + id, method: 'delete'});
  (axios.create({baseURL: '/api'}) as any).get('things');
  axios.create().request({url: '/api/default'});
  window.open(base + 'auth/elevate?id=' + id, 'popup');
  window.location.href = base + 'auth/sso?name=a';
  location.assign('/logout');
  document.location = '/home';
  window.open('', '_blank');
}
export function shadowed(location: any, window: any) {
  location.href = '/not-a-page-load';
  window.open('/not-a-page-load');
}
export function bound() {
  const location = {href: ''};
  location.href = '/not-a-page-load';
}
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class BrowserRequestTests(unittest.TestCase):
    def requests(self, source=SOURCE, language="typescript", suffix=".ts"):
        content = source.encode()
        tree = make_parser(language, suffix).parse(content)
        _, found, _ = extract_web(tree, content, "r", "web/app" + suffix, [], language)
        return sorted((r.line, r.method, r.url, r.client) for r in found)

    def test_requests_and_page_loads(self):
        self.assertEqual(
            self.requests(),
            [
                (4, "POST", "http://api.local/auth/login", "axios"),
                (5, "DELETE", "/api/items/" + PLACEHOLDER, "axios"),
                (6, "GET", "/api/things", "axios"),
                (7, "GET", "/api/default", "axios"),
                (
                    8,
                    "GET",
                    "http://api.local/auth/elevate?id=" + PLACEHOLDER,
                    "navigation",
                ),
                (9, "GET", "http://api.local/auth/sso?name=a", "navigation"),
                (10, "GET", "/logout", "navigation"),
                (11, "GET", "/home", "navigation"),
            ],
        )

    def test_imported_names_are_not_the_browser(self):
        source = "import { location } from './router';\nlocation.href = '/somewhere';\n"
        self.assertEqual(self.requests(source, "javascript", ".js"), [])


if __name__ == "__main__":
    unittest.main()
