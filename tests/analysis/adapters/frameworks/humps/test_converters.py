"""pyhumps' functions name the fields of a model that runs them."""

import unittest

from deepthought.analysis.adapters.frameworks.pydantic.wire import rename
from deepthought.analysis.adapters.languages.python.wire import members
from deepthought.analysis.tools.tree_sitter.syntax import make_parser

SOURCE = b"""import humps
from humps.main import camelize
from pydantic import BaseModel, ConfigDict


class Recipe(BaseModel):
    model_config = ConfigDict(alias_generator=camelize, populate_by_name=True)
    recipe_id: int
    total_time: str


class Shown(BaseModel):
    model_config = ConfigDict(alias_generator=humps.pascalize)
    shown_at: str
"""


def names(line):
    tree = make_parser("python", "").parse(SOURCE)
    found = members(tree, SOURCE, line, True)
    return [(m, n) for m, _, n in rename(tree, SOURCE, line, found, True)]


class HumpsConverterTests(unittest.TestCase):
    def test_camelize_imported_from_its_module(self):
        self.assertEqual(
            names(6), [("recipe_id", "recipeId"), ("total_time", "totalTime")]
        )

    def test_pascalize_reexported_by_the_package(self):
        self.assertEqual(names(12), [("shown_at", "ShownAt")])
