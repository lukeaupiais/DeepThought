"""Python destinations read from a configuration document the code loads
itself (yaml.safe_load, json.load, tomllib.load of a fixed file), folded to
the text that document sets."""

from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.brokers import mqtt_topics
from deepthought.analysis.tools.service_contracts.environment.config_documents import (
    ConfigDocuments,
    PythonConfigReads,
)
from deepthought.analysis.tools.service_contracts.values.folding import (
    Folder,
    config_values,
    lists_fold,
    module_constants,
)
from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from deepthought.analysis.tools.service_contracts.values.python_constants import (
    ModuleConstants,
)
from test_python_jobs import READY

STD = "scip-python python python-stdlib 3.11 "
YAML = "scip-python python PyYAML 6.0.2 yaml/"
PAHO = "scip-python python paho-mqtt 2.1.0 `paho.mqtt.client`/Client#"

CONFIG_YAML = """mqtt:
  topics:
    state: plant/state
    alert: plant/alert
  port: 1883
  list: [a/one, a/two]
"""

COMMON = b"""from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
with open(ROOT / "config" / "config.yaml") as f:
    CONFIG = yaml.safe_load(f)
"""

APP = b"""import json
import os
import sys
import tomllib
from pathlib import Path

import yaml

from common import CONFIG

config = None


def load_config():
    global config
    with open("./service/settings.yml") as handle:
        config = yaml.safe_load(handle)


def load(path="config/config.yaml"):
    with open(path, "r") as stream:
        return yaml.safe_load(stream)


def run(client):
    client.subscribe(CONFIG["mqtt"]["topics"]["state"])
    cfg = CONFIG["mqtt"]
    client.publish(cfg["topics"]["alert"] + "/x", "1")
    client.publish(cfg.get("missing", "fallback/topic"), "1")
    client.publish(config["broker"]["topic"], "1")
    client.publish(load()["mqtt"]["topics"]["state"], "1")
    other = yaml.safe_load(open(sys.argv[1]))
    client.publish(other["topic"], "1")
    env = yaml.safe_load(open(os.environ["CFG"]))
    client.publish(env["topic"], "1")
    client.publish(CONFIG["mqtt"]["nope"], "1")
    client.publish(CONFIG["mqtt"]["port"], "1")
    data = json.loads(Path(os.path.dirname(__file__), "c.json").read_text())
    client.publish(data["topic"], "1")
    toml = tomllib.load(open("svc.toml", "rb"))
    client.publish(toml["topic"], "1")
    both = yaml.safe_load(open("twice.yaml"))
    client.publish(both["topic"], "1")
    client.subscribe(CONFIG["mqtt"]["list"])
"""


class _Index:
    """A scip-python index: references (symbols) and definition sites, each
    at a written token's position."""

    def __init__(self, sources, references, definitions):
        self.sources = sources
        self.at, self.sites = {}, {}
        for (file, token, nth, offset), symbol in references.items():
            line, column = self.position(file, token, nth)
            self.at.setdefault((file, line, column + offset), set()).add(symbol)
        for (file, token, nth), (defined, name, at) in definitions.items():
            self.sites[(file, *self.position(file, token, nth))] = (
                defined,
                *self.position(defined, name, at),
            )

    def position(self, file, token, nth):
        content = self.sources[file]
        start = -1
        for _ in range(nth + 1):
            start = content.index(token.encode(), start + 1)
        line = content.count(b"\n", 0, start) + 1
        return line, start - (content.rfind(b"\n", 0, start) + 1)

    def symbols(self, file, line, column):
        return tuple(sorted(self.at.get((file, line, column), ())))

    def definition_sites(self, file, line, column):
        site = self.sites.get((file, line, column))
        return (site,) if site else ()


def _references():
    found = {
        ("src/common.py", "Path(__file__)", 0, 0): STD + "pathlib/Path#",
        ("src/common.py", "resolve()", 0, 0): STD + "pathlib/Path#resolve().",
        ("src/common.py", "parents[", 0, 0): STD + "pathlib/PurePath#parents().",
        ("src/common.py", "open(", 0, 0): STD + "builtins/open().",
        ("src/common.py", "safe_load", 0, 0): YAML + "safe_load().",
        ("src/app.py", "Path(os", 0, 0): STD + "pathlib/Path#",
        ("src/app.py", "dirname", 0, 0): STD + "posixpath/dirname().",
        ("src/app.py", "read_text", 0, 0): STD + "pathlib/Path#read_text().",
        ("src/app.py", "loads(", 0, 0): STD + "json/loads().",
        ("src/app.py", "tomllib.load(", 0, 8): STD + "tomllib/load().",
    }
    for nth in range(6):
        found[("src/app.py", "open(", nth, 0)] = STD + "builtins/open()."
    for nth in range(5):
        found[("src/app.py", "safe_load", nth, 0)] = YAML + "safe_load()."
    for nth in range(11):
        found[("src/app.py", "client.publish(", nth, 7)] = PAHO + "publish()."
    for nth in range(2):
        found[("src/app.py", "client.subscribe(", nth, 7)] = PAHO + "subscribe()."
    return found


