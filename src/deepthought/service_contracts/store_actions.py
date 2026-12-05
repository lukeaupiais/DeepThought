"""Redux actions as in-app messages.

An action is an object with a ``type`` property (the Flux standard action
Redux takes): an object literal ``{type: K, ...}`` in a file of a package
that depends on Redux (``redux``, ``@reduxjs/toolkit``) publishes ``K``, and
a reducer's ``case K:`` under ``switch (<x>.type)``, or an
``if (<x>.type === K)``, consumes it. A reducer is a function the store is
built from: scip-typescript resolves a call to Redux's ``combineReducers``,
``createStore`` or ``legacy_createStore``, or Redux Toolkit's
``configureStore`` (its ``reducer`` option), and the function is a value
given to it (``reducers``); a ``.type`` test anywhere else (a form field's
type, a message from a worker) is not read. The destination is ``K``'s text when
the compiler folds it to a string (``"ADD_TODO"``, a string enum member, a
``const``), else the declaration scip-typescript resolves ``K`` to
(``keyMirror({RECEIVED_CHANNEL: null})`` gives a property with no string
value): the same declaration links a dispatch to the reducers handling it
whichever module each imports it through. A name SCIP gives only a local
symbol is not read.

Broker ``redux``; the tool keeps only destinations that both a publisher
and a consumer name (``matched``), so an object that is no action (``{type:
"button"}``) adds nothing.
"""

import json
from pathlib import Path, PurePosixPath
import re

from .folding import PLACEHOLDER, Folder
from .python_jobs import _at, _walk

BROKER = "redux"
CLIENT = "redux"
_PACKAGES = frozenset({"redux", "@reduxjs/toolkit"})
_STORE_CALLS = frozenset(
    {"combineReducers", "createStore", "legacy_createStore", "configureStore"}
)
_FUNCTIONS = frozenset(
    {
        "function_declaration",
        "generator_function_declaration",
        "function_expression",
        "function",
        "arrow_function",
        "method_definition",
    }
)
_SYMBOL = re.compile(r"^scip-typescript npm (\S+) \S+ (.+)$")


def uses_redux(root, file, cache):
    """Whether the package.json nearest above ``file`` depends on Redux."""
    for directory in PurePosixPath(file).parents:
        key = directory.as_posix()
        if key in cache:
            return cache[key]
        manifest = Path(root) / key / "package.json"
        if manifest.is_file():
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            listed = set()
            for field in ("dependencies", "devDependencies", "peerDependencies"):
                if isinstance(data, dict) and isinstance(data.get(field), dict):
                    listed.update(data[field])
            cache[key] = bool(listed & _PACKAGES)
            return cache[key]
    return False


def _named(node):
    """The identifier a reference ends with: itself, or a member access's
    property."""
    if node.type == "member_expression":
        return node.child_by_field_name("property")
    if node.type in ("identifier", "property_identifier"):
        return node
    return None


def _symbol_name(symbol):
    """A readable, unique name for a non-local scip-typescript symbol:
    package and descriptor path, backticks dropped."""
    match = _SYMBOL.match(symbol)
    if match is None:
        return None
    package, descriptor = match.groups()
    return f"{package}:{descriptor.replace('`', '').rstrip('.')}"


def _is_type_access(node, content):
    """``<x>.type`` (a member access of the property ``type``)."""
    while node is not None and node.type == "parenthesized_expression":
        node = next(iter(node.named_children), None)
    if node is None or node.type != "member_expression":
        return False
    name = node.child_by_field_name("property")
    return name is not None and content[name.start_byte : name.end_byte] == b"type"


def _library_call(symbols):
    """(package, function) of the library function a callee resolves to."""
    for symbol in symbols:
        match = _SYMBOL.match(symbol)
        if match is None:
            continue
        name = match.group(2).rstrip(".").rsplit("/", 1)[-1].removesuffix("()")
        package = match.group(1)
        if package.startswith("@types/"):
            # DefinitelyTyped declarations of a package: @types/a__b is @a/b.
            package = package.removeprefix("@types/")
            if "__" in package:
                package = "@" + package.replace("__", "/", 1)
        return package, name
    return None


def _store_call(symbols):
    """The Redux store function a call's callee resolves to, or None."""
    call = _library_call(symbols)
    if call is None or call[0] not in _PACKAGES or call[1] not in _STORE_CALLS:
        return None
    return call[1]


def _key(pair, content):
    key = pair.child_by_field_name("key")
    if key is None or key.type not in ("property_identifier", "string"):
        return None
    return content[key.start_byte : key.end_byte].strip(b"'\"")


def _values(node, content):
    """The reducers an object of reducers (``{a, b: f}``) gives, or the
    node itself."""
    if node is None:
        return []
    if node.type != "object":
        return [node]
    found = []
    for child in node.named_children:
        if child.type == "shorthand_property_identifier":
            found.append(child)
        elif child.type == "pair":
            found.append(child.child_by_field_name("value"))
    return [n for n in found if n is not None]


def _default_imports(root, content):
    """{local name: module specifier} of a file's default imports."""
    found = {}
    for node in root.named_children:
        if node.type != "import_statement":
            continue
        source = node.child_by_field_name("source")
        clause = next(
            (c for c in node.named_children if c.type == "import_clause"), None
        )
        if source is None or clause is None:
            continue
        for child in clause.named_children:
            if child.type == "identifier":
                text = content[child.start_byte : child.end_byte].decode()
                found[text] = content[source.start_byte : source.end_byte].decode()[
                    1:-1
                ]
    return found


