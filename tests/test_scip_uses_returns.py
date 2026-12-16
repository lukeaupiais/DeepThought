"""Whether code naming a function returns its value (``_Returns``)."""

from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.scip.uses import _Returns

CASES = {
    "a.ts": (
        "export function patch(id) {\n"
        "  return bind({\n"
        "    run: Client.patch,\n"
        "  });\n"
        "}\n"
        "export const get = (id) => bind({ run: Client.get }).then(x => x);\n"
        "export function init(router) {\n"
        "  router.handle('/x', guard(Client.patch)).methods('PUT');\n"
        "}\n",
        {(3, 16): True, (6, 46): True, (8, 35): False},
    ),
    "a.js": (
        "function wrap() { return compose(handler); }\napp.get('/x', handler);\n",
        {(1, 33): True, (2, 14): False},
    ),
    "a.py": (
        "def view():\n"
        "    return partial(handler, 1)\n"
        "def setup(app):\n"
        "    app.add_url_rule('/', view_func=handler)\n",
        {(2, 19): True, (4, 36): False},
    ),
    "a.go": (
        "package a\n\n"
        "func Patch() Handler {\n"
        "\treturn Handler{Fn: patch}\n"
        "}\n\n"
        "func Init(r *Router) {\n"
        '\tr.Handle("/x", guard(patch)).Methods("PUT")\n'
        "}\n",
        {(4, 20): True, (8, 22): False},
    ),
}


class ReturnsTest(unittest.TestCase):
    def test_returned_and_registered_function_values(self):
        with tempfile.TemporaryDirectory() as root:
            for name, (text, _) in CASES.items():
                Path(root, name).write_text(text)
            returns = _Returns(Path(root))
            for name, (text, sites) in CASES.items():
                for (line, column), expected in sites.items():
                    word = text.splitlines()[line - 1][column:]
                    with self.subTest(file=name, line=line, at=word[:12]):
                        self.assertIs(returns(name, line, column), expected)


if __name__ == "__main__":
    unittest.main()
