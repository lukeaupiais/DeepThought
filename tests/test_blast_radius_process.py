"""Which code a value held in one process's memory reaches
(``blast_radius._in_process``)."""

import unittest

from deepthought.query.blast_radius import STORES_VALUE, _home, _in_process

# app and other both use lib; app also uses util.
ALLOWED = {
    "app": {"app", "lib", "util"},
    "other": {"other", "lib"},
    "lib": {"lib"},
    "util": {"util"},
}
COMPONENTS = {"app.go": "app", "other.go": "other", "lib.go": "lib", "x.go": None}


def row(file):
    return {"node": {"file": file}}


class InProcessTests(unittest.TestCase):
    def test_code_of_the_process_and_what_it_requires_runs_there(self):
        self.assertEqual(_in_process(row("app.go"), "app", COMPONENTS, ALLOWED), "app")
        self.assertEqual(_in_process(row("lib.go"), "app", COMPONENTS, ALLOWED), "app")

    def test_another_application_does_not(self):
        # A field type lib declares, read in other: other's own values.
        self.assertIs(_in_process(row("other.go"), "app", COMPONENTS, ALLOWED), False)

    def test_from_a_library_an_application_using_it_is_the_process(self):
        # An interface lib declares, implemented in other: the value a
        # request brings to lib's interface runs in other.
        self.assertEqual(
            _in_process(row("other.go"), "lib", COMPONENTS, ALLOWED), "other"
        )

    def test_without_a_known_component_nothing_is_bounded(self):
        self.assertEqual(_in_process(row("x.go"), "app", COMPONENTS, ALLOWED), "app")
        self.assertIsNone(_in_process(row("app.go"), None, COMPONENTS, ALLOWED))
        self.assertEqual(
            _in_process(row("other.go"), "dir/", COMPONENTS, {"dir/": None}), "dir/"
        )

    def test_a_contract_message_field_carries_no_process(self):
        # A handler in app stores the value in a response field; readers
        # of the field run wherever the message arrives.
        nodes = {"handler": {"file": "app.go"}, "field": {"file": "lib.go"}}
        stored = {"type": STORES_VALUE, "target": "handler", "dependent": "field"}
        read = {"type": "READS_FIELD", "target": "field", "dependent": "reader"}
        home = {"handler": "app", "field": "app"}
        self.assertEqual(_home(stored, nodes, home, COMPONENTS, {}), "app")
        self.assertEqual(_home(read, nodes, home, COMPONENTS, {"field": False}), "app")
        messages = {"field": True}
        self.assertIsNone(_home(stored, nodes, home, COMPONENTS, messages))
        self.assertIsNone(_home(read, nodes, home, COMPONENTS, messages))


if __name__ == "__main__":
    unittest.main()
