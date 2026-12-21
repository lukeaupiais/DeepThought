"""Python names another module defines, folded to that module's value."""

import importlib.util
import unittest

from deepthought.analysis.tools.service_contracts.environment.environment_reads import (
    EnvironmentValues,
    environment_value,
)
from deepthought.analysis.tools.service_contracts.values.folding import (
    Folder,
    environment_values,
    module_constants,
)
from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from deepthought.analysis.tools.service_contracts.values.python_constants import (
    ModuleConstants,
)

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

    def symbols(self, file, line, column):
        return ()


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


ENUMS = b"""import enum
from enum import Enum, StrEnum


class Queues(StrEnum):
    ORDERS = "orders"


class Kinds(str, enum.Enum):
    PAID = "paid"


class Levels(Enum):
    HIGH = "high"
"""

USES = b"""from app.names import Queues, Kinds, Levels


def send(producer):
    producer.send(Queues.ORDERS)
    producer.send(Kinds.PAID)
    producer.send(Levels.HIGH)
    producer.send(Levels.HIGH.value)
"""

STDLIB = "scip-python python python-stdlib 3.11 "


class _EnumIndex(_Index):
    """Also the symbols scip-python gives the enum classes' bases."""

    def __init__(self, defined, bases):
        super().__init__(defined)
        self.bases = bases

    def definition_sites(self, file, line, column):
        site = self.defined.get((file, line, column))
        return (site,) if site else ()

    def symbols(self, file, line, column):
        return self.bases.get((file, line, column), ())


NAMESPACES = b"""from enum import Enum


class Jobs:
    SEND = "send_mail"
    TWICE = "a"
    TWICE = "b"

    @classmethod
    def rename(cls):
        cls.MOVED = "other"

    MOVED = "moved"


class Color(Enum):
    RED = "red"
"""

READS = b"""from app.names import Jobs, Color


def enqueue(pool, job):
    pool.enqueue_job(Jobs.SEND)
    pool.enqueue_job(Jobs.TWICE)
    pool.enqueue_job(Jobs.MOVED)
    pool.enqueue_job(Color.RED)
    pool.enqueue_job(job.SEND)
"""


@unittest.skipUnless(READY, "tree-sitter Python grammar is not installed")
class ClassConstantTests(unittest.TestCase):
    def test_constants_read_through_a_plain_class_fold(self):
        names, reads = _parse(NAMESPACES), _parse(READS)
        defined = {
            ("app/main.py", *_at(READS, 5, "SEND")): ("app/names.py", 5, 4),
            ("app/main.py", *_at(READS, 6, "TWICE")): ("app/names.py", 7, 4),
            ("app/main.py", *_at(READS, 7, "MOVED")): ("app/names.py", 13, 4),
            ("app/main.py", *_at(READS, 8, "RED")): ("app/names.py", 17, 4),
            ("app/main.py", *_at(READS, 9, "SEND")): ("app/names.py", 5, 4),
        }
        symbols = {
            ("app/main.py", *_at(READS, line, "Jobs")): ("w app/names/Jobs#",)
            for line in (5, 6, 7)
        }
        symbols[("app/main.py", *_at(READS, 8, "Color"))] = ("w app/names/Color#",)
        symbols[("app/names.py", *_at(NAMESPACES, 16, "Enum"))] = (
            STDLIB + "enum/Enum#",
        )
        modules = ModuleConstants(
            _EnumIndex(defined, symbols),
            {"app/names.py": (names, NAMESPACES), "app/main.py": (reads, READS)},
        )
        with module_constants({READS: modules}):
            folder = Folder("python", reads.root_node, READS)
            sent = []
            stack = [reads.root_node]
            while stack:
                node = stack.pop()
                if node.type == "call":
                    argument = node.child_by_field_name("arguments").named_children[0]
                    sent.append(folder.evaluate(argument))
                stack.extend(reversed(node.named_children))
        # Bound twice, assigned again through cls, an Enum member, read
        # through an instance: not folded.
        self.assertEqual(
            sent, ["send_mail", PLACEHOLDER, PLACEHOLDER, PLACEHOLDER, PLACEHOLDER]
        )


