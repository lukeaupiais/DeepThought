"""The names pydantic writes and reads model fields under."""

import unittest

from deepthought.analysis.adapters.frameworks.pydantic.wire import rename
from deepthought.analysis.adapters.languages.python.wire import members
from deepthought.analysis.tools.tree_sitter.syntax import make_parser

SOURCE = b"""from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field, AliasGenerator
from pydantic.alias_generators import to_camel, to_pascal
import pydantic


class Item(BaseModel):
    item_id: int = Field(alias="id")
    unit_price: float = Field(serialization_alias="price", validation_alias="cost")
    owner: Annotated[str, pydantic.Field(alias="ownerName")]
    plain_name: str


class CamelModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class Order(CamelModel):
    order_id: int
    created_at: str = Field(alias="when")


class Mixed(BaseModel):
    model_config = ConfigDict(
        alias_generator=AliasGenerator(serialization_alias=to_pascal, validation_alias=to_camel)
    )
    total_sum: int


class Legacy(BaseModel):
    class Config:
        alias_generator = to_camel

    first_name: str


class Custom(BaseModel, alias_generator=lambda name: name.upper()):
    known: int = Field(alias="k")
    unknown_one: int
"""

PLAIN = b"""from dataclasses import dataclass, field


@dataclass
class Item:
    item_id: int = field(default=0)
"""

BASE = b"""from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel


class BaseSchema(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel)
"""

CHILD = b"""from .base import BaseSchema


class UserSchema(BaseSchema):
    email_address: str
"""


def names(source, line, sending):
    tree = make_parser("python", "").parse(source)
    found = members(tree, source, line, sending)
    return [(m, n) for m, _, n in rename(tree, source, line, found, sending)]


class PydanticWireTests(unittest.TestCase):
    def test_field_aliases_for_writing_and_reading(self):
        self.assertEqual(
            names(SOURCE, 7, True),
            [
                ("item_id", "id"),
                ("unit_price", "price"),
                ("owner", "ownerName"),
                ("plain_name", "plain_name"),
            ],
        )
        self.assertEqual(
            names(SOURCE, 7, False),
            [
                ("item_id", "id"),
                ("unit_price", "cost"),
                ("owner", "ownerName"),
                ("plain_name", "plain_name"),
            ],
        )

    def test_members_another_plugin_declares_keep_their_file(self):
        # A declare contribution adds (member, line, name, file) entries.
        tree = make_parser("python", "").parse(SOURCE)
        found = members(tree, SOURCE, 18, True)
        found = [*found, ("extra_field", 3, "extra_field", "other.py")]
        renamed = rename(tree, SOURCE, 18, found, True)
        self.assertEqual(renamed[-1], ("extra_field", 3, "extraField", "other.py"))
        self.assertEqual(
            [entry[:3] for entry in renamed[:2]],
            [("order_id", 19, "orderId"), ("created_at", 20, "when")],
        )

    def test_a_generator_on_a_base_model_of_the_file(self):
        self.assertEqual(
            names(SOURCE, 18, True), [("order_id", "orderId"), ("created_at", "when")]
        )

    def test_alias_generator_for_each_direction(self):
        self.assertEqual(names(SOURCE, 23, True), [("total_sum", "TotalSum")])
        self.assertEqual(names(SOURCE, 23, False), [("total_sum", "totalSum")])

    def test_config_class(self):
        self.assertEqual(names(SOURCE, 30, True), [("first_name", "firstName")])

    def test_an_unknown_generator_leaves_unaliased_fields_out(self):
        self.assertEqual(names(SOURCE, 37, True), [("known", "k")])

    def test_a_generator_on_a_base_model_of_another_file(self):
        base = make_parser("python", "").parse(BASE)
        child = make_parser("python", "").parse(CHILD)
        found = members(child, CHILD, 4, True)
        renamed = rename(
            child, CHILD, 4, found, True, lambda: [(base, BASE, 5, lambda: [])]
        )
        self.assertEqual(
            [(m, n) for m, _, n in renamed], [("email_address", "emailAddress")]
        )

    def test_a_module_without_pydantic_keeps_attribute_names(self):
        self.assertEqual(names(PLAIN, 5, True), [("item_id", "item_id")])


if __name__ == "__main__":
    unittest.main()


MODULE_ALIAS = b"""import pydantic.alias_generators as cases
from pydantic import BaseModel, ConfigDict


class Shown(BaseModel):
    model_config = ConfigDict(alias_generator=cases.to_pascal)
    shown_at: str
"""


class ConverterReferenceTests(unittest.TestCase):
    def test_a_converter_named_through_a_module_alias(self):
        self.assertEqual(names(MODULE_ALIAS, 5, True), [("shown_at", "ShownAt")])
