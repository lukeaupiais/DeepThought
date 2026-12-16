"""Socket.IO events of Python servers and clients: python-socketio and
Flask-SocketIO.

A Socket.IO event is a message named by a string, emitted on one side of a
connection and handled on the other, often by a browser written in another
language. The event name is the destination, of the same broker
(``socket.io``) as the JavaScript reader's (``script_queues``), so a
Python server's handler links to a browser's ``emit`` and the other way
round. scip-python resolves each site:

- a publish is a call resolved to ``emit`` or ``call`` (the event of the
  first argument) or ``send`` (the ``message`` event) of python-socketio's
  servers, clients, namespaces and client managers (a worker emits through
  a ``RedisManager`` too) or of Flask-SocketIO's ``SocketIO`` and
  ``Namespace``, or to Flask-SocketIO's module functions ``emit`` and
  ``send``;
- a consume is a function decorated with ``on(event)`` or ``event`` (the
  function's name is the event) of those servers and clients, a handler
  given to ``on(event, handler)``, or an ``on_<event>`` method of a class
  deriving from one of their ``Namespace`` classes.

Socket.IO's own events (``connect``, ``disconnect``, ``connect_error``) are
the library's and are not read. An event name not fixed in the code is
unread.
"""

import re

from ..values.folding import PLACEHOLDER, Folder
from ..values.script_constants import fold_through_calls
from ..jobs.python_jobs import _arguments, _at, _named, _text, _walk
from ..jobs.script_queues import _SOCKET_IO_RESERVED

# A python-socketio or Flask-SocketIO declaration as scip-python names it:
# group 1 the class (None for a module function), group 2 the member.
_SYMBOL = re.compile(
    r"^scip-python python \S+ \S+ `?(?:socketio|flask_socketio)(?:\.\w+)*`?/"
    r"(?:(\w+)#)?(\w+)(?:\(\))?\.$"
)
# A Namespace class a handler class derives from.
_NAMESPACE = re.compile(
    r"^scip-python python \S+ \S+ `?(?:socketio|flask_socketio)(?:\.\w+)*`?/"
    r"\w*Namespace#$"
)


# The classes of python-socketio and Flask-SocketIO that send or receive
# events, as the libraries document them: servers, clients, namespaces and
# the client managers that emit from outside a server (external
# processes). The admin instrumentation's subclasses are left out.
_CARRIERS = frozenset(
    {
        "SocketIO",
        "Server",
        "AsyncServer",
        "Client",
        "AsyncClient",
        "SimpleClient",
        "AsyncSimpleClient",
        "Namespace",
        "AsyncNamespace",
        "ClientNamespace",
        "AsyncClientNamespace",
        "Manager",
        "AsyncManager",
        "PubSubManager",
        "AsyncPubSubManager",
        "RedisManager",
        "AsyncRedisManager",
        "KombuManager",
        "KafkaManager",
        "ZmqManager",
        "AsyncAioPikaManager",
    }
)
# Their bases, which declare the on/event/emit members the classes inherit.
_BASES = frozenset(
    {
        "BaseServer",
        "BaseClient",
        "BaseNamespace",
        "BaseServerNamespace",
        "BaseClientNamespace",
        "BaseManager",
    }
)


def _owner(name):
    """Whether a class of the libraries carries Socket.IO events."""
    return name in _CARRIERS


def _member(file, node, indexed):
    """(class or None, member) of the library declaration ``node`` resolves
    to, else None."""
    named = _named(node) if node is not None else None
    if named is None:
        return None
    for symbol in _at(indexed.symbols, file, named):
        match = _SYMBOL.match(symbol)
        if match is not None:
            owner = match.group(1)
            if owner is None or _owner(owner) or owner in _BASES:
                return owner, match.group(2)
    return None


def endpoints(file, tree, content, indexed, repository_id, definitions, calls_of=None):
    """(MessageEndpoints, MessageUnreads) of one Python file's Socket.IO
    emits and handlers. An event name a parameter of the function around the
    site gives (a helper wrapping ``emit``) takes each value the function's
    callers pass (``calls_of``, ``indexed_calls.IndexedCalls.calls``)."""
    from .messaging import MessageUnread, _Sites

    sites = _Sites(tree, content, repository_id, file, definitions)
    folder = Folder("python", tree.root_node, content)

    def add(node, role, value, declaration=None, name=None):
        if name is not None or value is None:
            found = [(name, ())]
        else:
            found = fold_through_calls(
                folder,
                lambda f: f.evaluate(value),
                calls_of,
                lambda v: not isinstance(v, str) or PLACEHOLDER in v,
            )
        for name, calls in found:
            add_one(node, role, name, declaration, calls)

    def add_one(node, role, name, declaration, calls):
        if not isinstance(name, str) or not name or PLACEHOLDER in name:
            sites.unread.append(
                MessageUnread(
                    file, node.start_point[0] + 1, role, "destination_not_literal"
                )
            )
            return
        if name in _SOCKET_IO_RESERVED:
            return
        sites.add(
            node,
            role,
            "socket.io",
            name,
            "socket.io",
            declaration_id=declaration,
            argument_from=calls,
        )

    for node in _walk(tree.root_node):
        if node.type == "class_definition":
            bases = node.child_by_field_name("superclasses")
            if bases is None or not any(
                _NAMESPACE.match(s)
                for base in bases.named_children
                if (named := _named(base)) is not None
                for s in _at(indexed.symbols, file, named)
            ):
                continue
            body = node.child_by_field_name("body")
            for item in () if body is None else body.named_children:
                if item.type == "decorated_definition":
                    item = item.child_by_field_name("definition")
                if item is None or item.type != "function_definition":
                    continue
                method = _text(item.child_by_field_name("name"), content)
                if method.startswith("on_") and len(method) > 3:
                    add(
                        item,
                        "consume",
                        None,
                        sites.declaration(item),
                        name=method[3:],
                    )
            continue
        if node.type not in ("call", "decorator"):
            continue
        if node.type == "decorator":
            # @sio.event: the decorated function's name is the event.
            expression = next(iter(node.named_children), None)
            if expression is None or expression.type == "call":
                continue
            found = _member(file, expression, indexed)
            if found is None or found[1] != "event":
                continue
            definition = node.parent.child_by_field_name("definition")
            if definition is None or definition.type != "function_definition":
                continue
            name = _text(definition.child_by_field_name("name"), content)
            add(node, "consume", None, sites.declaration(definition), name=name)
            continue
        function = node.child_by_field_name("function")
        found = _member(file, function, indexed)
        if found is None:
            continue
        owner, member = found
        positional, keywords = _arguments(node)
        decorated = (
            node.parent.parent
            if node.parent is not None and node.parent.type == "decorator"
            else None
        )
        if member in ("emit", "call"):
            given = keywords.get("event") or (positional[0] if positional else None)
            add(node, "publish", given)
        elif member == "send" and (owner is None or _owner(owner)):
            add(node, "publish", None, name="message")
        elif member == "on":
            given = keywords.get("event") or keywords.get("message")
            given = given or (positional[0] if positional else None)
            declaration = None
            if decorated is not None:
                target = decorated.child_by_field_name("definition")
                declaration = sites.declaration(target) if target is not None else None
            add(node, "consume", given, declaration)
        elif member == "event" and decorated is not None:
            # @sio.event(namespace=...): the function's name is the event.
            target = decorated.child_by_field_name("definition")
            if target is not None and target.type == "function_definition":
                name = _text(target.child_by_field_name("name"), content)
                add(node, "consume", None, sites.declaration(target), name=name)
    return sites.endpoints, sites.unread
