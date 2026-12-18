"""Open questions cut to a readable length keep what names them."""

import unittest

from deepthought.planning import loop


class AskLineTest(unittest.TestCase):
    def test_a_long_place_line_keeps_its_place(self):
        line = "app/api.py:12 Handler.show [must change]: " + "calls load; " * 60
        cut = loop._ask_line(line)
        self.assertTrue(cut.startswith("app/api.py:12 Handler.show [must change]"))
        self.assertLessEqual(len(cut), loop._ASK_CHARS)

    def test_a_long_question_keeps_its_id_and_places(self):
        line = "s1a2b3: " + "reads rows by owner_id " * 40 + "to decide: a.py:3 f"
        cut = loop._ask_line(line)
        self.assertTrue(cut.startswith("s1a2b3: reads"))
        self.assertTrue(cut.endswith("to decide: a.py:3 f"))


if __name__ == "__main__":
    unittest.main()
