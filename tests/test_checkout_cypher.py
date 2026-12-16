"""The checkout rewriter keeps a query's meaning and refuses what it can't scope."""

import unittest

from deepthought.query.checkout_cypher import CheckoutQueryError, rewrite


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

    def test_link_types_also_read_the_layer_links(self):
        out = rewrite("MATCH (a)-[r:CALLS|:USES]->(b) RETURN a")
        self.assertIn("[r:CALLS|USES|LAYER_CALLS|LAYER_USES]", out)

    def test_type_gives_the_plain_type_and_keeps_the_column_name(self):
        out = rewrite("MATCH (a)-[r]->(b) RETURN type(r), count(*)")
        self.assertIn("substring(type((r)), 6)", out)
        self.assertIn("AS `type(r)`", out)
        out = rewrite("MATCH (a)-[r]->(b) RETURN coalesce(type(r), 'x') AS t")
        self.assertNotIn("AS `type(r)`", out)

    def test_negated_link_types_are_refused(self):
        with self.assertRaises(CheckoutQueryError):
            rewrite("MATCH (a)-[:!CALLS]->(b) RETURN a")

    def test_unbalanced_query_is_refused(self):
        with self.assertRaises(CheckoutQueryError):
            rewrite("MATCH (n RETURN n")


if __name__ == "__main__":
    unittest.main()
