"""A NestJS pattern held in another module's constant object
(``PATTERNS.LOGIN`` where ``PATTERNS = {LOGIN: {cmd: 'login'}}``) is that
object: the index resolves the name to its declaration, whose value is
read as a pattern written in place."""

import importlib.util
import unittest

from deepthought.analysis.tools.service_contracts.brokers.messaging import (
    extract_messaging,
)

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

PATTERNS = b"""export const PATTERNS = {
  LOGIN: { cmd: 'login', role: 'auth' },
  NAME: 'by_name',
};
export const ALIAS = PATTERNS.LOGIN;
"""

CONTROLLER = b"""import { Controller } from '@nestjs/common';
import { MessagePattern } from '@nestjs/microservices';
import { PATTERNS } from './patterns';

@Controller()
export class AuthController {
  @MessagePattern(PATTERNS.LOGIN)
  login() {}

  @MessagePattern(PATTERNS.UNKNOWN)
  unknown() {}

  @MessagePattern({ cmd: PATTERNS.NAME })
  byName() {}
}
"""

GATEWAY = b"""import { Controller, Inject } from '@nestjs/common';
import { ClientProxy } from '@nestjs/microservices';
import { PATTERNS, ALIAS } from '../auth/patterns';

@Controller()
export class Gateway {
  constructor(@Inject('AUTH') private readonly client: ClientProxy) {}

  run() {
    this.client.send(PATTERNS.LOGIN, {});
    this.client.send(ALIAS, {});
    this.client.send({ cmd: PATTERNS.NAME }, {});
    this.client.emit(PATTERNS.NAME, {});
  }
}
"""


def _parse(source):
    import tree_sitter
    import tree_sitter_typescript

    language = tree_sitter.Language(tree_sitter_typescript.language_typescript())
    return tree_sitter.Parser(language).parse(source)


def _find(root, content, wanted, kind):
    """The first ``kind`` node, in source order, whose text is ``wanted``."""
    pending = [root]
    while pending:
        node = pending.pop()
        if node.type == kind and content[node.start_byte : node.end_byte] == wanted:
            return node
        pending.extend(reversed(node.children))
    raise AssertionError(wanted)


@unittest.skipUnless(READY, "tree-sitter-typescript is not installed")
class NestPatternObjectTests(unittest.TestCase):
    def setUp(self):
        self.patterns = _parse(PATTERNS)
        root = self.patterns.root_node
        login = _find(root, PATTERNS, b"LOGIN", "property_identifier")
        alias = _find(root, PATTERNS, b"ALIAS", "identifier")
        name = _find(root, PATTERNS, b"NAME", "property_identifier")
        login_value = login.parent.child_by_field_name("value")
        alias_value = alias.parent.child_by_field_name("value")
        self.declarations = {
            b"LOGIN": login_value,
            # A const whose value is itself a name: followed again.
            b"ALIAS": alias_value,
            b"NAME": name.parent.child_by_field_name("value"),
        }

    def definition_values(self, file, name):
        # What the index gives: the declaration of the name, by its text
        # here (the stand-in for the SCIP definition the name resolves to).
        content = PATTERNS if file == "auth/patterns.ts" else self.content
        wanted = content[name.start_byte : name.end_byte]
        value = self.declarations.get(wanted)
        if value is None:
            return []
        return [
            ("auth/patterns.ts", "typescript", self.patterns.root_node, PATTERNS, value)
        ]

    def routes(self, source, file):
        self.content = source
        endpoints, _ = extract_messaging(
            _parse(source),
            source,
            "repo",
            file,
            (),
            "typescript",
            definition_values=self.definition_values,
        )
        return sorted(
            (e.role, e.destination) for e in endpoints if e.broker == "nestjs"
        )

    def test_a_handler_pattern_from_another_module(self):
        self.assertEqual(
            self.routes(CONTROLLER, "auth/auth.controller.ts"),
            [
                ("consume", 'message:{"cmd":"by_name"}'),
                ("consume", 'message:{"cmd":"login","role":"auth"}'),
            ],
        )

    def test_a_send_through_a_member_and_a_const_alias(self):
        route = 'message:{"cmd":"login","role":"auth"}'
        self.assertEqual(
            self.routes(GATEWAY, "gateway/gateway.ts"),
            [
                # A string held in another module: as written at the top,
                # quoted inside an object, as Nest serializes it.
                ("publish", "event:by_name"),
                ("publish", 'message:{"cmd":"by_name"}'),
                ("publish", route),
                ("publish", route),
            ],
        )


if __name__ == "__main__":
    unittest.main()