@unittest.skipUnless(READY, "tree-sitter Python grammar is not installed")
class StringEnumTests(unittest.TestCase):
    def test_members_of_string_enums_fold_to_their_string(self):
        enums, uses = _parse(ENUMS), _parse(USES)
        defined = {
            ("app/main.py", *_at(USES, 5, "ORDERS")): ("app/names.py", 6, 4),
            ("app/main.py", *_at(USES, 6, "PAID")): ("app/names.py", 10, 4),
            ("app/main.py", *_at(USES, 7, "HIGH")): ("app/names.py", 14, 4),
            ("app/main.py", *_at(USES, 8, "HIGH")): ("app/names.py", 14, 4),
        }
        bases = {
            ("app/names.py", *_at(ENUMS, 5, "StrEnum")): (STDLIB + "enum/StrEnum#",),
            ("app/names.py", *_at(ENUMS, 9, "str")): (STDLIB + "builtins/str#",),
            ("app/names.py", *_at(ENUMS, 9, "Enum")): (STDLIB + "enum/Enum#",),
            ("app/names.py", *_at(ENUMS, 13, "Enum")): (STDLIB + "enum/Enum#",),
        }
        modules = ModuleConstants(
            _EnumIndex(defined, bases),
            {"app/names.py": (enums, ENUMS), "app/main.py": (uses, USES)},
        )
        with module_constants({USES: modules}):
            folder = Folder("python", uses.root_node, USES)
            sent = []
            stack = [uses.root_node]
            while stack:
                node = stack.pop()
                if node.type == "call":
                    argument = node.child_by_field_name("arguments").named_children[0]
                    sent.append(folder.evaluate(argument))
                stack.extend(reversed(node.named_children))
        # A plain Enum member is the member, not its value; its ``value``
        # is the value its class gives it.
        self.assertEqual(sent, ["orders", "paid", PLACEHOLDER, "high"])


SETTINGS = b"""from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Base(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="APP_")


class Settings(Base):
    QUEUE: str = "jobs"
    TOPIC: str = Field("orders", alias="ORDERS_TOPIC")
    REQUIRED: str


class Plain:
    QUEUE = "plain"


settings = Settings()
"""

WORKER = b"""from app.settings import settings, Plain


def send(producer):
    producer.send(settings.QUEUE)
    producer.send(settings.TOPIC)
    producer.send(settings.REQUIRED)
    producer.send(Plain.QUEUE)
"""

_SETTINGS_BASE = (
    "scip-python python pydantic-settings 2.0 `pydantic_settings.main`/BaseSettings#"
)


class _SettingsIndex:
    """scip-python's view of WORKER and SETTINGS: field reads defined in the
    class body, Settings' base defined in the same file, Base's base the
    library class."""

    def __init__(self, defined, symbols):
        self.defined, self.symbol_at = defined, symbols

    def definition_sites(self, file, line, column):
        site = self.defined.get((file, line, column))
        return (site,) if site else ()

    def symbols(self, file, line, column):
        return self.symbol_at.get((file, line, column), ())


class _Unit:
    def __init__(self, environment):
        self.environment = tuple(environment.items())

    def env(self, name):
        return dict(self.environment).get(name, "")


@unittest.skipUnless(READY, "tree-sitter Python grammar is not installed")
class SettingsFieldTests(unittest.TestCase):
    def setUp(self):
        settings_tree, worker_tree = _parse(SETTINGS), _parse(WORKER)
        s, w = "app/settings.py", "app/worker.py"
        defined = {
            (w, *_at(WORKER, 5, "QUEUE")): (s, 10, 4),
            (w, *_at(WORKER, 6, "TOPIC")): (s, 11, 4),
            (w, *_at(WORKER, 7, "REQUIRED")): (s, 12, 4),
            (w, *_at(WORKER, 8, "QUEUE")): (s, 16, 4),
            (s, *_at(SETTINGS, 9, "Base")): (s, 5, 6),
        }
        symbols = {(s, *_at(SETTINGS, 5, "BaseSettings")): (_SETTINGS_BASE,)}
        self.modules = ModuleConstants(
            _SettingsIndex(defined, symbols),
            {s: (settings_tree, SETTINGS), w: (worker_tree, WORKER)},
        )
        self.tree = worker_tree

    def sent(self, units=()):
        with (
            module_constants({WORKER: self.modules}),
            environment_values(
                {
                    WORKER: EnvironmentValues(
                        "python",
                        self.tree.root_node,
                        WORKER,
                        lambda name, fallback, case_sensitive=True: environment_value(
                            name, fallback, units, case_sensitive
                        ),
                    )
                }
            ),
        ):
            folder = Folder("python", self.tree.root_node, WORKER)
            values = {}
            stack = [self.tree.root_node]
            while stack:
                node = stack.pop()
                if node.type == "call":
                    arguments = node.child_by_field_name("arguments").named_children
                    values[node.start_point.row + 1] = folder.evaluate(arguments[0])
                stack.extend(reversed(node.named_children))
            return values

    def test_defaults(self):
        values = self.sent()
        self.assertEqual(values[5], "jobs")
        self.assertEqual(values[6], "orders")
        # No default and no deployment value: unknown.
        self.assertEqual(values[7], PLACEHOLDER)
        # A plain class attribute is not a setting.
        self.assertEqual(values[8], PLACEHOLDER)

    def test_deployed_environment(self):
        # The inherited prefix, matched in any case; the alias without it.
        values = self.sent(
            [_Unit({"app_queue": "jobs-v2", "ORDERS_TOPIC": "orders-v2"})]
        )
        self.assertEqual(values[5], "jobs-v2")
        self.assertEqual(values[6], "orders-v2")
        # Unset where the worker runs, so the field's own default.
        self.assertEqual(self.sent([_Unit({"QUEUE": "x"})])[5], "jobs")

    def test_fields_read_variables(self):
        deployed = {"app_queue"}

        def spelling(file, name):
            match = [k for k in deployed if k.lower() == name.lower()]
            return match[0] if match else name.upper()

        reads = self.modules.settings_reads(spelling)
        self.assertEqual(
            [(r.file, r.line, r.name, r.function) for r in reads],
            [
                ("app/settings.py", 10, "app_queue", "pydantic-settings"),
                ("app/settings.py", 11, "ORDERS_TOPIC", "pydantic-settings"),
                ("app/settings.py", 12, "APP_REQUIRED", "pydantic-settings"),
            ],
        )


