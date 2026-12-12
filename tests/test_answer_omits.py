import unittest

from deepthought import answer_format as fmt
from deepthought import plan_loop


def _row(file, name, kind, auto=None, test=False):
    return {
        "place": fmt.Place(file=file, line=1, name=name, mechanism="", test=test),
        "kind": kind,
        "auto": auto,
        "steps": {"e1"},
    }


REACHED = {
    "a": _row("svc/api.go", "API.getThing", "retest"),
    "b": _row("svc/api.go", "API.listThings", "retest"),
    "c": _row("svc/api.go", "API.health", "retest"),
    "d": _row("svc/store.go", "Store.Get", "exit"),
    "e": _row("svc/caller.go", "useIt", "forced"),
    "f": _row("svc/step.go", "Helper", "step", auto="step"),
    "g": _row("svc/api_test.go", "TestThing", "retest", test=True),
    "h": _row("svc/other.go", "Other", "retest"),
}
DECIDED = {
    "a": {"verdict": "covered"},
    "d": {"verdict": "change"},
    "c": {"verdict": "not_affected"},
}


class AnswerOmitsTests(unittest.TestCase):
    def test_lists_decided_changes_and_undecided_places_in_named_files(self):
        changes, undecided = plan_loop._answer_omits(
            REACHED, DECIDED, "- svc/api.go: `getThing` checks first.\n"
        )
        # store.go's way out is decided change; caller.go is a must change
        # nobody decided: both left out of the answer.
        self.assertEqual(changes, ["svc/caller.go: useIt", "svc/store.go: Get"])
        # api.go is named: its open listThings needs a decision; health is
        # decided not affected; other.go is not named.
        self.assertEqual(undecided, ["svc/api.go: listThings"])

    def test_a_complete_answer_leaves_nothing_out(self):
        text = (
            "- svc/api.go: `getThing`, `listThings` check first.\n"
            "- svc/store.go: `Get` filters.\n"
            "- svc/caller.go: `useIt` passes it.\n"
        )
        self.assertEqual(plan_loop._answer_omits(REACHED, DECIDED, text), ([], []))

    def test_a_no_change_line_does_not_name_a_place(self):
        changes, _ = plan_loop._answer_omits(
            REACHED,
            DECIDED,
            "- svc/caller.go: `useIt` passes it.\n"
            "- svc/store.go: `Get` not affected.\n",
        )
        self.assertIn("svc/store.go: Get", changes)


if __name__ == "__main__":
    unittest.main()
