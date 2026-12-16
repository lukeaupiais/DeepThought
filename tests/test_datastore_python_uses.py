"""Python calls on a Redis client, as the SCIP index names them."""

import importlib.util
import unittest

from deepthought.analysis.tools.service_contracts.environment.datastores import (
    python_candidates,
    python_uses,
)

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)

SOURCE = """from redis import Redis
from shop.cache import Cache

def get_redis():
    return Redis(host="redis", db=0)

def vote(data):
    redis = get_redis()
    redis.rpush("votes", data)
    redis.pipeline().execute()
    Cache().rpush("votes", data)
"""
SYMBOLS = {
    "rpush": "scip-python python redis 8.2.0 `redis.commands.core`/ListCommands#rpush().",
    "pipeline": "scip-python python redis 8.2.0 `redis.client`/Redis#pipeline().",
    "execute": "scip-python python redis 8.2.0 `redis.client`/Pipeline#execute().",
}


class FakeIndex:
    """symbols() of a SCIP index: the last rpush is the repository's own."""

    def symbols(self, file, line, column):
        text = SOURCE.split("\n")[line - 1]
        end = column
        while end < len(text) and (text[end].isalnum() or text[end] == "_"):
            end += 1
        word = text[column:end]
        if word == "rpush" and text.lstrip().startswith("Cache"):
            return ("scip-python python workspace 0 `shop.cache`/Cache#rpush().",)
        return (SYMBOLS[word],) if word in SYMBOLS else ()


@unittest.skipUnless(READY, "tree-sitter Python is not installed")
class PythonUseTests(unittest.TestCase):
    def test_calls_the_index_names_as_a_redis_client_method(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        tree = make_parser("python", ".py").parse(SOURCE.encode())
        found = python_candidates(tree, SOURCE.encode(), "vote/app.py")
        uses = python_uses(found, FakeIndex())
        self.assertEqual(
            sorted((u.line, u.method, u.client, u.store) for u in uses),
            [
                (9, "rpush", "redis-py", "redis"),
                (10, "execute", "redis-py", "redis"),
                (10, "pipeline", "redis-py", "redis"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
