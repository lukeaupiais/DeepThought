"""Route handlers and middleware written as names their file does not
declare (an imported controller's method, an imported check), resolved
through the SCIP index (analysis_tools.service_contracts._indexed_handlers)."""

from types import SimpleNamespace
import unittest

from deepthought.analysis_tools.service_contracts import _indexed_handlers
from deepthought.service_contracts.model import HttpRoute


class _References:
    """declarations / definition_sites of a SCIP index, by written site."""

    def __init__(self, declarations, sites):
        self._declarations, self._sites = declarations, sites

    def declarations(self, file, line, column, name):
        found = self._declarations.get((file, line, column))
        return None if found is None else tuple(found)

    def definition_sites(self, file, line, column):
        return tuple(self._sites.get((file, line, column), ()))


def _route(**fields):
    base = dict(
        id="route",
        file="routes.js",
        line=3,
        column=0,
        handler_id=None,
        methods=("POST",),
        path="/users",
        framework="express",
    )
    return HttpRoute(**{**base, **fields})


def _declaration(id):
    return SimpleNamespace(id=id)


class IndexedHandlerTests(unittest.TestCase):
    def test_a_name_the_index_resolves_is_the_handler(self):
        references = _References(
            {("routes.js", 3, 40): [_declaration("users.create")]}, {}
        )
        (route,) = _indexed_handlers(
            [_route(handler_written=(3, 40, "create"))], references
        )
        self.assertEqual(route.handler_id, "users.create")
        self.assertIsNone(route.handler_written)

    def test_an_exported_name_leads_on_to_its_declaration(self):
        # module.exports = { create }: the index defines the name in the
        # exports object, which refers on to the function.
        references = _References(
            {
                ("routes.js", 3, 40): [],
                ("users.js", 20, 2): [_declaration("users.create")],
            },
            {("routes.js", 3, 40): [("users.js", 20, 2)]},
        )
        (route,) = _indexed_handlers(
            [_route(handler_written=(3, 40, "create"))], references
        )
        self.assertEqual(route.handler_id, "users.create")

    def test_a_name_no_declaration_holds_is_handled_by_its_file(self):
        # const create = wrap(async (req, res) => ...): no parsed declaration.
        references = _References(
            {},
            {
                ("routes.js", 3, 40): [("users.js", 20, 2)],
                ("users.js", 20, 2): [("users.js", 5, 6)],
            },
        )
        (route,) = _indexed_handlers(
            [_route(handler_written=(3, 40, "create"))], references
        )
        self.assertIsNone(route.handler_id)
        self.assertEqual(route.handler_file, "users.js")

    def test_middleware_resolves_and_keeps_the_file_ones_first(self):
        references = _References(
            {
                ("routes.js", 3, 20): [_declaration("auth")],
                ("routes.js", 3, 30): [_declaration("auth")],
                ("routes.js", 3, 35): [],
            },
            {},
        )
        (route,) = _indexed_handlers(
            [
                _route(
                    handler_id="local",
                    middleware=("validate",),
                    middleware_written=(
                        (3, 20, "auth"),
                        (3, 30, "auth"),
                        (3, 35, "json"),
                    ),
                )
            ],
            references,
        )
        self.assertEqual(route.handler_id, "local")
        self.assertEqual(route.middleware, ("validate", "auth"))

    def test_two_declarations_are_no_answer(self):
        references = _References(
            {("routes.js", 3, 40): [_declaration("a"), _declaration("b")]}, {}
        )
        (route,) = _indexed_handlers(
            [_route(handler_written=(3, 40, "create"))], references
        )
        self.assertIsNone(route.handler_id)
        self.assertIsNone(route.handler_file)


if __name__ == "__main__":
    unittest.main()
