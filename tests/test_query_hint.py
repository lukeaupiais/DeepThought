"""queryGraph points a path query that finds nothing at getBlastRadius."""

import unittest

from deepthought.apps.mcp_server import _empty_text, _walks
from deepthought.query.query_guide import GUIDE


class QueryHintTests(unittest.TestCase):
    def test_path_queries_are_told_about_get_blast_radius(self):
        self.assertTrue(_walks("MATCH p = shortestPath((a)-[*..8]-(b)) RETURN p"))
        self.assertTrue(_walks("MATCH (a)<-[:CALLS*1..5]-(b) RETURN b"))
        self.assertFalse(_walks("MATCH (a) RETURN count(*)"))
        self.assertTrue(_empty_text("No results."))
        self.assertFalse(_empty_text("3 items: every one this query matched."))
        self.assertIn("call getBlastRadius(subject)", GUIDE)


if __name__ == "__main__":
    unittest.main()
