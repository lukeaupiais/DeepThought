"""JSON-RPC methods: the clients that call one by name and the interface
methods a JSON-RPC proxy serves under that name.

- Go clients: calls go/types resolves to ``Call``, ``Notify`` or
  ``DispatchCall`` of ``github.com/sourcegraph/jsonrpc2`` (a ``*Conn`` or an
  interface the package declares), with the method's name as gofacts folds
  the second argument (``conn.Call(ctx, "getWorkspace", params, &res)``).
- TypeScript servers: a JSON-RPC proxy (``JsonRpcProxy<T>``,
  ``JsonRpcProxyFactory<T>``, ``RpcProxy<T>``, ``RpcProxyFactory<T>``, imported
  from ``@theia/core``, whose messaging exports them) calls the target's
  methods by their names, so each method of the interface ``T``
  names (or the interface a type parameter ``T extends X`` is bound by), and
  of the interfaces it extends, serves the method of its name. Interfaces are
  found by name among the repository's declarations; a name declared by
  several interfaces is not read. A type of one of those names that the
  file does not import from ``@theia/core`` (a repository's own) is not read.
"""

from dataclasses import dataclass
import re

GO_PACKAGE = "github.com/sourcegraph/jsonrpc2"
GO_METHODS = frozenset({"Call", "Notify", "DispatchCall"})
PROXY_TYPES = frozenset(
    {"JsonRpcProxy", "JsonRpcProxyFactory", "RpcProxy", "RpcProxyFactory"}
)
PROXY_PACKAGE = "@theia/core"
_PLACEHOLDER = "{"


@dataclass(frozen=True)
class JsonRpcRequest:
    file: str
    line: int
    column: int  # 0-based
    name: str
    function: str  # "jsonrpc2.Call", ...


def go_requests(calls):
    """JsonRpcRequests of gofacts calls (go_facts.GoCall)."""
    found = []
    for call in calls:
        if call.declared != GO_PACKAGE or call.method not in GO_METHODS:
            continue
        if len(call.texts) < 2 or call.texts[1] is None:
            continue
        for name in dict.fromkeys(call.texts[1]):
            if name and _PLACEHOLDER not in name and "\x00" not in name:
                found.append(
                    JsonRpcRequest(
                        call.file,
                        call.line,
                        call.column,
                        name,
                        f"jsonrpc2.{call.method}",
                    )
                )
    return found


def _text(node, content):
    return content[node.start_byte : node.end_byte].decode("utf-8", "replace")


def _last_name(node, content):
    """The last identifier of a (possibly qualified) type name."""
    if node.type in ("type_identifier", "identifier"):
        return _text(node, content)
    if node.type in ("nested_type_identifier", "member_expression"):
        return _text(node, content).rsplit(".", 1)[-1]
    return None


def _bound(name, node, content):
    """What the type parameter ``name`` of a declaration around ``node`` is
    bound by (``T extends X``: X), else None."""
    current = node.parent
    while current is not None:
        parameters = current.child_by_field_name("type_parameters")
        if parameters is not None:
            for parameter in parameters.named_children:
                if parameter.type != "type_parameter":
                    continue
                own = parameter.child_by_field_name("name")
                if own is None or _text(own, content) != name:
                    continue
                constraint = parameter.child_by_field_name("constraint")
                if constraint is None:
                    return None
                for child in constraint.named_children:
                    if child.type == "generic_type":
                        child = child.child_by_field_name("name") or child
                    found = _last_name(child, content)
                    if found:
                        return found
                return None
        current = current.parent
    return None


def _from_package(module):
    return module == PROXY_PACKAGE or module.startswith(PROXY_PACKAGE + "/")


def _proxy_bindings(root, content):
    """(local names bound to a proxy type, namespace names) that the file's
    imports from ``@theia/core`` bind."""
    named, spaces = set(), set()
    for statement in root.named_children:
        if statement.type != "import_statement":
            continue
        source = statement.child_by_field_name("source")
        if source is None or not _from_package(_text(source, content).strip("'\"`")):
            continue
        stack = list(statement.named_children)
        while stack:
            node = stack.pop()
            if node.type == "import_specifier":
                imported = node.child_by_field_name("name")
                alias = node.child_by_field_name("alias") or imported
                if imported is not None and _text(imported, content) in PROXY_TYPES:
                    named.add(_text(alias, content))
            elif node.type == "namespace_import":
                spaces.update(
                    _text(c, content)
                    for c in node.named_children
                    if c.type == "identifier"
                )
            else:
                stack.extend(node.named_children)
    return named, spaces


def _is_proxy(head, content, named, spaces):
    if head.type in ("type_identifier", "identifier"):
        return _text(head, content) in named
    if head.type in ("nested_type_identifier", "member_expression"):
        space, _, last = _text(head, content).rpartition(".")
        return space in spaces and last in PROXY_TYPES
    return False


def proxied_interfaces(tree, content):
    """The names of the interfaces this file serves (or calls) through a
    JSON-RPC proxy: the first type argument of ``JsonRpcProxy<...>`` and the
    other proxy types imported from ``@theia/core``, a type parameter
    replaced by its bound."""
    named, spaces = _proxy_bindings(tree.root_node, content)
    if not named and not spaces:
        return set()
    names = set()
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        if node.type == "generic_type":
            head = node.child_by_field_name("name")
            arguments = node.child_by_field_name("type_arguments")
        elif node.type == "new_expression":
            head = node.child_by_field_name("constructor")
            arguments = node.child_by_field_name("type_arguments")
        else:
            continue
        if head is None or arguments is None:
            continue
        if not _is_proxy(head, content, named, spaces):
            continue
        first = next(iter(arguments.named_children), None)
        if first is None:
            continue
        if first.type == "generic_type":
            first = first.child_by_field_name("name") or first
        name = _last_name(first, content)
        if not name:
            continue
        names.add(_bound(name, node, content) or name)
    return names


_EXTENDS = re.compile(r"\bextends\b(.*)$", re.DOTALL)


def _bases(header):
    """The interface names an ``interface X<...> extends A, B<C>`` header
    names after ``extends``."""
    match = _EXTENDS.search(header)
    if not match:
        return []
    depth, part, parts = 0, "", []
    for char in match.group(1):
        if char == "<":
            depth += 1
        elif char == ">":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(part)
            part = ""
            continue
        if depth == 0 and char != ">":
            part += char
    parts.append(part)
    return [p.strip().rsplit(".", 1)[-1] for p in parts if p.strip()]


def served_methods(names, definitions, header_of):
    """(definition, method name) of each method of the interfaces ``names``
    and of the interfaces they extend. ``header_of(definition)`` is the
    interface's source text up to its body."""
    interfaces = {}
    for d in definitions:
        if d.kind == "Interface" and "." not in d.symbol:
            interfaces.setdefault(d.symbol, []).append(d)
    members = {}
    for d in definitions:
        owner, dot, member = d.symbol.rpartition(".")
        if dot and "." not in owner and d.kind in ("Method", "Function", "Property"):
            members.setdefault((d.file, owner), []).append((d, member))
    found, seen = [], set()
    pending = sorted(names)
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        declared = interfaces.get(name, [])
        if len(declared) != 1:
            continue
        interface = declared[0]
        for d, member in members.get((interface.file, name), ()):
            if interface.line <= d.line <= interface.end_line:
                found.append((d, member))
        pending.extend(_bases(header_of(interface)))
    return found
