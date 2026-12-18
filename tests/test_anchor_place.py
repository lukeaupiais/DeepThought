"""A place (``file:line``) names one declaration."""

import asyncio
import unittest

from deepthought.query.service import GraphQueryService


class Reads(GraphQueryService):
    def __init__(self, items):
        self.items = items

    async def _read(self, *args, **kwargs):
        return {"items": self.items}


def item(qualified, name, span):
    return {"qualified_name": qualified, "name": name, "span": span, "named": True}


class AnchorTest(unittest.TestCase):
    def test_one_declaration_recorded_twice_is_its_code(self):
        # A class property holding a function: an indexer records it as a
        # field (its name), the parser as a method (its body).
        service = Reads(
            [
                item("r::a.ts::Q.run::f", "Q.run", 0),
                item("r::a.ts::Q.run::m", "Q.run", 6),
            ]
        )
        self.assertEqual(
            asyncio.run(service._anchor("a.ts:2", "r", "s", 5)), "r::a.ts::Q.run::m"
        )

    def test_two_declarations_on_one_line_stay_ambiguous(self):
        service = Reads(
            [item("r::a.ts::P.a", "P.a", 0), item("r::a.ts::P.b", "P.b", 0)]
        )
        with self.assertRaisesRegex(ValueError, "ambiguous place a.ts:1"):
            asyncio.run(service._anchor("a.ts:1", "r", "s", 5))


if __name__ == "__main__":
    unittest.main()
