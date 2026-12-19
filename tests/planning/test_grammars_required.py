"""A plan is not opened without the grammars it reads code with."""

import asyncio
import unittest
from unittest import mock

from deepthought.analysis.tools.tree_sitter import syntax
from deepthought.planning import loop


class _Service:
    """A service no read reaches: the plan is refused before any."""


class GrammarsRequiredTest(unittest.TestCase):
    def test_a_missing_grammar_refuses_to_open_a_plan(self):
        real = syntax.make_parser

        def without_go(language, suffix):
            if language == "go":
                raise ImportError("No module named 'tree_sitter_go'")
            return real(language, suffix)

        opened = mock.AsyncMock()
        with (
            mock.patch.object(syntax, "make_parser", side_effect=without_go),
            mock.patch.object(loop.ps, "open_plan", opened),
        ):
            with self.assertRaisesRegex(syntax.GrammarMissing, "go grammar"):
                asyncio.run(
                    loop.edit_plan(
                        _Service(), intent="x", repo_url="r", snapshot_id="s"
                    )
                )
        opened.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
