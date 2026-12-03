"""Redis pub/sub channels that JavaScript and TypeScript code publishes to and
subscribes to.

A call ``x.publish(channel, message)`` or ``x.subscribe(channel)`` is a
Redis site when the SCIP index (scip-typescript, run with the project's
dependencies installed) names the method it calls as one of a Redis client
package's (ioredis, node-redis), whatever ``x`` is called and however the
client reached it (an injected constructor parameter, a factory's result).

The channel is the string the first argument holds, followed through the
index: a string literal; a name the index defines as a ``const`` holding
one (in this file or another package of the workspace, also through a
barrel's ``export *`` or ``export { a as b } from``); an array of them;
or the variable of a ``for (const c of ...)`` over such an array. A
pattern subscription (``psubscribe``) and a channel not fixed this way are
unread. The destination is the channel; the broker is ``redis``. Go's
go-redis is read from the Go type checker's facts (``messaging.extract_go``).
"""

from pathlib import Path
import re

from ..syntax import make_parser
from . import redis_lists
from .http import PLACEHOLDER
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
        if method in _METHODS or redis_lists.script_arguments(method):
            found.append((node, name, method, sites))
    return found


class _OnDisk:
    """Repository paths, for module resolution: those that are files."""

    def __init__(self, root):
        self.root = root

    def __contains__(self, path):
        return (self.root / path).is_file()


class _Files:
    """Parsed scripts by repository path: the analyzed ones, and others
    read when a definition is in them."""

    def __init__(self, root, parsed):
        self.root = root
        self.parsed = dict(parsed)  # file -> (tree, content)
        self._resolve = None

    def resolve(self, file, module):
        """The repository script an import of ``module`` in ``file`` names
        (relative, tsconfig paths, workspace package), or None."""
        if self._resolve is None:
            from .grpc import script_resolver

            self._resolve = script_resolver(self.root, _OnDisk(self.root))
        return self._resolve(file, module)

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
    if node.type == "template_string" or (
        node.type == "binary_expression"
        and content[
            node.child_by_field_name("operator").start_byte : node.child_by_field_name(
                "operator"
            ).end_byte
        ]
        == b"+"
    ):
        # A name built from constants; from the first part that is not one
        # on, PLACEHOLDER (``chan:${id}`` is the channel family ``chan:*``).
        text = _joined(file, node, indexed, files, depth)
        return None if text is None else [text]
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
        return _syntax_values(file, node, indexed, files, depth)
    found = []
    for site_file, line, site_column in sites:
        defined = _declared(site_file, line, site_column, indexed, files, depth + 1)
        if defined is None:
            # A definition the index puts where no const is read (a
            # declaration file of a built package): the written imports.
            return _syntax_values(file, node, indexed, files, depth)
        found += defined
    return found


def _joined(file, node, indexed, files, depth):
    """The text a template string or ``+`` concatenation builds, with
    PLACEHOLDER from the first part that is not one fixed string on; None
    when it starts that way."""
    _, content = files.get(file)
    if node.type == "binary_expression":
        parts = [node.child_by_field_name("left"), node.child_by_field_name("right")]
    else:
        parts = []
        last = node.start_byte + 1
        for child in node.named_children:
            if child.type == "template_substitution":
                parts.append(content[last : child.start_byte])
                parts.append(child.named_children[0] if child.named_children else None)
                last = child.end_byte
        parts.append(content[last : node.end_byte - 1])
    text = ""
    for part in parts:
        if isinstance(part, bytes):
            text += part.decode("utf-8", "replace")
            continue
        values = (
            None if part is None else _values(file, part, indexed, files, depth + 1)
        )
        if values is None or len(values) != 1:
            text += PLACEHOLDER
            break
        text += values[0]
        if PLACEHOLDER in values[0]:
            break
    text = text.split(PLACEHOLDER)[0] + (PLACEHOLDER if PLACEHOLDER in text else "")
    return None if text.startswith(PLACEHOLDER) else text


def _syntax_values(file, node, indexed, files, depth):
    """The strings a name holds when the index does not define it: the
    ``const x of [...]`` loop or ``const`` declaration around it, a
    top-level ``const`` of the file, or one exported by the module an
    import of it names."""
    entry = files.get(file)
    if entry is None:
        return None
    tree, content = entry
    name = content[node.start_byte : node.end_byte]
    outer = node.parent
    while outer is not None:
        if outer.type == "for_in_statement":
            left = outer.child_by_field_name("left")
            if left is not None and content[left.start_byte : left.end_byte] == name:
                return _declared(
                    file,
                    left.start_point[0] + 1,
                    left.start_point[1],
                    indexed,
                    files,
                    depth + 1,
                )
        if outer.type in ("statement_block", "program", "class_body"):
            for statement in outer.named_children:
                if statement.start_byte >= node.start_byte and outer.type != "program":
                    break
                declaration = (
                    statement.child_by_field_name("declaration")
                    if statement.type == "export_statement"
                    else statement
                )
                if declaration is None or declaration.type != "lexical_declaration":
                    continue
                for item in declaration.named_children:
                    declared = item.child_by_field_name("name")
                    if (
                        item.type == "variable_declarator"
                        and declared is not None
                        and content[declared.start_byte : declared.end_byte] == name
                    ):
                        return _declared(
                            file,
                            declared.start_point[0] + 1,
                            declared.start_point[1],
                            indexed,
                            files,
                            depth + 1,
                        )
        outer = outer.parent
    from .connect_clients import imports

    found = imports(tree.root_node, content).get(name.decode("utf-8", "replace"))
    if found is None or found[1] in (None, "default"):
        return None
    target = files.resolve(file, found[0])
    return (
        None
        if target is None
        else _exported(target, found[1], indexed, files, depth + 1)
    )


