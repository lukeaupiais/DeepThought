import unittest

from deepthought.analysis.tools.refactor.model import CallValue, Parameter


class ParameterValueTest(unittest.TestCase):
    def test_the_narrowest_caller_span_gives_the_value(self):
        p = Parameter(
            "limit",
            value="0",
            values=(
                CallValue("a.py", 1, 40, "outer"),
                CallValue("a.py", 10, 12, "inner"),
                CallValue("b.py", 1, 40, "other"),
            ),
        )
        self.assertEqual(p.value_at("a.py", 11), "inner")
        self.assertEqual(p.value_at("a.py", 20), "outer")
        self.assertEqual(p.value_at("b.py", 5), "other")
        self.assertEqual(p.value_at("c.py", 5), "0")

    def test_no_value_without_a_span_or_a_value_for_every_call(self):
        self.assertIsNone(Parameter("limit").value_at("a.py", 1))


if __name__ == "__main__":
    unittest.main()
