"""Which field writes hand a held value to the field's readers
(``blast_radius._instance_writes``), and which calls of a handler answer
its request with it (``blast_radius._answers_with``)."""

import asyncio
import unittest
from unittest import mock

from deepthought.query import blast_radius
from deepthought.query.blast_radius import _answers_with, _initializes


class InitializesTests(unittest.TestCase):
    def test_a_key_of_a_new_object_is_set_as_it_is_built(self):
        line = "\tok, err := check(s, &user.User{ID: a.GetID()}, ids)"
        self.assertTrue(_initializes(line, "ID", line.index("ID:")))
        self.assertTrue(_initializes("\t\tsrv:   s,", "srv"))
        self.assertTrue(_initializes("const holder = { root: kept, name }", "root"))
        self.assertTrue(_initializes("    holder = Holder(root=kept)", "root"))

    def test_a_member_of_an_object_that_exists_is_not(self):
        self.assertFalse(_initializes("\tu.ID = id", "ID"))
        self.assertFalse(_initializes("        self.root = kept", "root"))
        self.assertFalse(_initializes("    this.cache = rows;", "cache"))
        self.assertFalse(_initializes("\tif u.ID == id {", "ID"))

    def test_at_a_known_column_only_that_place_counts(self):
        line = "\tu.ID = User{ID: 1}.ID"
        self.assertFalse(_initializes(line, "ID", line.index("ID =")))
        self.assertTrue(_initializes(line, "ID", line.index("ID:")))


def _write(target, field, name, line, column=None, lines=None):
    return {
        "kind": "WRITES_FIELD",
        "target": target,
        "dependent": field,
        "line": line,
        "column": column,
        "lines": lines,
        "node": {"name": name},
    }


class InstanceWritesTests(unittest.TestCase):
    def run_writes(self, writes, texts, messages=()):
        async def rows(tx, query, **params):
            if "pairs" in params:
                return [
                    {
                        "id": p["id"],
                        "line": p["line"],
                        "text": texts.get((p["id"], p["line"])),
                    }
                    for p in params["pairs"]
                    if (p["id"], p["line"]) in texts
                ]
            return [{"id": i} for i in params["ids"] if i in messages]

        with mock.patch.object(blast_radius, "_rows", rows):
            return asyncio.run(blast_radius._instance_writes(None, writes))

    def test_a_new_object_built_with_the_value_does_not_reach_the_fields_readers(self):
        line = "\tok := check(&User{ID: kept}, ids)"
        writes = [(_write("fill", "User.ID", "User.ID", 9, line.index("ID:")), {9})]
        found = self.run_writes(writes, {("fill", 9): line})
        self.assertEqual(found, {("fill", "User.ID")})

    def test_a_member_set_on_an_existing_object_still_does(self):
        writes = [(_write("fill", "Holder.root", "Holder.root", 4), {4})]
        found = self.run_writes(writes, {("fill", 4): "    holder.root = kept"})
        self.assertEqual(found, set())

    def test_every_held_site_must_build_a_new_object(self):
        writes = [
            (_write("fill", "Holder.root", "Holder.root", 4, lines=[4, 6]), {4, 6})
        ]
        texts = {("fill", 4): "  h = Holder(root=kept)", ("fill", 6): "  h.root = kept"}
        self.assertEqual(self.run_writes(writes, texts), set())

    def test_a_contract_messages_field_still_carries_it(self):
        line = "\treturn &pb.Reply{Items: rows}, nil"
        writes = [(_write("serve", "Reply.Items", "Reply.Items", 7), {7})]
        found = self.run_writes(writes, {("serve", 7): line}, messages={"Reply.Items"})
        self.assertEqual(found, set())


class AnswersWithTests(unittest.TestCase):
    def call(self, kind, value_from, receiver_from=None):
        return {
            "kind": kind,
            "value_from": value_from,
            "receiver_from": receiver_from,
            "returns": [],
        }

    def test_a_call_on_the_response_outside_the_code_answers(self):
        rows = [self.call("HAS_UNRESOLVED_CALL", ["0:12"], ("p1",))]
        self.assertTrue(_answers_with(rows, {12}, {12}, set()))
        rows = [self.call("HAS_UNRESOLVED_CALL", ["0:p0", "1:12"])]
        self.assertTrue(_answers_with(rows, {12}, {12}, set()))

    def test_a_call_into_the_codes_own_service_does_not(self):
        # c.App.Save(c.AppContext, rows): made on a field of the context
        # parameter, and given another; it saves.
        rows = [self.call("CALLS", ["0:p0", "1:12"], ("p0",))]
        self.assertFalse(_answers_with(rows, {12}, {12}, set()))


if __name__ == "__main__":
    unittest.main()


class GotBackTests(unittest.TestCase):
    """A client holding a value it got back in a response."""

    def test_through_the_response_within_the_process(self):
        parent = {
            "client": ("contract", blast_radius.RECEIVES_RESPONSE, 3),
            "caller": ("client", "CALLS", 9),
        }
        self.assertEqual(blast_radius._got_back("caller", parent), "contract")

    def test_not_through_a_request_it_handles(self):
        parent = {
            "handler": ("contract", blast_radius.RECEIVES_VALUE, 3),
            "callee": ("handler", blast_radius.PASSES_VALUE, 5),
        }
        self.assertIsNone(blast_radius._got_back("callee", parent))
        self.assertIsNone(blast_radius._got_back("seed", parent))
