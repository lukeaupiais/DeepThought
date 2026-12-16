"""Where a TypeScript Redis client is built from a deployed address."""

import importlib.util
import unittest

from deepthought.analysis.tools.service_contracts.environment.datastores import (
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
QUEUE = """import { createClient } from "redis";
import { Cluster } from "ioredis";
const settings = loadSettings();
export function queue() {
    // The address is the library's url option, whatever the key is called.
    return createClient({ url: settings.queue.conn, password: settings.queue.server });
}
export function sessions() {
    const nodes = [{ host: process.env.SESSIONS_NODE, port: 6379 }];
    return new Cluster(nodes, { redisOptions: { password: process.env.SESSIONS_HOST } });
}
"""
REDIS = "scip-typescript npm ioredis 5.3.2 `built/Redis.d.ts`/Redis#"
CLUSTER = "scip-typescript npm ioredis 5.3.2 `built/cluster/index.d.ts`/Cluster#"
CREATE_CLIENT = "scip-typescript npm redis 4.6.0 `dist/index.d.ts`/createClient()."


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
        return {
            "Redis": (REDIS,),
            "Cluster": (CLUSTER,),
            "createClient": (CREATE_CLIENT,),
        }.get(self.word(file, line, column), ())

    def definition_sites(self, file, line, column):
        if self.word(file, line, column) == "newRedisClient":
            return (("db/client.ts", 2, CLIENT.split("\n")[1].index("newRedisClient")),)
        return ()


@unittest.skipUnless(READY, "tree-sitter TypeScript is not installed")
class ScriptAddressTests(unittest.TestCase):
    def test_addresses_of_clients_built_directly_and_through_a_factory(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        files = {
            "db/client.ts": CLIENT,
            "server/module.ts": MODULE,
            "server/queue.ts": QUEUE,
        }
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
                ("server/queue.ts", 6, "node-redis", "script-config", "queue.conn"),
                ("server/queue.ts", 10, "ioredis", "script-env", "SESSIONS_NODE"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