TOPICS = b"""PREFIX = "ecv/v1"


def event_topic(device_id):
    'The topic of a device.'
    return f"{PREFIX}/{device_id}/event"


def two_steps(device_id):
    name = device_id
    return name


def checked(device_id):
    if not device_id.isalnum():
        raise ValueError(device_id)
    return f"{PREFIX}/{device_id}/state"
"""

PUBLISHER = b"""from app.topics import checked, event_topic, two_steps


class Publisher:
    def __init__(self, client, device_id):
        self.client = client
        self.topic = event_topic("cam-1")
        self.other = event_topic(device_id)

    def send(self):
        self.client.publish(self.topic)
        self.client.publish(self.other)
        self.client.publish(two_steps("x"))
        self.client.publish(event_topic(device_id="x"))
        self.client.publish(checked("cam-2"))
"""


class _Functions:
    """definition_sites of each call of PUBLISHER's functions: TOPICS's
    definitions."""

    def __init__(self, defined):
        self.defined = defined

    def definition_sites(self, file, line, column):
        site = self.defined.get((line, column)) if file == "app/main.py" else None
        return (site,) if site else ()

    def symbols(self, file, line, column):
        return ()


@unittest.skipUnless(READY, "tree-sitter Python grammar is not installed")
class FunctionReturnTests(unittest.TestCase):
    def test_returned_values_and_instance_attributes(self):
        topics, publisher = _parse(TOPICS), _parse(PUBLISHER)
        event = ("app/topics.py", 4, 4)
        defined = {
            _at(PUBLISHER, 7, "event_topic"): event,
            _at(PUBLISHER, 8, "event_topic"): event,
            _at(PUBLISHER, 13, "two_steps"): ("app/topics.py", 9, 4),
            _at(PUBLISHER, 14, "event_topic"): event,
            _at(PUBLISHER, 15, "checked"): ("app/topics.py", 14, 4),
        }
        modules = ModuleConstants(
            _Functions(defined),
            {
                "app/topics.py": (topics, TOPICS),
                "app/main.py": (publisher, PUBLISHER),
            },
        )
        with module_constants({PUBLISHER: modules}):
            folder = Folder("python", publisher.root_node, PUBLISHER)
            values = []
            stack = [publisher.root_node]
            while stack:
                node = stack.pop()
                function = node.child_by_field_name("function")
                if (
                    node.type == "call"
                    and function.type == "attribute"
                    and function.child_by_field_name("attribute").text == b"publish"
                ):
                    arguments = node.child_by_field_name("arguments").named_children
                    values.append(
                        (node.start_point.row + 1, folder.evaluate(arguments[0]))
                    )
                stack.extend(reversed(node.named_children))
        self.assertEqual(
            values,
            [
                # Set once in __init__ from a one-return function.
                (11, "ecv/v1/cam-1/event"),
                # __init__'s parameter is not fixed.
                (12, f"ecv/v1/{PLACEHOLDER}/event"),
                # The last statement is the only return: what runs before it
                # (a local name, a guard raising on a bad argument) is
                # followed.
                (13, "x"),
                # Keyword arguments: not followed.
                (14, PLACEHOLDER),
                (15, "ecv/v1/cam-2/state"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
