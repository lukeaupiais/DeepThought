"""The key columns of rows pointing at a checked table."""

import asyncio
import unittest
from unittest import mock

from deepthought.query import blast_radius


class ChildKeysTest(unittest.TestCase):
    def test_every_pointing_table_is_walked(self):
        # A table many others point at: every key is walked, not the first
        # few by name.
        rows = [
            {"column": f"r::t{i:02d}.owner_id", "name": f"t{i:02d}.owner_id"}
            for i in range(30)
        ]

        async def found(*args, **kwargs):
            return rows

        with mock.patch.object(blast_radius, "_rows", found):
            keys = asyncio.run(blast_radius._child_keys(None, "r::owners", "r", "s"))
        self.assertEqual(len(keys), 30)
        self.assertIn(("r::t29.owner_id", "t29.owner_id"), keys)


if __name__ == "__main__":
    unittest.main()
