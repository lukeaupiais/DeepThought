"""In-process signals of Python: Django's ``django.dispatch`` and blinker.

A signal is an object code sends and receivers connect to, often in another
module of the same process: ``order_paid.send(sender, ...)`` runs every
function connected to ``order_paid``. The signal object is the destination,
named by the dotted path of the name it is bound to (``shop.signals.
order_paid``), so a send and a receiver of one signal link however each
module imported it. Broker ``django-signal`` or ``blinker``.

scip-python resolves each site:

- a publish is a call it resolves to the library's ``Signal.send`` (Django:
  ``send``, ``send_robust``, ``asend``, ``asend_robust``; blinker: ``send``,
  ``send_async``);
- a consume is a call resolved to ``Signal.connect``, ``@signal.connect``
  on a function (blinker), or Django's ``@receiver(signal)`` (also a list
  of signals) on a function, which is then the listener.

The signal is the name the call's receiver (or ``receiver``'s argument)
resolves to. Signals the library itself defines (Django's model signals,
sent by the framework rather than by the code) and receivers that are not a
bound name (``signal("x").send()``) are not read.
"""

import re

from ..jobs.python_jobs import _at, _named, _walk

# The library's Signal method a call resolves to: group 1 the package (as
# scip-python names it), group 2 the method.
_METHOD = re.compile(
    r"^scip-python python (Django|django|blinker) \S+ "
    r"`(?:django\.dispatch\.dispatcher|blinker\.base)`/Signal#(\w+)\(\)\.$"
)
_RECEIVER = re.compile(
    r"^scip-python python (?:Django|django) \S+ "
    r"`django\.dispatch\.dispatcher`/receiver\(\)\.$"
)
_SEND = {
    "django-signal": frozenset({"send", "send_robust", "asend", "asend_robust"}),
    "blinker": frozenset({"send", "send_async"}),
}
# A name a signal is bound to: group 1 the package, 2 the module (with or
# without backticks), 3 the descriptors after it.
_NAME = re.compile(r"^scip-python python (\S+) \S+ `?([\w.]+)`?/((?:\w+#)*\w+)\.$")


def _broker(package):
    return "blinker" if package == "blinker" else "django-signal"


_PACKAGE = re.compile(r"^scip-python python (\S+) ")
# The packages of the signal libraries (their own signals are skipped).
_LIBRARIES = frozenset({"django", "blinker"})


def _signal(file, node, indexed):
    """The dotted path of the signal ``node`` names, None when it names
    none, or False when the signal library itself defines it."""
    named = _named(node) if node is not None else None
    if named is None:
        return None
    symbols = _at(indexed.symbols, file, named)
    if any(
        (m := _PACKAGE.match(s)) and m.group(1).lower() in _LIBRARIES for s in symbols
    ):
        return False
    for symbol in symbols:
        match = _NAME.match(symbol)
        if match is not None:
            return match.group(2) + "." + match.group(3).replace("#", ".")
    return None


def endpoints(file, tree, content, indexed, repository_id, definitions):
    """(MessageEndpoints, MessageUnreads) of one Python file's signal sends
    and receivers."""
    from .messaging import MessageUnread, _Sites

    sites = _Sites(tree, content, repository_id, file, definitions)

    def listener(decorated):
        target = decorated.child_by_field_name("definition")
        return sites.declaration(target) if target is not None else None

    for node in _walk(tree.root_node):
        if node.type != "call":
            continue
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        if function is None:
            continue
        decorator = node.parent if node.parent.type == "decorator" else None
        if function.type == "attribute":
            method = function.child_by_field_name("attribute")
            resolved = [
                m for s in _at(indexed.symbols, file, method) if (m := _METHOD.match(s))
            ]
            if not resolved:
                continue
            library, name = resolved[0].group(1), resolved[0].group(2)
            broker = _broker(library)
            if name in _SEND[broker]:
                role = "publish"
            elif name == "connect":
                role = "consume"
            else:
                continue
            signal = _signal(file, function.child_by_field_name("object"), indexed)
            if signal is False:
                continue
            if signal is None:
                sites.unread.append(
                    MessageUnread(
                        file, node.start_point[0] + 1, role, "destination_not_literal"
                    )
                )
                continue
            sites.add(node, role, broker, signal, broker)
        elif function.type == "identifier" and decorator is not None:
            if not any(
                _RECEIVER.match(s) for s in _at(indexed.symbols, file, function)
            ):
                continue
            given = [
                c
                for c in (arguments.named_children if arguments is not None else ())
                if c.type not in ("keyword_argument", "comment")
            ]
            signals = (
                [c for c in given[0].named_children if c.type != "comment"]
                if given and given[0].type in ("list", "tuple")
                else given[:1]
            )
            declaration = listener(decorator.parent)
            for item in signals or [None]:
                signal = _signal(file, item, indexed)
                if signal is False:
                    continue
                if signal is None:
                    sites.unread.append(
                        MessageUnread(
                            file,
                            node.start_point[0] + 1,
                            "consume",
                            "destination_not_literal",
                        )
                    )
                    continue
                sites.add(
                    node,
                    "consume",
                    "django-signal",
                    signal,
                    "django-signal",
                    declaration_id=declaration,
                )
    # @signal.connect on a function (blinker's decorator form).
    for node in _walk(tree.root_node):
        if node.type != "decorator":
            continue
        expression = next(iter(node.named_children), None)
        if expression is None or expression.type != "attribute":
            continue
        method = expression.child_by_field_name("attribute")
        resolved = [
            m for s in _at(indexed.symbols, file, method) if (m := _METHOD.match(s))
        ]
        if not resolved or resolved[0].group(2) != "connect":
            continue
        library = resolved[0].group(1)
        broker = _broker(library)
        signal = _signal(file, expression.child_by_field_name("object"), indexed)
        if signal is False:
            continue
        if signal is None:
            sites.unread.append(
                MessageUnread(
                    file, node.start_point[0] + 1, "consume", "destination_not_literal"
                )
            )
            continue
        sites.add(
            node,
            "consume",
            broker,
            signal,
            broker,
            declaration_id=listener(node.parent),
        )
    return sites.endpoints, sites.unread
