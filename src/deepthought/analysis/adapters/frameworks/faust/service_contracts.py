"""Kafka topics of Faust stream processors: the agents that consume a topic,
and the code that sends to one.

Faust (``faust`` and its maintained fork ``faust-streaming``, both the
``faust`` package) runs stream processors over Kafka. Its documented API
says where a topic is named:

- ``app.topic(*names)`` describes the Kafka topics ``names``.
- ``@app.agent(channel)`` makes the function an agent that consumes the
  channel: a topic as above, a topic name, or, given none, the topic
  ``<app id>-<agent name>``; the agent's name is its ``name`` keyword, else
  ``<module>.<function>``. ``sink=[...]`` lists topics (or agents) the agent
  sends what it yields to.
- ``app.Table(name)`` (and ``GlobalTable``, ``SetTable``,
  ``SetGlobalTable``) keeps a table whose writes (``table[key] = value``)
  publish to its changelog topic: ``changelog_topic=``, else
  ``<app id>-<name>-changelog``.
- ``app.channel()`` is an in-memory channel, not a Kafka topic: an agent
  on one has no destination.
- ``topic.send(...)``/``send_soon``, ``app.send(channel, ...)`` and an
  agent's ``send``/``cast``/``ask``/``ask_nowait``/``send_soon``/``map``/
  ``kvmap``/``join``/``kvjoin`` send to the topic.

Which call is Faust's ``topic``, ``agent`` or ``send``, and which topic or
agent a name refers to (across modules), is the scip-python index's
answer (the symbol at the method or the name), never the text. The
broker is ``kafka``, so a Faust agent meets every other Kafka client that
names the same topic.
"""

import re
from pathlib import Path

from deepthought.analysis.tools.service_contracts.values.folding import (
    PLACEHOLDER,
    Folder,
)
from deepthought.analysis.tools.service_contracts.jobs.python_jobs import (
    _arguments,
    _at,
    _named,
    _text,
    _walk,
    file_module,
)
from deepthought.analysis.tools.service_contracts.jobs.python_jobs import function_name

# Faust's App methods (the class or its abstract type) by name.
_APP_METHOD = re.compile(r"`faust(?:\.[\w.]+)?`/(?:App|AppT)#(\w+)\(\)\.$")
_APP_CLASS = re.compile(r"`faust(?:\.[\w.]+)?`/App#$")
# Methods of an agent that send to its channel.
AGENT_SENDS = frozenset(
    {"send", "cast", "ask", "ask_nowait", "send_soon", "map", "kvmap", "join", "kvjoin"}
)
TOPIC_SENDS = frozenset({"send", "send_soon"})
# App methods declaring a table, whose writes go to its changelog topic.
TABLES = frozenset({"Table", "GlobalTable", "SetTable", "SetGlobalTable"})


def _method(symbols, file, node):
    """The Faust App method name the attribute ``node`` resolves to."""
    for symbol in _at(symbols, file, node):
        found = _APP_METHOD.search(symbol)
        if found:
            return found.group(1)
    return None


def _key(file, symbol):
    """Local symbols are only unique within their file."""
    return (file, symbol) if symbol.startswith("local") else symbol


