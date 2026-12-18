"""Python and Go request URLs built from a function's parameters take what
each call of the function passes, as the SCIP index resolves the calls."""

import functools
import importlib.util
import unittest

from deepthought.analysis.tools.service_contracts.values.folding import Folder
from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from deepthought.analysis.tools.service_contracts.values.indexed_calls import (
    IndexedCalls,
)
from deepthought.analysis.tools.service_contracts.routes.web import extract_web
from deepthought.analysis.tools.tree_sitter.syntax import make_parser

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)
U = PLACEHOLDER

CLIENT = """import requests

SERVICES = {"orders": "http://orders:8000", "users": "http://users:8000"}


def send(url, **kwargs):
    return requests.get(url, **kwargs)


def fetch_order(order_id):
    return send("{0}/orders/{1}".format(SERVICES["orders"], order_id))


def fetch_user(name):
    return send(url=f"{SERVICES['users']}/users/{name}")


def fetch_twice(path):
    return send(SERVICES["orders"] + path)


def summary():
    fetch_twice("/summary")
    fetch_twice("/totals")


class Client:
    def _post(self, path, payload=None):
        return requests.post("http://users:8000" + path, json=payload)

    def rename(self, name):
        return self._post("/me", {"name": name})


class Orders:
    def __init__(self, base, timeout=5):
        self.base = base

    def health(self):
        return requests.get(self.base + "/health")


def make():
    return Orders("http://orders:8000")


def batch():
    def remove(path):
        return requests.delete("http://orders:8000" + path)

    remove("/batch")
"""

# Calls in another module, through the module and by name.
OTHER = """from app import client
from app.client import send


def health():
    client.send("http://orders:8000/health")
    send("http://users:8000/health")
    # Resolved elsewhere by the index: not a call of client.send.
    other.send("http://other:1/x")
"""


class _Index:
    """A stand-in for a scip-python index: a written callee resolves to the
    ``def`` of that name in app/client.py, except for ``other.send``."""

    def __init__(self, sources):
        self.sources = sources
        self.defined = {}
        tree, content = sources["app/client.py"]
        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            if node.type in ("function_definition", "class_definition"):
                name = node.child_by_field_name("name")
                self.defined[content[name.start_byte : name.end_byte].decode()] = (
                    "app/client.py",
                    name.start_point.row + 1,
                    name.start_point.column,
                )
            stack.extend(node.named_children)

    def definition_sites(self, file, line, column):
        tree, content = self.sources[file]
        text = content.decode().splitlines()[line - 1]
        name = text[column:].split("(")[0]
        if text[:column].rstrip().endswith("other."):
            return ()
        site = self.defined.get(name)
        return (site,) if site else ()


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class PythonCallArgumentTests(unittest.TestCase):
    def setUp(self):
        self.sources = {}
        for file, source in (("app/client.py", CLIENT), ("app/other.py", OTHER)):
            content = source.encode()
            self.sources[file] = (make_parser("python", ".py").parse(content), content)
        self.calls = IndexedCalls(_Index(self.sources), self.sources)

    def requests(self, file="app/client.py"):
        tree, content = self.sources[file]
        _, found, _ = extract_web(
            tree,
            content,
            "r",
            file,
            [],
            "python",
            calls_of=functools.partial(self.calls.calls, file),
        )
        return sorted((r.line, r.method, r.url, r.argument_from) for r in found)

    def test_calls_give_the_url(self):
        self.assertEqual(
            self.requests(),
            [
                (7, "GET", "http://orders:8000/health", ("app/other.py:6",)),
                (7, "GET", "http://orders:8000/orders/" + U, ("app/client.py:11",)),
                # Two levels: summary() -> fetch_twice(path) -> send(url).
                (7, "GET", "http://orders:8000/summary", ("app/client.py:23",)),
                (7, "GET", "http://orders:8000/totals", ("app/client.py:24",)),
                (7, "GET", "http://users:8000/health", ("app/other.py:7",)),
                (7, "GET", "http://users:8000/users/" + U, ("app/client.py:15",)),
                # self._post(...) fills path, after self.
                (29, "POST", "http://users:8000/me", ("app/client.py:32",)),
                # self.base, set from __init__'s parameter: what each call
                # of the class passes.
                (40, "GET", "http://orders:8000/health", ("app/client.py:44",)),
                # A function nested in another, called there by its name.
                (49, "DELETE", "http://orders:8000/batch", ("app/client.py:51",)),
            ],
        )

    def test_test_files_give_values_only_to_test_sites(self):
        self.calls = IndexedCalls(
            _Index(self.sources), self.sources, tests=["app/other.py"]
        )
        self.assertNotIn(
            "http://users:8000/health", [url for _, _, url, _ in self.requests()]
        )

    def test_without_calls_the_url_stays_unknown(self):
        tree, content = self.sources["app/client.py"]
        _, found, _ = extract_web(tree, content, "r", "app/client.py", [], "python")
        self.assertEqual(
            sorted((r.line, r.url) for r in found),
            [
                (7, U),
                (29, "http://users:8000" + U),
                (40, U + "/health"),
                (49, "http://orders:8000" + U),
            ],
        )


