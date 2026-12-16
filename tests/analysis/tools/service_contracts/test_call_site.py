"""A call site keeps the calls it reaches a folded site through."""

import pickle
import unittest

from deepthought.analysis.tools.service_contracts.model import CallSite


class CallSiteTests(unittest.TestCase):
    def test_compares_as_its_text_and_keeps_its_path(self):
        site = CallSite("src/items.ts:4", ("src/base.ts:5",))
        self.assertEqual(site, "src/items.ts:4")
        self.assertEqual(hash(site), hash("src/items.ts:4"))
        copied = pickle.loads(pickle.dumps(site))
        self.assertEqual(copied.through, ("src/base.ts:5",))
