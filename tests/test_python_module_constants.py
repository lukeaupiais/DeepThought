"""Python names another module defines, folded to that module's value."""

import importlib.util
import unittest

from deepthought.service_contracts.environment_reads import (
    EnvironmentValues,
    environment_value,
)
from deepthought.service_contracts.folding import (
    Folder,
    environment_values,
    module_constants,
)
from deepthought.service_contracts.http import PLACEHOLDER
from deepthought.service_contracts.python_constants import ModuleConstants

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)

CONFIG = b"""import os

PREFIX = "shop"
TOPIC = PREFIX + ".orders"
QUEUE = os.getenv("QUEUE", "jobs")
TWICE = "a"
TWICE = "b"


class Names:
    INNER = "inner"
"""

APP = b"""from app.config import TOPIC, TWICE, Names
from app import config


def send(producer, TOPIC_ARG):
    local = "mine"
    producer.send(TOPIC)
    producer.send(config.QUEUE)
    producer.send(TWICE)
    producer.send(Names.INNER)
    producer.send(local)
    producer.send(TOPIC_ARG)
"""


class _Index:
    """definition_sites as scip-python gives them: each name of APP that
    CONFIG defines, at its top-level assignment."""

    def __init__(self, defined):
        self.defined = defined  # {(line, column): (file, line, column)}

    def definition_sites(self, file, line, column):
        if file != "app/main.py":
            return None
        site = self.defined.get((line, column))
        return (site,) if site else ()


def _parse(content):
    import tree_sitter_python
    from tree_sitter import Language, Parser

    return Parser(Language(tree_sitter_python.language())).parse(content)


def _at(content, line, token, occurrence=0):
    text = content.decode().split("\n")[line - 1]
    column = -1
    for _ in range(occurrence + 1):
        column = text.index(token, column + 1)
    return line, column


@unittest.skipUnless(READY, "tree-sitter Python grammar is not installed")
class ModuleConstantTests(unittest.TestCase):
    def setUp(self):
        config_tree, app_tree = _parse(CONFIG), _parse(APP)
        defined = {
            _at(APP, 7, "TOPIC"): ("app/config.py", 4, 0),
            _at(APP, 8, "QUEUE"): ("app/config.py", 5, 0),
            _at(APP, 9, "TWICE"): ("app/config.py", 7, 0),
            _at(APP, 10, "INNER"): ("app/config.py", 11, 4),
        }
        self.modules = ModuleConstants(
            _Index(defined),
            {"app/config.py": (config_tree, CONFIG), "app/main.py": (app_tree, APP)},
        )
        self.tree = app_tree

    def sent(self, units=()):
        with (
            module_constants({APP: self.modules}),
            environment_values(
                {
                    APP: EnvironmentValues(
                        "python",
                        self.tree.root_node,
                        APP,
                        lambda name, fallback: environment_value(name, fallback, units),
                    )
                }
            ),
        ):
            folder = Folder("python", self.tree.root_node, APP)
            values = []
            stack = [self.tree.root_node]
            while stack:
                node = stack.pop()
                if node.type == "call":
                    arguments = node.child_by_field_name("arguments").named_children
                    values.append(
                        (node.start_point.row + 1, folder.evaluate(arguments[0]))
                    )
                stack.extend(reversed(node.named_children))
            return values

    def test_values(self):
        self.assertEqual(
            self.sent(),
            [
                (7, "shop.orders"),
                # The other module's environment read, where this file runs.
                (8, "jobs"),
                # Bound twice, a class attribute, a parameter: not followed.
                (9, PLACEHOLDER),
                (10, PLACEHOLDER),
                (11, "mine"),
                (12, PLACEHOLDER),
            ],
        )

    def test_environment_of_the_importing_file(self):
        class Unit:
            def env(self, name):
                return "jobs-v2" if name == "QUEUE" else ""

        self.assertEqual(dict(self.sent([Unit()]))[8], "jobs-v2")


if __name__ == "__main__":
    unittest.main()
