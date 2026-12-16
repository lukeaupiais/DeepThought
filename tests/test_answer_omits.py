import unittest

from deepthought.query import answer_format as fmt
from deepthought.planning import loop as plan_loop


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


def _place(file, name, kind, verdict, decided=False, auto=None, reason=""):
    return {
        "place": f"{file}#{name}",
        "file": file,
        "line": 1,
        "name": name,
        "kind": kind,
        "verdict": verdict,
        "reason": reason,
        "decided": decided,
        "auto": auto,
        "steps": ["e1"],
    }


EXPORT = {
    "intent": "Check first",
    "steps": [{"id": "e1", "op": "change_behaviour", "note": "Check tightens"}],
    "places": [
        _place("svc/check.go", "Check", "step", "change", auto="step"),
        # Held inside the step's code, never named nor decided.
        _place("svc/check.go", "helperInside", "member", "covered", auto="covered"),
        _place(
            "svc/api.go",
            "API.getThing",
            "retest",
            "change",
            True,
            None,
            "getThing checks first",
        ),
        _place("svc/api.go", "API.listThings", "retest", "open"),
        _place("svc/api.go", "API.health", "retest", "not_affected", True),
        # Decided covered: a step handles it, so no change of its own.
        _place(
            "svc/api.go",
            "API.stillWorks",
            "retest",
            "covered",
            True,
            None,
            "keeps its signature and behaviour",
        ),
        _place("svc/far.go", "Far", "retest", "open"),
        # Open, in a file no step changes, but its only way in is code
        # step e1 changes: e1 keeps or removes it.
        dict(_place("svc/hook.go", "Hook.Run", "retest", "open"), only=["e1"]),
        # Decided covered by that step: named with it too.
        dict(
            _place("svc/hook3.go", "Hook3.Run", "retest", "covered", True),
            only=["e1"],
        ),
        # The same tag on a place a note cleared stays out.
        dict(
            _place("svc/hook2.go", "Hook2.Run", "retest", "not_affected", True),
            only=["e1"],
        ),
        _place("svc/caller.go", "useIt", "forced", "open"),
        _place("svc/check_test.go", "TestCheck", "retest", "change", True),
    ],
}


class AnswerDecisionsTests(unittest.TestCase):
    def test_each_place_a_draft_names_is_recorded_with_its_lines(self):
        out = plan_loop._answer_decisions(
            REACHED,
            dict(
                DECIDED,
                d={"verdict": "change", "reason": "svc/store.go: `Get` filters."},
            ),
            "- svc/api.go: `listThings` and `getThing` check first.\n"
            "- svc/step.go: `Helper` changes.\n"
            "- svc/api.go: `getThing` also logs.\n"
            "- svc/store.go: `Get` filters.\n"
            "- svc/other.go: `Other` not affected.\n",
        )
        got = {a: x["reason"] for x in out for a in x["places"]}
        # Every line naming a place is its reason, whole; a decision with
        # the same words is not recorded again; a no-change line names
        # nothing.
        self.assertEqual(
            got,
            {
                "a": "svc/api.go: `listThings` and `getThing` check first. "
                "svc/api.go: `getThing` also logs.",
                "b": "svc/api.go: `listThings` and `getThing` check first.",
                "f": "svc/step.go: `Helper` changes.",
            },
        )


class FinalAnswerTests(unittest.TestCase):
    def test_the_answer_is_written_from_the_plan(self):
        out = plan_loop.final_answer(EXPORT)
        # The second section lists what the change reaches without a step;
        # its heading depends on whether the exact rules are on.
        head = (
            "## Uses what the change changes"
            if plan_loop._exact()
            else "## Reached by the change"
        )
        changes, _, left = out.partition(head)
        self.assertIn("`svc/check.go`: `Check` (1): Check tightens", changes)
        self.assertIn(
            "`svc/api.go`: `API.getThing` (1): getThing checks first", changes
        )
        self.assertIn("`svc/caller.go`: `useIt` (1): the change forces it", left)
        # Open in a file the plan changes counts as changing; open in a file
        # it does not change, held code nobody named, places decided covered
        # or not affected, and test code are left out.
        self.assertIn("`svc/api.go`: `API.listThings` (1)", left)
        self.assertIn(
            "`svc/hook.go`: `Hook.Run` (1): only code e1 changes uses it: "
            "kept or removed with that step (Check tightens)",
            left,
        )
        self.assertIn(
            "`svc/hook3.go`: `Hook3.Run` (1): only code e1 changes uses it: "
            "kept or removed with that step (Check tightens)",
            changes,
        )
        for gone in (
            "Far",
            "helperInside",
            "health",
            "stillWorks",
            "TestCheck",
            "Hook2",
        ):
            self.assertNotIn(gone, out)


if __name__ == "__main__":
    unittest.main()
