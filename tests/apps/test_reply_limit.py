"""Replies fitted to what the client shows, with what follows announced."""

import json
import unittest
from unittest import mock

from deepthought.apps import reply_limit


def size(reply):
    return len(json.dumps(reply, separators=(",", ":")))


class ReplyLimitTests(unittest.TestCase):
    def reply(self):
        return {
            "plan": "p1",
            "next": "decide the same-work places first",
            "newly_reached": [
                f"g{i}: in pkg/a{i}: 3 place(s) to decide" for i in range(200)
            ],
            "held": ["e1 holds 1 declaration(s)"] * 3,
        }

    def test_no_limit_leaves_the_reply_alone(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            reply = self.reply()
            self.assertIs(reply_limit.Held().fit(reply, "p1", "how"), reply)

    def test_a_long_reply_keeps_its_start_and_announces_the_rest(self):
        held = reply_limit.Held()
        reply = self.reply()
        out = held.fit(reply, "p1", "ask more", size=2000)
        self.assertLessEqual(size({k: v for k, v in out.items() if k != "more"}), 2000)
        kept = out["newly_reached"]
        self.assertEqual(kept, reply["newly_reached"][: len(kept)])
        self.assertEqual(out["held"], reply["held"])
        self.assertEqual(out["more"]["follows"], {"newly_reached": 200 - len(kept)})
        self.assertEqual(out["more"]["how"], "ask more")
        # Every line comes back, in order, over the following calls.
        seen = list(kept)
        while True:
            nxt = held.next("p1", "ask more", size=2000)
            seen += nxt.get("newly_reached", [])
            if not nxt.get("more") or "follows" not in nxt["more"]:
                break
        self.assertEqual(seen, reply["newly_reached"])
        self.assertEqual(held.next("p1", "ask more")["note"], "nothing follows")

    def test_a_part_given_again_whole_drops_its_older_held_lines(self):
        held = reply_limit.Held()
        first = {
            "plan": "p1",
            "open": [f"s{i}: pkg/a{i}.go:{i} F{i}" for i in range(300)],
            "newly_reached": [f"g{i}: in pkg/b{i}" for i in range(300)],
        }
        held.fit(first, "p1", "how", size=3000)
        # A later check gives the open places as they are now: the open
        # lines held from the first reply are out of date; what the first
        # reply alone said (the places it newly reached) still follows.
        now = {"plan": "p1", "open": ["s1: pkg/a1.go:1 F1"]}
        out = held.fit(
            now, "p1", "how", size=3000, current=lambda part, v: part == "open"
        )
        self.assertEqual(out, now)
        rest = held.next("p1", "how", size=10**6)
        self.assertNotIn("open", rest)
        self.assertTrue(rest["newly_reached"])
        # A part given only as its new lines keeps what was held before.
        held.fit(first, "p2", "how", size=3000)
        held.fit(
            {"plan": "p2", "open": ["Since: 0 gone, 1 new", "s9"]},
            "p2",
            "how",
            size=3000,
            current=lambda part, v: False,
        )
        self.assertIn("open", held.next("p2", "how", size=10**6))

    def test_text_and_dict_parts_are_cut_by_line_and_entry(self):
        held = reply_limit.Held()
        reply = {
            "plan": "p1",
            "open": "\n".join(f"pkg/a{i}.go:{i} F{i}" for i in range(300)),
            "blind_spots": {f"k{i}": "x" * 20 for i in range(5)},
        }
        out = held.fit(reply, "p1", "how", size=1500)
        self.assertTrue(reply["open"].startswith(out["open"]))
        rest = held.next("p1", "how", size=10**6)["open"]
        self.assertEqual(out["open"] + "\n" + rest, reply["open"])

    def test_the_setting_is_read_from_the_environment(self):
        with mock.patch.dict("os.environ", {reply_limit.LIMIT_SETTING: "2000"}):
            out = reply_limit.Held().fit(self.reply(), "p1", "how")
        self.assertIn("more", out)


if __name__ == "__main__":
    unittest.main()
