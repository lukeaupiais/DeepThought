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


class AnsweredTests(unittest.TestCase):
    def test_a_line_is_answered_when_every_name_it_is_about_is_decided(self):
        answered = {"Bookmark": "covered by e2", "Options": "not_same"}
        self.assertEqual(
            rounds._answers("Bookmark, Options: stored in bookmark", answered),
            "covered by e2",
        )
        self.assertIsNone(
            rounds._answers("Bookmark, Account: stored in bookmark", answered)
        )

    def test_a_decision_on_the_route_answers_the_line_naming_it(self):
        answered = {"POST /api/articles/{slug}/comments": "change"}
        self.assertEqual(
            rounds._answers(
                "Comment: POST /api/articles/{slug}/comments takes it", answered
            ),
            "change",
        )

    def test_recorded_lines_say_what_a_call_wrote(self):
        self.assertEqual(
            rounds.recorded({"recorded": ["Bookmark: covered by e2"]}),
            ["RECORDED  Bookmark: covered by e2"],
        )
        self.assertEqual(rounds.recorded({}), [])


if __name__ == "__main__":
    unittest.main()
