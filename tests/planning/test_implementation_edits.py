"""A stored plan as the edits its implementation is checked against."""

import asyncio
import unittest
from unittest import mock

from deepthought.planning import loop
from deepthought.planning.check import parse_plan
from deepthought.planning.overlay import new_file, new_file_note


def record(*steps):
    change = {"kind": "add_step", "steps": list(steps)}
    return {
        "repo_url": "r",
        "snapshot_id": "s",
        "title": "Do it",
        "commits": [{"commit_id": "c", "change": change}],
        "reverted": set(),
    }


class ImplementationEditsTests(unittest.TestCase):
    def edits(self, *steps):
        async def load(*_):
            return record(*steps)

        with mock.patch.object(loop, "_load", load):
            return asyncio.run(loop.implementation_edits(None, "p"))

    def test_every_step_is_an_edit_the_check_reads(self):
        new = {"id": "e2", "op": "add", "kind": "File", "name": "b.x", "uses": []}
        repo, snapshot, plan = self.edits(
            {"id": "e1", "op": "modify", "target": "A", "aspect": "signature"},
            {**new, "note": new_file_note("a/b.x", "tests")},
            {"id": "e3", "op": "add", "target": "a/a.x", "name": "f", "uses": ["g"]},
        )
        self.assertEqual((repo, snapshot, plan["title"]), ("r", "s", "Do it"))
        _, parsed = parse_plan(plan)
        self.assertEqual(
            [(e["id"], e["op"], e["target"]) for e in parsed],
            [
                ("e1", "change_signature", "A"),
                ("e2", "add", "a/b.x"),
                ("e3", "add", "a/a.x"),
            ],
        )

    def test_a_plan_with_no_step_is_refused(self):
        with self.assertRaises(ValueError):
            self.edits()

    def test_the_new_file_of_a_step_is_read_from_its_note(self):
        self.assertEqual(new_file({"note": new_file_note("a/b.x")}), "a/b.x")
        self.assertIsNone(new_file({"note": "tests"}))
