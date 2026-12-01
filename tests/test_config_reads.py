"""Configuration keys JavaScript and TypeScript code reads."""

import importlib.util
import unittest

from deepthought.service_contracts.environment_reads import javascript_config_reads

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

SOURCE = """class Server {
    constructor(private readonly config: Config, private serverConfig: Config) {}
    start() {
        const [host, port] = this.config.redis.address.split(":");
        listen(config.hostUrl, this.serverConfig.db.port);
        return other.redis.address + this.client.config;
    }
}
"""


@unittest.skipUnless(READY, "tree-sitter TypeScript is not installed")
class ScriptConfigReadTests(unittest.TestCase):
    def test_chains_read_from_a_configuration_object(self):
        from deepthought.syntax import make_parser

        content = SOURCE.encode()
        tree = make_parser("typescript", ".ts").parse(content)
        self.assertEqual(
            [
                (line, key)
                for _, line, _, key in javascript_config_reads("s.ts", tree, content)
            ],
            # A method call ends the chain; other.redis and a config field of
            # another object are not configuration objects.
            [(4, "redis.address"), (5, "hosturl"), (5, "db.port")],
        )


if __name__ == "__main__":
    unittest.main()
