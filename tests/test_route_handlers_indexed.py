"""Route handlers and middleware written as names their file does not
declare (an imported controller's method, an imported check), resolved
through the SCIP index (analysis_tools.service_contracts._indexed_handlers)."""

from types import SimpleNamespace
import unittest

from deepthought.analysis.tools.service_contracts.tool import _indexed_handlers
from deepthought.analysis.tools.service_contracts.model import HttpRoute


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
            [_route(handler_written=(3, 40, "create", 40, 46))], references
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
            [_route(handler_written=(3, 40, "create", 40, 46))], references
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
            [_route(handler_written=(3, 40, "create", 40, 46))], references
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
                        (3, 20, "auth", 20, 24),
                        (3, 30, "auth", 30, 34),
                        (3, 35, "json", 35, 39),
                    ),
                )
            ],
            references,
        )
        self.assertEqual(route.handler_id, "local")
        self.assertEqual(route.middleware, ("validate", "auth"))

    def test_a_member_assigned_in_another_file_is_its_function(self):
        # exports.create = (req, res) => ...: the index names it as a local;
        # the compiler gives the line of the assignment.
        references = _References({}, {})
        definitions = [
            SimpleNamespace(id="users.create", file="users.js", line=4, kind="Function")
        ]
        (route,) = _indexed_handlers(
            [_route(handler_written=(3, 40, "create", 40, 46))],
            references,
            {"routes.js": {(40, 46): ("users.js", 4)}},
            definitions,
        )
        self.assertEqual(route.handler_id, "users.create")
        (route,) = _indexed_handlers(
            [_route(handler_written=(3, 40, "create", 40, 46))],
            references,
            {"routes.js": {(40, 46): ("users.js", 9)}},
            definitions,
        )
        self.assertIsNone(route.handler_id)
        self.assertEqual(route.handler_file, "users.js")

    def test_two_declarations_are_no_answer(self):
        references = _References(
            {("routes.js", 3, 40): [_declaration("a"), _declaration("b")]}, {}
        )
        (route,) = _indexed_handlers(
            [_route(handler_written=(3, 40, "create", 40, 46))], references
        )
        self.assertIsNone(route.handler_id)
        self.assertIsNone(route.handler_file)


if __name__ == "__main__":
    unittest.main()