BASE = """import requests


class Api:
    base: str

    def health(self):
        return requests.get(self.base + "/health")
"""

SERVICES = """from app.base import Api
from app import base as b

ORDERS = "http://orders:8000"


class Orders(Api):
    base = ORDERS


class Grouped(b.Api):
    pass


class Users(Grouped):
    base = "http://users:8000"


# Set on the instance: no value.
class Dynamic(Api):
    def __init__(self, url):
        self.base = url
"""


class _ClassIndex:
    """A stand-in for a scip-python index: a written base class name
    resolves to the class of that name in app/base.py or app/services.py."""

    def __init__(self, sources):
        self.sources = sources
        self.defined = {}
        for file, (tree, content) in sources.items():
            stack = [tree.root_node]
            while stack:
                node = stack.pop()
                if node.type == "class_definition":
                    name = node.child_by_field_name("name")
                    self.defined[content[name.start_byte : name.end_byte].decode()] = (
                        file,
                        name.start_point.row + 1,
                        name.start_point.column,
                    )
                stack.extend(node.named_children)

    def definition_sites(self, file, line, column):
        tree, content = self.sources[file]
        text = content.decode().splitlines()[line - 1]
        name = text[column:].split(")")[0].split("(")[0]
        site = self.defined.get(name)
        return (site,) if site else ()


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class PythonSubclassAttributeTests(unittest.TestCase):
    def test_each_subclass_gives_the_attribute(self):
        sources = {}
        for file, source in (("app/base.py", BASE), ("app/services.py", SERVICES)):
            content = source.encode()
            sources[file] = (make_parser("python", ".py").parse(content), content)
        calls = IndexedCalls(_ClassIndex(sources), sources)
        tree, content = sources["app/base.py"]
        _, found, _ = extract_web(
            tree,
            content,
            "r",
            "app/base.py",
            [],
            "python",
            calls_of=functools.partial(calls.calls, "app/base.py"),
        )
        self.assertEqual(
            sorted((r.line, r.url, r.argument_from) for r in found),
            [
                # Dynamic's value is set at run time.
                (8, U + "/health", ()),
                (8, "http://orders:8000/health", ("app/services.py:7",)),
                # Through Grouped, which leaves it unset.
                (8, "http://users:8000/health", ("app/services.py:15",)),
            ],
        )


