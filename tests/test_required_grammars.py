"""A missing grammar stops the planner loudly (``syntax.require_grammars``)."""

import sys
import unittest
from unittest import mock

from deepthought.analysis.tools.tree_sitter import syntax, text_check


class RequiredGrammarsTest(unittest.TestCase):
    def test_installed_grammars_load(self):
        syntax.require_grammars()

    def test_a_missing_grammar_is_named(self):
        with mock.patch.dict(sys.modules, {"tree_sitter_go": None}):
            with self.assertRaises(syntax.GrammarMissing) as raised:
                syntax.require_grammars()
        self.assertIn("tree-sitter-go", str(raised.exception))
        self.assertNotIn("tree-sitter-python", str(raised.exception))

    def test_reading_code_without_its_grammar_fails_instead_of_answering(self):
        with (
            mock.patch.dict(sys.modules, {"tree_sitter_go": None}),
            mock.patch.dict(text_check._parsers, clear=True),
        ):
            with self.assertRaises(syntax.GrammarMissing):
                text_check._parser("go", ".go")

    def test_a_language_without_a_listed_grammar_has_no_parser(self):
        with mock.patch.dict(text_check._parsers, clear=True):
            self.assertIsNone(text_check._parser("cobol", ".cbl"))
            self.assertIsNone(text_check._parser(None, ".txt"))

    def test_the_server_refuses_to_start(self):
        from deepthought.apps import mcp_server

        with (
            mock.patch.dict(sys.modules, {"tree_sitter_typescript": None}),
            mock.patch.object(mcp_server, "create_server") as create,
        ):
            with self.assertRaises(SystemExit):
                mcp_server.main()
        create.assert_not_called()
