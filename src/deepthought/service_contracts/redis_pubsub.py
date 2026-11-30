"""Redis pub/sub channels that JavaScript and TypeScript code publishes to and
subscribes to.

A call ``x.publish(channel, message)`` or ``x.subscribe(channel)`` is a
Redis site when the SCIP index (scip-typescript, run with the project's
dependencies installed) names the method it calls as one of a Redis client
package's (ioredis, node-redis), whatever ``x`` is called and however the
client reached it (an injected constructor parameter, a factory's result).

The channel is the string the first argument holds, followed through the
index: a string literal; a name the index defines as a ``const`` holding
one (in this file or another package of the workspace); an array of them;
or the variable of a ``for (const c of ...)`` over such an array. A
pattern subscription (``psubscribe``) and a channel not fixed this way are
unread. The destination is the channel; the broker is ``redis``. Go's
go-redis is read from the Go type checker's facts (``messaging.extract_go``).
"""

from pathlib import Path
import re

from ..syntax import make_parser
from .messaging import MessageUnread, _Sites, _walk

# scip-typescript's symbol of a Redis client package's method:
# "scip-typescript npm ioredis 5.3.2 `built/Redis.d.ts`/Redis#publish()."
_REDIS_METHOD = re.compile(
    r"scip-typescript npm (ioredis|redis|@redis/\S+) \S+ .*#(\w+)\(\)\.$"
)
# The packages whose clients carry Redis pub/sub, as package.json names them.
REDIS_PACKAGES = frozenset({"ioredis", "redis", "@redis/client"})
# Method -> role. spublish/ssubscribe are the sharded forms.
_METHODS = {
    "publish": "publish",
    "spublish": "publish",
    "subscribe": "consume",
    "ssubscribe": "consume",
    "psubscribe": "consume",
}
_MAX_DEPTH = 6


def candidates(tree, content, repository_id, file, definitions):
    """(call node, method, _Sites) of the ``publish``/``subscribe`` method
    calls of one JavaScript or TypeScript file."""
    sites = _Sites(tree, content, repository_id, file, definitions)
    found = []
    for node in _walk(sites.root):
        if node.type != "call_expression":
            continue
        callee = node.child_by_field_name("function")
        if callee is None or callee.type != "member_expression":
            continue
        name = callee.child_by_field_name("property")
        if name is None:
            continue
        method = content[name.start_byte : name.end_byte].decode("utf-8", "replace")
        if method in _METHODS:
            found.append((node, name, method, sites))
    return found


class _Files:
    """Parsed scripts by repository path: the analyzed ones, and others
    read when a definition is in them."""

    def __init__(self, root, parsed):
        self.root = root
        self.parsed = dict(parsed)  # file -> (tree, content)

    def get(self, file):
        if file not in self.parsed:
            language = (
                "typescript"
                if file.endswith((".ts", ".tsx", ".mts", ".cts"))
                else "javascript"
            )
            try:
                content = (self.root / file).read_bytes()
                tree = make_parser(language, Path(file).suffix).parse(content)
            except (OSError, ValueError, LookupError):
                self.parsed[file] = None
                return None
            self.parsed[file] = (tree, content)
        return self.parsed[file]


def _at(tree, line, column):
    """The named node starting at 1-based ``line`` and byte ``column``."""
    node = tree.root_node.descendant_for_point_range(
        (line - 1, column), (line - 1, column)
    )
    return node


def _string(node, content):
    if node.type == "string":
        return content[node.start_byte + 1 : node.end_byte - 1].decode(
            "utf-8", "replace"
        )
    if node.type == "template_string" and not any(
        c.type == "template_substitution" for c in node.named_children
    ):
        return content[node.start_byte + 1 : node.end_byte - 1].decode(
            "utf-8", "replace"
        )
    return None


def _values(file, node, indexed, files, depth=0):
    """The strings ``node`` holds, or None when they are not fixed."""
    entry = files.get(file)
    if entry is None or depth > _MAX_DEPTH:
        return None
    _, content = entry
    while node.type in (
        "parenthesized_expression",
        "as_expression",
        "satisfies_expression",
    ):
        node = node.named_children[0]
    value = _string(node, content)
    if value is not None:
        return [value]
    if node.type == "array":
        found = []
        for element in node.named_children:
            values = _values(file, element, indexed, files, depth + 1)
            if values is None:
                return None
            found += values
        return found
    if node.type != "identifier":
        return None
    row, column = node.start_point
    sites = indexed.definition_sites(file, row + 1, column)
    if not sites:
        return None
    found = []
    for site_file, line, site_column in sites:
        defined = _declared(site_file, line, site_column, indexed, files, depth + 1)
        if defined is None:
            return None
        found += defined
    return found


def _declared(file, line, column, indexed, files, depth):
    """The strings a name defined at ``line``/``column`` of ``file`` holds:
    a const's initializer, or the elements a for-of iterates."""
    entry = files.get(file)
    if entry is None:
        return None
    tree, content = entry
    name = _at(tree, line, column)
    if name is None or name.type != "identifier":
        return None
    parent = name.parent
    if parent is None:
        return None
    if (
        parent.type == "variable_declarator"
        and parent.child_by_field_name("name") == name
    ):
        declaration = parent.parent
        value = parent.child_by_field_name("value")
        if (
            value is None
            or declaration is None
            or declaration.type != "lexical_declaration"
            or content[declaration.start_byte : declaration.start_byte + 5] != b"const"
        ):
            return None
        return _values(file, value, indexed, files, depth)
    if parent.type == "for_in_statement" and parent.child_by_field_name("left") == name:
        operator = parent.child_by_field_name("operator")
        kind = parent.child_by_field_name("kind")
        if (
            operator is None
            or content[operator.start_byte : operator.end_byte] != b"of"
            or kind is None
            or content[kind.start_byte : kind.end_byte] != b"const"
        ):
            return None
        right = parent.child_by_field_name("right")
        return None if right is None else _values(file, right, indexed, files, depth)
    return None


def endpoints(root, found, indexed, parsed):
    """(MessageEndpoints, MessageUnreads) of the candidates the index
    resolves to a Redis client's method. ``indexed`` is the run's
    ``ScipReferences``; ``parsed`` maps the analyzed scripts to (tree,
    content)."""
    files = _Files(root, parsed)
    touched, out, unread = {}, [], []
    for node, name, method, sites in found:
        symbols = indexed.symbols(
            sites.file, name.start_point[0] + 1, name.start_point[1]
        )
        matched = [m for m in map(_REDIS_METHOD.match, symbols or ()) if m]
        if not matched or not any(m.group(2) == method for m in matched):
            continue
        touched[id(sites)] = sites
        client = "ioredis" if matched[0].group(1) == "ioredis" else "node-redis"
        role = _METHODS[method]
        line = node.start_point[0] + 1
        if method == "psubscribe":
            sites.unread.append(
                MessageUnread(sites.file, line, role, "channel_pattern")
            )
            continue
        arguments = node.child_by_field_name("arguments")
        first = (
            arguments.named_children[0]
            if arguments and arguments.named_children
            else None
        )
        channels = None if first is None else _values(sites.file, first, indexed, files)
        if not channels:
            sites.unread.append(
                MessageUnread(sites.file, line, role, "destination_not_literal")
            )
            continue
        for channel in dict.fromkeys(channels):
            sites.add(node, role, "redis", channel, client)
    for sites in touched.values():
        out.extend(sites.endpoints)
        unread.extend(sites.unread)
    return out, unread
