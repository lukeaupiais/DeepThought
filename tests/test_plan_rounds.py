"""How a plan's round words what it refused."""

import unittest

from deepthought.planning.reply import rounds


class RefusalTests(unittest.TestCase):
    def test_a_target_named_by_more_than_one_place_offers_them(self):
        lines = rounds.refusals(
            {
                "not_added": [
                    {
                        "target": "Article",
                        "says": "Nothing is named exactly Article.",
                        "did_you_mean": [
                            "a.ts:6 (Article, class)",
                            "b.js:15 (Article, value)",
                        ],
                    }
                ],
                "not_found": ["nowhere.go:3 Foo: not a place the plan reaches"],
            }
        )
        self.assertEqual(
            lines[0],
            "REFUSED  Article: Nothing is named exactly Article. Did you mean: "
            "a.ts:6 (Article, class), b.js:15 (Article, value)",
        )
        self.assertEqual(
            lines[1], "REFUSED  nowhere.go:3 Foo: not a place the plan reaches"
        )


if __name__ == "__main__":
    unittest.main()