RABBIT = """import pika


class Worker:
    queue: str
    exchange = "events"

    def run(self, channel):
        channel.queue_bind(queue=self.queue, exchange=self.exchange, routing_key="paid")
        channel.basic_consume(queue=self.queue, on_message_callback=print)


def listen(channel, name):
    channel.basic_consume(queue=name, on_message_callback=print)


def main(channel):
    listen(channel, "audit")


class Email(Worker):
    queue = "email"
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class PythonFoldedConsumerTests(unittest.TestCase):
    def test_callers_and_subclasses_give_the_queue(self):
        from deepthought.analysis.tools.service_contracts.brokers.messaging import (
            extract_messaging,
        )

        content = RABBIT.encode()
        sources = {
            "app/rabbit.py": (make_parser("python", ".py").parse(content), content)
        }

        class _Both(_ClassIndex):
            def definition_sites(self, file, line, column):
                found = super().definition_sites(file, line, column)
                if found:
                    return found
                tree, content = self.sources[file]
                name = content.decode().splitlines()[line - 1][column:].split("(")[0]
                return {"listen": (("app/rabbit.py", 13, 4),)}.get(name, ())

        calls = IndexedCalls(_Both(sources), sources)
        tree, _ = sources["app/rabbit.py"]
        found, _ = extract_messaging(
            tree,
            content,
            "r",
            "app/rabbit.py",
            [],
            "python",
            calls_of=functools.partial(calls.calls, "app/rabbit.py"),
        )
        self.assertEqual(
            sorted((e.destination, e.line, e.argument_from) for e in found),
            [
                ("/audit", 14, ("app/rabbit.py:18",)),
                ("/email", 10, ("app/rabbit.py:21",)),
                ("events/paid", 10, ("app/rabbit.py:21",)),
            ],
        )


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class PythonFoldingTests(unittest.TestCase):
    def value(self, source, expression):
        content = (source + "\nresult = " + expression + "\n").encode()
        tree = make_parser("python", ".py").parse(content)
        folder = Folder("python", tree.root_node, content)
        assignment = tree.root_node.named_children[-1].named_children[0]
        return folder.evaluate(assignment.child_by_field_name("right"))

    def method_value(self, source, expression):
        """The value of ``expression`` (a call in the source) where it is."""
        content = source.encode()
        tree = make_parser("python", ".py").parse(content)
        folder = Folder("python", tree.root_node, content)
        start = content.index(expression.encode())
        node = tree.root_node.descendant_for_byte_range(start, start + len(expression))
        while node.type != "call":
            node = node.parent
        return folder.evaluate(node)

    def test_self_method_call_returns_its_expression(self):
        source = (
            "class Bus:\n"
            "    PREFIX = 'bus'\n"
            "    def topic(self, kind, version='v1'):\n"
            "        return f'{self.PREFIX}/{version}/{kind}'\n"
            "    def send(self):\n"
            "        return self.topic('state')\n"
        )
        self.assertEqual(
            self.method_value(source, "self.topic('state')"), "bus/v1/state"
        )

    def test_self_method_call_another_class_overrides_is_not_fixed(self):
        source = (
            "class Bus:\n"
            "    def topic(self, kind):\n"
            "        return 'bus/' + kind\n"
            "    def send(self):\n"
            "        return self.topic('state')\n"
            "class Other(Bus):\n"
            "    def topic(self, kind):\n"
            "        return 'other/' + kind\n"
        )
        self.assertEqual(self.method_value(source, "self.topic('state')"), PLACEHOLDER)

    def test_format_fills_its_fields(self):
        source = 'HOST = "h"\nPORT = "80"'
        self.assertEqual(self.value(source, '"{}:{}".format(HOST, PORT)'), "h:80")
        self.assertEqual(self.value(source, '"{0}:{0}".format(HOST)'), "h:h")
        self.assertEqual(self.value(source, '"{h}/x".format(h=HOST)'), "h/x")
        self.assertEqual(self.value(source, '"{{}}{}".format(HOST)'), "{}h")
        # A conversion or spec, or a missing argument: unknown.
        self.assertEqual(self.value(source, '"{!r}{:>3}".format(HOST, HOST)'), U + U)
        self.assertEqual(self.value(source, '"{1}".format(HOST)'), U)

    def test_f_strings_fold_their_expressions(self):
        self.assertEqual(self.value('A = "a"', 'f"{A}/b/{A!r}"'), "a/b/" + U)

    def test_dictionary_items(self):
        source = 'D = {"a": "x", "b": "y"}'
        self.assertEqual(self.value(source, 'D["a"]'), "x")
        self.assertEqual(self.value(source, 'D["c"]'), U)
        # A dictionary the file changes is not followed.
        self.assertEqual(self.value(source + '\nD["a"] = "z"', 'D["a"]'), U)
        self.assertEqual(self.value(source + '\nD.update(a="z")', 'D["a"]'), U)


if __name__ == "__main__":
    unittest.main()


GO_CLIENT = """package client

import (
\t"fmt"
\t"net/http"
)

const base = "http://orders:8000"

func get(path string) (*http.Response, error) {
\treturn http.Get(base + path)
}

func send(method, url string) {
\treq, _ := http.NewRequest(method, url, nil)
\t_ = req
}

type Client struct{}

func (c *Client) do(method, path string, args ...string) {
\thttp.NewRequest(method, fmt.Sprintf("%s/api%s", base, path), nil)
}

