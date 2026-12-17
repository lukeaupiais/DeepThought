"""What a JavaScript or TypeScript client sends as a request's body."""

import types
import unittest

from deepthought.analysis.tools.service_contracts.tool import _client_body_types
from deepthought.analysis.tools.tree_sitter.syntax import make_parser

SOURCE = b"""export function create(item: Item, extra: Extra) {
  return http.post('/items', { json: item });
}
export function update(item: Item) {
  return fetch('/items', { method: 'PUT', body: JSON.stringify(toWire(item)) });
}
export function remove(id: Id) {
  return http.delete('/items/' + id);
}
export function callApi(method: Method, url: string, config: Config) {
  return http.request(method, url, config);
}
"""


def request(line, method, argument_from=()):
    return types.SimpleNamespace(
        file="api.ts", line=line, column=9, method=method, argument_from=argument_from
    )


def span(text):
    start = SOURCE.index(text)
    return start, start + len(text)


def function_span(name):
    start = SOURCE.index(b"export function " + name) + len(b"export ")
    end = SOURCE.index(b"\n}\n", start) + 2
    return start, end


class ClientBodyTests(unittest.TestCase):
    def setUp(self):
        tree = make_parser("typescript", "").parse(SOURCE)
        self.trees = {"api.ts": (tree, SOURCE)}
        self.scripts = types.SimpleNamespace(
            compiler=types.SimpleNamespace(
                types={"api.ts": {span(b"toWire(item)"): (("w.ts", "Wire", 1, 0),)}},
                takes={
                    "api.ts": {
                        function_span(b"create"): (
                            ("m.ts", "Item", 1, 0),
                            ("m.ts", "Extra", 2, 0),
                        ),
                        function_span(b"update"): (("m.ts", "Item", 1, 0),),
                        function_span(b"remove"): (("m.ts", "Id", 3, 0),),
                        function_span(b"callApi"): (
                            ("t.ts", "Method", 1, 0),
                            ("t.ts", "Config", 2, 0),
                        ),
                    }
                },
            )
        )

    def bodies(self, *requests):
        found = _client_body_types(
            [(r, "route") for r in requests],
            self.trees,
            self.scripts,
            lambda file, name, line: name,
        )
        return [
            (r.line, found_id, rule.rule_id.rsplit(".", 1)[1])
            for _, r, found_id, rule in found["links"]
        ]

    def test_a_serialized_value_else_the_typed_parameters(self):
        self.assertEqual(
            self.bodies(request(2, "POST"), request(5, "PUT")),
            [
                (2, "Item", "client-body-parameter"),
                (2, "Extra", "client-body-parameter"),
                (5, "Wire", "client-body-sent"),
            ],
        )

    def test_requests_without_a_body_send_none(self):
        self.assertEqual(self.bodies(request(8, "DELETE"), request(8, "GET")), [])

    def test_a_shared_helper_is_read_in_its_callers(self):
        self.assertEqual(
            self.bodies(request(11, "POST", ("api.ts:2",))),
            [
                (11, "Item", "client-body-parameter"),
                (11, "Extra", "client-body-parameter"),
            ],
        )

    def test_a_value_mapped_into_a_document_before_the_parameters(self):
        create = function_span(b"create")
        found = _client_body_types(
            [(request(2, "POST"), "route"), (request(5, "PUT"), "route")],
            self.trees,
            self.scripts,
            lambda file, name, line: name,
            lambda file, start, end: ["Mapped"] if (start, end) == create else [],
        )
        self.assertEqual(
            [(r.line, i, rule.rule_id) for _, r, i, rule in found["links"]],
            [
                (2, "Mapped", "service-contracts.client-body-mapped"),
                (5, "Wire", "service-contracts.client-body-sent"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
