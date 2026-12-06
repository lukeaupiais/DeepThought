"""The checkout rewriter keeps a query's meaning and refuses what it can't scope."""

import unittest

from deepthought.checkout_cypher import CheckoutQueryError, rewrite


class RewriteTests(unittest.TestCase):
    def test_every_node_pattern_is_scoped(self):
        out = rewrite("MATCH (a:Symbol)-[:CALLS]->(b) RETURN a, b")
        self.assertEqual(out.count("$__dt_visible"), 2)

    def test_anonymous_nodes_get_a_name(self):
        out = rewrite("MATCH (a)-[:CALLS]->() RETURN a")
        self.assertIn("__dt_v", out)

    def test_variable_length_becomes_a_scoped_quantified_path(self):
        out = rewrite("MATCH (a)-[:CALLS*1..3]->(b) RETURN a, b")
        self.assertIn("{1,3}", out)
        self.assertNotIn("*1..3", out)
        self.assertGreaterEqual(out.count("$__dt_visible"), 4)

    def test_shortest_path_function_becomes_shortest_keyword(self):
        out = rewrite("MATCH p = shortestPath((a)-[*..4]->(b)) RETURN length(p)")
        self.assertIn("SHORTEST 1", out)
        self.assertNotIn("shortestPath", out)

    def test_arithmetic_in_parentheses_is_not_a_pattern(self):
        out = rewrite(
            "MATCH (n) RETURN (n.end_line - n.start_line) AS size, length(n.name)-1"
        )
        self.assertEqual(out.count("$__dt_visible"), 1)

    def test_strings_and_comments_are_left_alone(self):
        out = rewrite("MATCH (n) WHERE n.name = '(x)-->(y)' // (a)-->(b)\nRETURN n")
        self.assertIn("'(x)-->(y)'", out)
        self.assertEqual(out.count("$__dt_visible"), 1)

    def test_unbalanced_query_is_refused(self):
        with self.assertRaises(CheckoutQueryError):
            rewrite("MATCH (n RETURN n")


if __name__ == "__main__":
    unittest.main()
