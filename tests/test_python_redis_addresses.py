"""Python Redis clients built from environment variables (redis-py)."""

import importlib.util
import unittest

from deepthought.analysis.tools.service_contracts.environment.datastores import (
    python_addresses,
    python_constructions,
)
from deepthought.analysis.tools.service_contracts.environment.environment_reads import (
    EnvRead,
    python_reads,
)

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)

SETTINGS = b"""import os

from pydantic import Field
from pydantic_settings import BaseSettings

ENV = os.getenv("ENV", "dev")


class Settings(BaseSettings):
    CACHE_REDIS_URL: str = "redis://localhost:6379/2"
    # Read from a variable named at run time: unknown.
    QUEUE_REDIS_URL: str = Field("redis://localhost", alias=f"redis_{ENV}")


settings = Settings()
"""

CACHE = b"""import os

import redis
from redis import asyncio as aioredis

from app.settings import settings

HOST = os.getenv("REDIS_HOST", "localhost")


def clients():
    port = int(os.environ["REDIS_PORT"])
    a = redis.Redis(HOST, port)
    b = aioredis.Redis.from_url(settings.CACHE_REDIS_URL, socket_timeout=2)
    c = redis.Redis(host="cache", password=os.getenv("REDIS_PASSWORD"))
    d = len(os.getenv("NOT_REDIS", ""))
    e = redis.Redis.from_url(settings.QUEUE_REDIS_URL)
"""

_REDIS = "scip-python python redis 5.0.1 `redis.client`/Redis#"


def _parse(content):
    import tree_sitter_python
    from tree_sitter import Language, Parser

    return Parser(Language(tree_sitter_python.language())).parse(content)


def _at(content, line, token):
    return line, content.decode().split("\n")[line - 1].index(token)


class _Index:
    def __init__(self, defined, symbols):
        self.defined, self.symbol_at = defined, symbols

    def definition_sites(self, file, line, column):
        site = self.defined.get((file, line, column))
        return (site,) if site else ()

    def symbols(self, file, line, column):
        return self.symbol_at.get((file, line, column), ())


@unittest.skipUnless(READY, "tree-sitter Python grammar is not installed")
class PythonRedisAddressTests(unittest.TestCase):
    def test_variables(self):
        c, s = "app/cache.py", "app/settings.py"
        sources = {c: (_parse(CACHE), CACHE), s: (_parse(SETTINGS), SETTINGS)}
        index = _Index(
            {
                (c, *_at(CACHE, 14, "CACHE_REDIS_URL")): (s, 10, 4),
                (c, *_at(CACHE, 17, "QUEUE_REDIS_URL")): (s, 12, 4),
            },
            {
                (s, *_at(SETTINGS, 9, "BaseSettings")): (
                    "scip-python python pydantic-settings 2.0 "
                    "`pydantic_settings.main`/BaseSettings#",
                ),
                (c, *_at(CACHE, 17, "from_url")): (_REDIS + "from_url().",),
                (c, *_at(CACHE, 13, "Redis")): (_REDIS,),
                (c, *_at(CACHE, 14, "from_url")): (_REDIS + "from_url().",),
                (c, *_at(CACHE, 15, "Redis")): (_REDIS,),
                (c, *_at(CACHE, 16, "len")): (
                    "scip-python python python-stdlib 3.11 builtins/len().",
                ),
            },
        )
        reads = {
            c: python_reads(c, sources[c][0], CACHE),
            # The settings field's read, as settings_reads gives it.
            s: [
                *python_reads(s, sources[s][0], SETTINGS),
                EnvRead(s, 10, 4, "CACHE_REDIS_URL", "pydantic-settings"),
            ],
        }
        found = python_constructions(sources[c][0], CACHE, c)
        self.assertEqual(
            sorted(
                (a.line, a.key) for a in python_addresses(found, index, reads, sources)
            ),
            [
                # Host bound at module level, port in the function.
                (13, "REDIS_HOST"),
                (13, "REDIS_PORT"),
                # The settings field in another module.
                (14, "CACHE_REDIS_URL"),
                # A password is not the address; the host is literal; the
                # last client's variable is named at run time.
            ],
        )


if __name__ == "__main__":
    unittest.main()
