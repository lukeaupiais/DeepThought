"""Redis lists used as queues: the list commands of a Python client the
scip-python index names (service_contracts.redis_lists)."""

import importlib.util
import unittest

from deepthought.service_contracts import redis_lists

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)

SOURCE = b"""
from redis import Redis

QUEUE = "jobs"
r = Redis()

def submit(job):
    r.lpush(QUEUE, job)

def work():
    r.brpop([QUEUE, "jobs:retry"], timeout=5)
    r.lmove("jobs", "jobs:done", "LEFT", "RIGHT")

def unread(name):
    r.rpush(name, "x")

class Stack:
    def lpush(self, key, value):
        pass

Stack().lpush("not-a-queue", 1)
"""

CLIENT = "scip-python python redis 5.0.1 `redis.commands.core`/ListCommands#{}()."


def _symbols(lines):
    def symbols(file, line, column):
        return lines.get(line, ())

    return symbols


class RedisListTests(unittest.TestCase):
    def test_go_arguments(self):
        self.assertEqual(redis_lists.go_arguments("LPush"), (("publish", 1),))
        self.assertEqual(redis_lists.go_arguments("BRPop"), (("consume", 2),))
        self.assertEqual(
            redis_lists.go_arguments("LMove"), (("consume", 1), ("publish", 2))
        )
        self.assertEqual(redis_lists.go_arguments("Get"), ())

    def test_script_arguments(self):
        self.assertEqual(
            redis_lists.script_arguments("rpoplpush"),
            (("consume", 0), ("publish", 1)),
        )
        self.assertEqual(redis_lists.script_arguments("rPush"), (("publish", 0),))

    @unittest.skipUnless(READY, "tree-sitter Python grammar is not installed")
    def test_python_endpoints(self):
        from deepthought.syntax import make_parser, parse_source

        tree = parse_source(make_parser("python", ".py"), "python", ".py", SOURCE)
        lines = {
            i + 1: (CLIENT.format(m),)
            for i, text in enumerate(SOURCE.decode().split("\n"))
            for m in ("lpush", "brpop", "lmove", "rpush")
            if f"r.{m}(" in text
        }
        endpoints, unread = redis_lists.python_endpoints(
            "worker.py", tree, SOURCE, _symbols(lines), "repo", []
        )
        self.assertEqual(
            sorted((e.role, e.destination, e.line) for e in endpoints),
            [
                ("consume", "jobs", 11),
                ("consume", "jobs", 12),
                ("consume", "jobs:retry", 11),
                ("publish", "jobs", 8),
                ("publish", "jobs:done", 12),
            ],
        )
        self.assertEqual({e.broker for e in endpoints}, {"redis-list"})
        self.assertEqual(
            [(u.line, u.role, u.reason) for u in unread],
            [(15, "publish", "destination_not_literal")],
        )

    @unittest.skipUnless(READY, "tree-sitter Python grammar is not installed")
    def test_a_key_parameter_takes_what_callers_pass(self):
        from deepthought.syntax import make_parser, parse_source

        tree = parse_source(make_parser("python", ".py"), "python", ".py", SOURCE)
        lines = {15: (CLIENT.format("rpush"),)}

        def calls_of(function):
            return [({0: "jobs:dead"}, "app.py:3"), ({0: "jobs:dead"}, "app.py:9")]

        endpoints, unread = redis_lists.python_endpoints(
            "worker.py",
            tree,
            SOURCE,
            _symbols(lines),
            "repo",
            [],
            calls_of=calls_of,
        )
        self.assertEqual(
            [(e.role, e.destination, e.line, e.argument_from) for e in endpoints],
            [("publish", "jobs:dead", 15, ("app.py:3", "app.py:9"))],
        )
        self.assertEqual(unread, [])


if __name__ == "__main__":
    unittest.main()