def _exported(file, name, indexed, files, depth):
    """The strings the ``export const`` named ``name`` of module ``file``
    holds, following ``export { a as name } from "./m"`` and the
    ``export * from "./m"`` of a barrel index."""
    entry = files.get(file)
    if entry is None or depth > _MAX_DEPTH:
        return None
    tree, content = entry

    def text(node):
        return content[node.start_byte : node.end_byte].decode("utf-8", "replace")

    stars = []
    for statement in tree.root_node.named_children:
        if statement.type != "export_statement":
            continue
        declaration = statement.child_by_field_name("declaration")
        if declaration is not None and declaration.type == "lexical_declaration":
            for item in declaration.named_children:
                declared = item.child_by_field_name("name")
                if (
                    item.type == "variable_declarator"
                    and declared is not None
                    and text(declared) == name
                ):
                    return _declared(
                        file,
                        declared.start_point[0] + 1,
                        declared.start_point[1],
                        indexed,
                        files,
                        depth + 1,
                    )
            continue
        source = statement.child_by_field_name("source")
        module = None if source is None else _string(source, content)
        clause = next(
            (c for c in statement.named_children if c.type == "export_clause"), None
        )
        if clause is None:
            if module is not None and not any(
                c.type == "namespace_export" for c in statement.named_children
            ):
                stars.append(module)
            continue
        for specifier in clause.named_children:
            original = specifier.child_by_field_name("name")
            alias = specifier.child_by_field_name("alias")
            if original is None or text(alias or original) != name:
                continue
            if module is None:
                # export { local as name }: the module's own declaration.
                return _top_level(file, text(original), indexed, files, depth + 1)
            target = files.resolve(file, module)
            return (
                None
                if target is None
                else _exported(target, text(original), indexed, files, depth + 1)
            )
    for module in stars:
        target = files.resolve(file, module)
        if target is None:
            continue
        found = _exported(target, name, indexed, files, depth + 1)
        if found is not None:
            return found
    return None


def _top_level(file, name, indexed, files, depth):
    """The strings a top-level ``const name`` of ``file`` holds."""
    entry = files.get(file)
    if entry is None:
        return None
    tree, content = entry
    for statement in tree.root_node.named_children:
        declaration = (
            statement.child_by_field_name("declaration")
            if statement.type == "export_statement"
            else statement
        )
        if declaration is None or declaration.type != "lexical_declaration":
            continue
        for item in declaration.named_children:
            declared = item.child_by_field_name("name")
            if (
                item.type == "variable_declarator"
                and declared is not None
                and content[declared.start_byte : declared.end_byte].decode(
                    "utf-8", "replace"
                )
                == name
            ):
                return _declared(
                    file,
                    declared.start_point[0] + 1,
                    declared.start_point[1],
                    indexed,
                    files,
                    depth,
                )
    return None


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


def endpoints(root, found, indexed, parsed, declared=None):
    """(MessageEndpoints, MessageUnreads) of the candidates the index
    resolves to a Redis client's method. ``indexed`` is the run's
    ``ScipReferences``; ``parsed`` maps the analyzed scripts to (tree,
    content). ``declared`` maps (file, line, column) of a call on a client
    the class declares with a Redis client type (``datastores.
    script_declared_uses``) to its client, for calls the index does not
    resolve."""
    files = _Files(root, parsed)
    declared = declared or {}
    touched, out, unread = {}, [], []
    for node, name, method, sites in found:
        symbols = indexed.symbols(
            sites.file, name.start_point[0] + 1, name.start_point[1]
        )
        matched = [m for m in map(_REDIS_METHOD.match, symbols or ()) if m]
        at = (sites.file, node.start_point[0] + 1, node.start_point[1])
        if matched and any(m.group(2) == method for m in matched):
            client = "ioredis" if matched[0].group(1) == "ioredis" else "node-redis"
        elif at in declared:
            client = declared[at] + "-declared"
        else:
            continue
        touched[id(sites)] = sites
        line = node.start_point[0] + 1
        arguments = node.child_by_field_name("arguments")
        given = [
            a
            for a in (arguments.named_children if arguments else ())
            if a.type != "comment"
        ]
        if method in _METHODS:
            wanted = ((_METHODS[method], 0, "redis", client),)
        else:
            # A list used as a queue (redis_lists).
            wanted = tuple(
                (role, index, redis_lists.BROKER, redis_lists.CLIENT)
                for role, index in redis_lists.script_arguments(method)
            )
        for role, index, broker, named in wanted:
            channels = (
                _values(sites.file, given[index], indexed, files)
                if index < len(given)
                else None
            )
            if not channels:
                sites.unread.append(
                    MessageUnread(sites.file, line, role, "destination_not_literal")
                )
                continue
            for channel in dict.fromkeys(channels):
                sites.add(node, role, broker, channel, named)
    for sites in touched.values():
        out.extend(sites.endpoints)
        unread.extend(sites.unread)
    return out, unread
