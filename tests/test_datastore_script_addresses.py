"""Where a TypeScript Redis client is built from a deployed address."""

import importlib.util
import unittest

from deepthought.service_contracts.datastores import (
    script_addresses,
    script_constructions,
)

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

CLIENT = """import { Redis } from "ioredis";
export function newRedisClient(opts: { host: string; port: number }): Redis {
    return new Redis({ port: opts.port, host: opts.host });
}
"""
MODULE = """import { newRedisClient } from "../db/client";
export function bindRedis(config: Config) {
    const [host, port] = config.redis.address.split(":");
    const password = process.env.REDIS_PASSWORD;
    return newRedisClient({ host, port: Number(port), password });
}
export function cache() {
    return new Redis(process.env.CACHE_REDIS_URL);
}
export function other(config: Config) {
    return newThing(config.search.host);
}
"""
REDIS = "scip-typescript npm ioredis 5.3.2 `built/Redis.d.ts`/Redis#"


class FakeIndex:
    """symbols() and definition_sites() of a SCIP index: ``Redis`` is
    ioredis's class, and ``newRedisClient`` is defined in db/client.ts."""

    def __init__(self, files):
        self.files = files

    def word(self, file, line, column):
        text = self.files[file].split("\n")[line - 1]
        end = column
        while end < len(text) and (text[end].isalnum() or text[end] == "_"):
            end += 1
        return text[column:end]

    def symbols(self, file, line, column):
        return (REDIS,) if self.word(file, line, column) == "Redis" else ()

    def definition_sites(self, file, line, column):
        if self.word(file, line, column) == "newRedisClient":
            return (("db/client.ts", 2, CLIENT.split("\n")[1].index("newRedisClient")),)
        return ()


@unittest.skipUnless(READY, "tree-sitter TypeScript is not installed")
class ScriptAddressTests(unittest.TestCase):
    def test_addresses_of_clients_built_directly_and_through_a_factory(self):
        from deepthought.syntax import make_parser

        files = {"db/client.ts": CLIENT, "server/module.ts": MODULE}
        found = []
        for name, text in files.items():
            content = text.encode()
            tree = make_parser("typescript", ".ts").parse(content)
            found.extend(script_constructions(tree, content, name))
        addresses = script_addresses(found, FakeIndex(files))
        self.assertEqual(
            sorted((a.file, a.line, a.client, a.source, a.key) for a in addresses),
            [
                ("server/module.ts", 5, "ioredis", "script-config", "redis.address"),
                ("server/module.ts", 8, "ioredis", "script-env", "CACHE_REDIS_URL"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