class Declarations:
    """Every analyzed file's Faust apps, topics and agents, keyed by the
    symbol that names them, so a reference in any module resolves."""

    def __init__(self):
        self.apps = {}  # app symbol -> id text or None
        self.topics = {}  # topic symbol -> [names] or None
        # agent symbol -> (file, decorator call, app symbol, default name)
        self.agents = {}
        self.channels = {}  # agent symbol -> [names] or None, once resolved
        # Symbols of app.channel(): in-memory channels, no broker topic.
        self.local = set()
        # table symbol -> (file, app.Table call, folder, app symbol)
        self.tables = {}

    def read(self, file, tree, content, indexed, roots=(".",)):
        folder = Folder("python", tree.root_node, content)
        for node in _walk(tree.root_node):
            if node.type == "assignment":
                left = node.child_by_field_name("left")
                right = node.child_by_field_name("right")
                if left is None or right is None or left.type != "identifier":
                    continue
                right = _unawaited(right)
                if right is None or right.type != "call":
                    continue
                defined = _at(indexed.defined, file, left) or _at(
                    indexed.symbols, file, left
                )
                if not defined:
                    continue
                symbol = _key(file, defined[0])
                callee = right.child_by_field_name("function")
                named = _named(callee)
                if named is None:
                    continue
                if any(_APP_CLASS.search(s) for s in _at(indexed.symbols, file, named)):
                    positional, keywords = _arguments(right)
                    given = keywords.get("id", positional[0] if positional else None)
                    self.apps[symbol] = _literal(folder, given)
                elif callee.type == "attribute":
                    method = _method(indexed.symbols, file, named)
                    if method == "topic":
                        self.topics[symbol] = self._topic_names(folder, right)
                    elif method == "channel":
                        self.local.add(symbol)
                    elif method in TABLES:
                        owner = _named(callee.child_by_field_name("object"))
                        app = next(
                            (
                                _key(file, s)
                                for s in (
                                    ()
                                    if owner is None
                                    else _at(indexed.symbols, file, owner)
                                )
                            ),
                            None,
                        )
                        self.tables[symbol] = (file, right, folder, app)
            elif node.type == "decorated_definition":
                definition = node.child_by_field_name("definition")
                if definition is None or definition.type != "function_definition":
                    continue
                name = definition.child_by_field_name("name")
                defined = _at(indexed.defined, file, name)
                if not defined:
                    continue
                for decorator in node.children:
                    if decorator.type != "decorator" or not decorator.named_children:
                        continue
                    call = decorator.named_children[0]
                    if call.type != "call":
                        continue
                    callee = call.child_by_field_name("function")
                    if callee.type != "attribute":
                        continue
                    if (
                        _method(
                            indexed.symbols,
                            file,
                            callee.child_by_field_name("attribute"),
                        )
                        != "agent"
                    ):
                        continue
                    owner = _named(callee.child_by_field_name("object"))
                    app = None
                    for symbol in (
                        () if owner is None else _at(indexed.symbols, file, owner)
                    ):
                        app = _key(file, symbol)
                        break
                    module, function = function_name(defined[0]) or (
                        file_module(file, roots),
                        _text(name, content),
                    )
                    default = f"{module}.{function}" if module else None
                    self.agents[defined[0]] = (file, call, folder, app, default)
                    break

    @staticmethod
    def _topic_names(folder, call):
        """The names an ``app.topic(...)`` call describes; None for a
        pattern (``pattern=``) or no name."""
        positional, keywords = _arguments(call)
        if "pattern" in keywords or not positional:
            return None
        return [_literal(folder, n) for n in positional]

    def channel(self, file, node, folder, indexed):
        """The topic names a channel expression is, or None when not read."""
        node = _unawaited(node)
        if node is None:
            return None
        if node.type == "string":
            return [_literal(folder, node)]
        if node.type == "call":
            callee = node.child_by_field_name("function")
            if callee.type == "attribute":
                method = _method(
                    indexed.symbols, file, callee.child_by_field_name("attribute")
                )
                if method == "topic":
                    return self._topic_names(folder, node)
                if method == "channel":
                    return []
            return None
        named = _named(node)
        if named is None:
            return None
        for symbol in _at(indexed.symbols, file, named):
            key = _key(file, symbol)
            if key in self.topics:
                return self.topics[key]
            if key in self.local:
                return []
            if symbol in self.agents:
                return self.agent_topics(symbol, indexed)
        # A name bound to a string in the file.
        text = folder.evaluate(node)
        if isinstance(text, str) and text and PLACEHOLDER not in text:
            return [text]
        return None

    def agent_topics(self, symbol, indexed, seen=()):
        """The topic names the agent ``symbol`` consumes, or None."""
        if symbol in self.channels:
            return self.channels[symbol]
        if symbol in seen:
            return None
        file, call, folder, app, default = self.agents[symbol]
        positional, keywords = _arguments(call)
        given = keywords.get("channel", positional[0] if positional else None)
        if given is not None:
            names = self.channel(file, given, folder, indexed)
        else:
            # Faust names the agent's own topic "<app id>-<agent name>".
            name = keywords.get("name")
            name = default if name is None else _literal(folder, name)
            identity = self.apps.get(app, PLACEHOLDER)
            names = [f"{identity}-{name or PLACEHOLDER}"]
        self.channels[symbol] = names
        return names

    def changelog(self, key, indexed):
        """The changelog topic a table's writes publish to, as one name."""
        file, call, folder, app = self.tables[key]
        positional, keywords = _arguments(call)
        given = keywords.get("changelog_topic")
        if given is not None:
            return self.channel(file, given, folder, indexed)
        # Faust names it "<app id>-<table name>-changelog".
        name = _literal(
            folder, keywords.get("name", positional[0] if positional else None)
        )
        return [f"{self.apps.get(app, PLACEHOLDER)}-{name}-changelog"]