def _definitions():
    found = {("src/app.py", "load()[", 0): ("src/app.py", "load(path", 0)}
    for nth in range(1, 6):
        found[("src/app.py", "CONFIG", nth)] = ("src/common.py", "CONFIG", 0)
    return found


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class PythonConfigReadsTests(unittest.TestCase):
    def setUp(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        for name, text in {
            "config/config.yaml": CONFIG_YAML,
            "service/settings.yml": "broker:\n  topic: svc/events\n",
            "src/c.json": '{"topic": "json/topic"}',
            "svc.toml": 'topic = "toml/topic"\n',
            # A relative path two working directories could mean.
            "twice.yaml": "topic: one\n",
            "src/twice.yaml": "topic: two\n",
        }.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding="utf-8")
        self.contents = {"src/common.py": COMMON, "src/app.py": APP}
        parser = make_parser("python", ".py")
        self.sources = {f: (parser.parse(c), c) for f, c in self.contents.items()}
        self.index = _Index(self.contents, _references(), _definitions())
        self.used = []
        self.reads = PythonConfigReads(
            ConfigDocuments(root), self.index, self.sources, self.used
        )

    def tearDown(self):
        self.directory.cleanup()

    def _scope(self):
        import contextlib

        scope = contextlib.ExitStack()
        scope.enter_context(
            config_values({c: self.reads for _, c in self.sources.values()})
        )
        scope.enter_context(
            module_constants(
                {
                    c: ModuleConstants(self.index, self.sources)
                    for _, c in self.sources.values()
                }
            )
        )
        return scope

    def test_destinations(self):
        tree, content = self.sources["src/app.py"]
        with self._scope():
            found, unread = mqtt_topics.endpoints(
                "src/app.py", "python", tree, content, self.index, "r", ()
            )
        self.assertEqual(
            sorted((e.role, e.destination, e.line, e.config) for e in found),
            sorted(
                [
                    # Through a name the module imports from the one loading it.
                    (
                        "consume",
                        "plant/state",
                        26,
                        (("mqtt.topics.state", "config/config.yaml"),),
                    ),
                    # A list of strings: each item.
                    ("consume", "a/one", 44, (("mqtt.list", "config/config.yaml"),)),
                    ("consume", "a/two", 44, (("mqtt.list", "config/config.yaml"),)),
                    # Through a name bound to a part of the mapping.
                    (
                        "publish",
                        "plant/alert/x",
                        28,
                        (("mqtt.topics.alert", "config/config.yaml"),),
                    ),
                    # .get of a key the document does not set: its default.
                    ("publish", "fallback/topic", 29, ()),
                    # A module name a function declaring it global assigns.
                    (
                        "publish",
                        "svc/events",
                        30,
                        (("broker.topic", "service/settings.yml"),),
                    ),
                    # A function's one return, its default path from the
                    # working directory above the reading file.
                    (
                        "publish",
                        "plant/state",
                        31,
                        (("mqtt.topics.state", "config/config.yaml"),),
                    ),
                    # An integer is its text.
                    ("publish", "1883", 37, (("mqtt.port", "config/config.yaml"),)),
                    # json.loads of Path(...).read_text() beside __file__.
                    ("publish", "json/topic", 39, (("topic", "src/c.json"),)),
                    # tomllib.load of a file opened in binary.
                    ("publish", "toml/topic", 41, (("topic", "svc.toml"),)),
                ]
            ),
        )
        # A path from argv or an environment variable without a value, a
        # key the document does not set, and a relative path that two
        # working directories could mean are not read.
        self.assertEqual(
            sorted(u.line for u in unread if u.reason == "destination_not_literal"),
            [33, 35, 36, 43],
        )

    def test_not_a_loaded_document(self):
        tree, content = self.sources["src/app.py"]
        folder = Folder("python", tree.root_node, content)
        call = next(
            n
            for n in _nodes(tree.root_node)
            if n.type == "subscript" and n.text == b'other["topic"]'
        )
        with self._scope():
            self.assertEqual(folder.evaluate(call), PLACEHOLDER)
            self.assertIsNone(self.reads.value(call, folder))
        self.assertEqual(self.used, [])

    def test_list_only_where_lists_fold(self):
        tree, content = self.sources["src/app.py"]
        folder = Folder("python", tree.root_node, content)
        node = next(
            n
            for n in _nodes(tree.root_node)
            if n.type == "subscript" and n.text == b'CONFIG["mqtt"]["list"]'
        )
        with self._scope():
            self.assertEqual(folder.evaluate(node), PLACEHOLDER)
            with lists_fold():
                self.assertEqual(folder.evaluate(node), "a/one\x1ea/two")


def _nodes(root):
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(node.named_children)


class ParsedDocumentsTests(unittest.TestCase):
    def test_parsed_by_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "a").mkdir()
            (root / "a/settings.yaml").write_text("Topic: x\n---\nb: 1\n")
            (root / "package.json").write_text('{"name": "p"}')
            documents = ConfigDocuments(root)
            self.assertEqual(
                documents.parsed("a/settings.yaml"), [{"Topic": "x"}, {"b": 1}]
            )
            self.assertIsNone(documents.parsed("package.json"))
            self.assertIsNone(documents.parsed("missing.yaml"))


if __name__ == "__main__":
    unittest.main()