func use(c *Client, id string) {
\tget("/orders/" + id)
\tsend(http.MethodPost, base+"/orders")
\tc.do("DELETE", fmt.Sprintf("/orders/%s", id))
\tc.do("GET", "/x", "a", "b")
}
"""


class _GoIndex:
    """A written callee resolves to the function or method of that name."""

    def __init__(self, tree, content):
        self.content = content
        self.defined = {}
        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            if node.type in ("function_declaration", "method_declaration"):
                name = node.child_by_field_name("name")
                self.defined[content[name.start_byte : name.end_byte].decode()] = (
                    "client.go",
                    name.start_point.row + 1,
                    name.start_point.column,
                )
            stack.extend(node.named_children)

    def definition_sites(self, file, line, column):
        text = self.content.decode().splitlines()[line - 1]
        site = self.defined.get(text[column:].split("(")[0])
        return (site,) if site else ()


@unittest.skipUnless(
    READY and importlib.util.find_spec("tree_sitter_go"),
    "tree-sitter grammars are not installed",
)
class GoCallArgumentTests(unittest.TestCase):
    def test_calls_give_the_url(self):
        content = GO_CLIENT.encode()
        tree = make_parser("go", ".go").parse(content)
        calls = IndexedCalls(
            _GoIndex(tree, content), {"client.go": (tree, content)}, language="go"
        )
        _, found, _ = extract_web(
            tree,
            content,
            "r",
            "client.go",
            [],
            "go",
            calls_of=functools.partial(calls.calls, "client.go"),
        )
        self.assertEqual(
            sorted((r.line, r.method, r.url, r.argument_from) for r in found),
            [
                (11, "GET", "http://orders:8000/orders/" + U, ("client.go:26",)),
                (15, "POST", "http://orders:8000/orders", ("client.go:27",)),
                # A method: its receiver is not a parameter; a variadic
                # parameter after the others does not shift them.
                (
                    22,
                    "DELETE",
                    "http://orders:8000/api/orders/" + U,
                    ("client.go:28",),
                ),
                (22, "GET", "http://orders:8000/api/x", ("client.go:29",)),
            ],
        )


TS_SOURCE = """export class Sockets {
  send(event: string, room: string, ...data: unknown[]) {
    this.server.to(room).emit(event, ...data);
  }
}
export class Assets {
  constructor(private sockets: Sockets) {}
  update(id: string) {
    this.sockets.send('on_asset_update', id);
    this.sockets?.send(`on_${id}`, id);
    other.send('not.this', id);
  }
}
"""


class _ScriptIndex:
    """A written callee resolves to the method of that name, except through
    ``other``."""

    def __init__(self, tree, content):
        self.content = content
        self.defined = {}
        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            if node.type == "method_definition":
                name = node.child_by_field_name("name")
                self.defined[content[name.start_byte : name.end_byte].decode()] = (
                    "s.ts",
                    name.start_point.row + 1,
                    name.start_point.column,
                )
            stack.extend(node.named_children)

    def definition_sites(self, file, line, column):
        text = self.content.decode().splitlines()[line - 1]
        if text[:column].endswith("other."):
            return ()
        site = self.defined.get(text[column:].split("(")[0])
        return (site,) if site else ()


@unittest.skipUnless(
    READY and importlib.util.find_spec("tree_sitter_typescript"),
    "tree-sitter grammars are not installed",
)
class ScriptCallArgumentTests(unittest.TestCase):
    def test_calls_of_a_method_from_another_class(self):
        content = TS_SOURCE.encode()
        tree = make_parser("typescript", ".ts").parse(content)
        calls = IndexedCalls(
            _ScriptIndex(tree, content),
            {"s.ts": (tree, content)},
            language="typescript",
        )
        method = tree.root_node.named_children[0].named_children[0]
        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            if (
                node.type == "method_definition"
                and node.child_by_field_name("name").text == b"send"
            ):
                method = node
            stack.extend(node.named_children)
        found = calls.calls("s.ts", method)
        self.assertEqual(
            sorted((values[0], values[1], where) for values, where in found),
            [
                ("on_\x00", "\x00", "s.ts:10"),
                ("on_asset_update", "\x00", "s.ts:9"),
            ],
        )


ANONYMOUS = """import { Base } from './base';
export default class extends Base { url = '/x'; }
export const Other = class extends Base { url = '/y'; };
"""


class _NoSites:
    def definition_sites(self, file, line, column):
        return ()


@unittest.skipUnless(
    importlib.util.find_spec("tree_sitter_typescript"),
    "tree-sitter grammars are not installed",
)
class AnonymousClassTests(unittest.TestCase):
    def test_a_class_without_a_name_has_no_subclasses(self):
        # A class expression is extended by no class by name; reading its
        # subclasses must not stop the analysis.
        content = ANONYMOUS.encode()
        tree = make_parser("typescript", ".ts").parse(content)
        sources = {"app/routes.ts": (tree, content)}
        calls = IndexedCalls(_NoSites(), sources)
        classes = []
        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            if node.type in ("class", "class_declaration"):
                classes.append(node)
            stack.extend(node.named_children)
        self.assertEqual(len(classes), 2)
        for cls in classes:
            self.assertEqual(calls._subclasses("app/routes.ts", cls), [])
            self.assertEqual(calls._subclass_values("app/routes.ts", cls), [])