def _literal(folder, node):
    if node is None:
        return PLACEHOLDER
    value = folder.evaluate(node)
    return value if isinstance(value, str) else PLACEHOLDER


def _unawaited(node):
    while node is not None and node.type in ("await", "parenthesized_expression"):
        node = node.named_children[0] if node.named_children else None
    return node


def endpoints(file, tree, content, indexed, declared, repository_id, definitions):
    """(MessageEndpoints, MessageUnreads) of one Python file: a consume site
    at each agent it declares (and a publish site for each of its sinks),
    and a publish site at each send to a topic or an agent."""
    from deepthought.analysis.tools.service_contracts.brokers.messaging import (
        MessageUnread,
        _Sites,
    )

    sites = _Sites(tree, content, repository_id, file, definitions)
    folder = Folder("python", tree.root_node, content)

    def add(node, role, names, declaration_id=None):
        if names is None:
            sites.unread.append(
                MessageUnread(file, node.start_point[0] + 1, role, "channel_not_read")
            )
            return
        for name in names:
            sites.add(node, role, "kafka", name, "faust", declaration_id=declaration_id)

    for node in _walk(tree.root_node):
        if node.type == "function_definition":
            name = node.child_by_field_name("name")
            for symbol in _at(indexed.defined, file, name):
                if symbol not in declared.agents:
                    continue
                own = sites.declaration(name)
                add(node, "consume", declared.agent_topics(symbol, indexed), own)
                call = declared.agents[symbol][1]
                sink = _arguments(call)[1].get("sink")
                if sink is not None and sink.type in ("list", "tuple"):
                    for item in sink.named_children:
                        if item.type != "comment":
                            add(
                                item,
                                "publish",
                                declared.channel(file, item, folder, indexed),
                                own,
                            )
                elif sink is not None:
                    add(sink, "publish", None, own)
                break
            continue
        if node.type in ("assignment", "augmented_assignment"):
            # table[key] = value writes the table's changelog topic.
            left = node.child_by_field_name("left")
            if left is not None and left.type == "subscript":
                named = _named(left.child_by_field_name("value"))
                for symbol in (
                    () if named is None else _at(indexed.symbols, file, named)
                ):
                    key = _key(file, symbol)
                    if key in declared.tables:
                        add(node, "publish", declared.changelog(key, indexed))
                        break
            continue
        if node.type != "call":
            continue
        callee = node.child_by_field_name("function")
        if callee is None or callee.type != "attribute":
            continue
        method_node = callee.child_by_field_name("attribute")
        method = _text(method_node, content)
        owner = _unawaited(callee.child_by_field_name("object"))
        if method == "send" and _method(indexed.symbols, file, method_node) == "send":
            # app.send(channel, ...)
            positional, keywords = _arguments(node)
            given = keywords.get("channel", positional[0] if positional else None)
            add(
                node,
                "publish",
                None
                if given is None
                else declared.channel(file, given, folder, indexed),
            )
            continue
        if method not in AGENT_SENDS or owner is None:
            continue
        if owner.type == "call":
            if method in TOPIC_SENDS:
                names = declared.channel(file, owner, folder, indexed)
                if names is not None:
                    add(node, "publish", names)
            continue
        named = _named(owner)
        if named is None:
            continue
        for symbol in _at(indexed.symbols, file, named):
            key = _key(file, symbol)
            if key in declared.topics and method in TOPIC_SENDS:
                add(node, "publish", declared.topics[key])
                break
            if symbol in declared.agents:
                add(node, "publish", declared.agent_topics(symbol, indexed))
                break
    return sites.endpoints, sites.unread


def prepare(root, sources, indexed, scope):
    """The Faust endpoint reader for a project, or None when no source
    declares a Faust app, topic or agent: every file's declarations are
    read first, as the declaring file runs them, then each file's agents
    and sends."""
    from deepthought.analysis.tools.scip.indexers import python_source_roots

    declaring = [
        (coverage, content, tree)
        for coverage, content, tree in sources
        if b"faust" in content
    ]
    if not declaring:
        return None
    declared = Declarations()
    roots = python_source_roots(Path(root))
    for coverage, content, tree in declaring:
        with scope(coverage.file, coverage.language, tree, content):
            declared.read(coverage.file, tree, content, indexed, roots)
    if not (declared.apps or declared.topics or declared.agents):
        return None

    def read(file, tree, content, indexed, repository_id, definitions):
        return endpoints(
            file, tree, content, indexed, declared, repository_id, definitions
        )

    return read