def reducers(file, tree, content, indexed, resolve):
    """The symbols, inline function positions ``(file, byte)`` and default
    exports ``(file, "default")`` of the functions one file builds a Redux
    store from; ``resolve(file, specifier)`` is the repository file a module
    specifier names. SCIP gives an anonymous default export no symbol, so
    one imported by default is found through its module."""
    found = set()
    imports = None
    for node in _walk(tree.root_node):
        if node.type != "call_expression":
            continue
        callee = _named(node.child_by_field_name("function") or node)
        if callee is None:
            continue
        call = _store_call(_at(indexed.symbols, file, callee))
        arguments = node.child_by_field_name("arguments")
        first = next(iter(arguments.named_children), None) if arguments else None
        if call is None or first is None:
            continue
        if call == "configureStore":
            # configureStore({reducer: rootReducer | {a, b: f}})
            values = [
                v
                for c in (first.named_children if first.type == "object" else ())
                if c.type == "pair" and _key(c, content) == b"reducer"
                for v in _values(c.child_by_field_name("value"), content)
            ]
        else:
            values = _values(first, content)
        for value in values:
            if value.type in _FUNCTIONS:
                found.add((file, value.start_byte))
                continue
            named = _named(value) or (
                value if value.type == "shorthand_property_identifier" else None
            )
            if named is None:
                continue
            symbols = [
                s
                for s in _at(indexed.symbols, file, named)
                if not s.startswith("local ")
            ]
            found.update(symbols)
            if not symbols:
                if imports is None:
                    imports = _default_imports(tree.root_node, content)
                specifier = imports.get(
                    content[named.start_byte : named.end_byte].decode()
                )
                target = resolve(file, specifier) if specifier else None
                if target is not None:
                    found.add((target, "default"))
    return found


def _reducer(node, file, indexed, known):
    """Whether the function ``node`` is in is one of the store's reducers."""
    while node is not None and node.type not in _FUNCTIONS:
        node = node.parent
    if node is None:
        return False
    if (file, node.start_byte) in known:
        return True
    if (
        node.parent is not None
        and node.parent.type == "export_statement"
        and (file, "default") in known
        and any(c.type == "default" for c in node.parent.children)
    ):
        return True
    name = node.child_by_field_name("name")
    if name is None and node.parent is not None:
        if node.parent.type == "variable_declarator":
            name = node.parent.child_by_field_name("name")
        elif node.parent.type == "pair":
            name = node.parent.child_by_field_name("key")
    if name is None:
        return False
    return bool(known.intersection(_at(indexed.defined, file, name)))


def endpoints(
    file, tree, content, indexed, repository_id, definitions, language, known
):
    """(MessageEndpoints, MessageUnreads) of one JavaScript or TypeScript
    file's Redux action sites; ``known`` is what ``reducers`` found across
    the repository."""
    from .messaging import MessageUnread, _Sites

    sites = _Sites(tree, content, repository_id, file, definitions)
    folder = Folder(language, tree.root_node, content)

    def destination(value):
        if value is None:
            return None
        text = folder.evaluate(value)
        if isinstance(text, str) and text and PLACEHOLDER not in text:
            return text
        named = _named(value)
        if named is None:
            return None
        for symbol in _at(indexed.symbols, file, named):
            name = _symbol_name(symbol)
            if name is not None:
                return name
        # A property no declaration names (an object built at run time,
        # APP.INIT of createTypes('APP', ['INIT'])): the same property of
        # the same declared object holds the same value.
        target = (
            value.child_by_field_name("object")
            if value.type == "member_expression"
            else None
        )
        if target is not None and target.type == "identifier":
            for symbol in _at(indexed.symbols, file, target):
                name = _symbol_name(symbol)
                if name is not None:
                    return (
                        f"{name}.{content[named.start_byte : named.end_byte].decode()}"
                    )
        return None

    def add(node, role, value):
        name = destination(value)
        if name is None and role == "publish":
            # Most objects with a type property are no actions.
            return
        if name is None:
            sites.unread.append(
                MessageUnread(
                    file, node.start_point[0] + 1, role, "destination_not_literal"
                )
            )
            return
        sites.add(node, role, BROKER, name, CLIENT)

    for node in _walk(tree.root_node):
        if node.type == "pair":
            if (
                _key(node, content) == b"type"
                and node.parent is not None
                and node.parent.type == "object"
            ):
                add(node, "publish", node.child_by_field_name("value"))
        elif node.type == "switch_statement":
            if not _reducer(node, file, indexed, known):
                continue
            if not _is_type_access(node.child_by_field_name("value"), content):
                continue
            body = node.child_by_field_name("body")
            for case in body.named_children if body is not None else ():
                if case.type == "switch_case":
                    add(case, "consume", case.child_by_field_name("value"))
        elif node.type == "binary_expression":
            operator = node.child_by_field_name("operator")
            if operator is None or operator.type not in ("===", "=="):
                continue
            if not _reducer(node, file, indexed, known):
                continue
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            if _is_type_access(left, content):
                add(node, "consume", right)
            elif _is_type_access(right, content):
                add(node, "consume", left)
    return sites.endpoints, sites.unread


def matched(endpoints):
    """The Redux endpoints whose destination both a publisher and a consumer
    name; every other endpoint as it is."""
    brokers = (BROKER, "redux-state")
    roles = {}
    for e in endpoints:
        if e.broker in brokers:
            roles.setdefault((e.broker, e.destination), set()).add(e.role)
    return [
        e
        for e in endpoints
        if e.broker not in brokers
        or roles[(e.broker, e.destination)] >= {"publish", "consume"}
    ]
