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


# vscode-jsonrpc and the language server packages built on it, which
# re-export its connection and message types.
SCRIPT_PACKAGES = (
    "vscode-jsonrpc",
    "vscode-languageserver",
    "vscode-languageserver-protocol",
    "vscode-languageclient",
)
# vscode-jsonrpc's message types: new RequestType<P, R, E>("method").
_MESSAGE_TYPE = re.compile(r"(?:Protocol)?(?:Request|Notification)Type\d?")
# Connection methods: a client sends a method, a server registers its
# handler.
SCRIPT_SENDS = frozenset({"sendRequest", "sendNotification"})
SCRIPT_HANDLES = frozenset({"onRequest", "onNotification"})


@dataclass(frozen=True)
class JsonRpcScriptUse:
    file: str
    line: int
    column: int  # 0-based
    name: str
    handles: bool
    function: str  # "sendRequest", "onNotification", ...


def _script_package(module):
    return any(module == p or module.startswith(p + "/") for p in SCRIPT_PACKAGES)


def script_imports(root, content):
    """({local: (module, imported name)}, {namespace local: module}) of a
    script's import statements and ``require`` destructurings."""
    named, spaces = {}, {}
    for statement in root.named_children:
        if statement.type != "import_statement":
            continue
        source = statement.child_by_field_name("source")
        if source is None:
            continue
        module = _text(source, content).strip("'\"`")
        stack = list(statement.named_children)
        while stack:
            node = stack.pop()
            if node.type == "import_specifier":
                imported = node.child_by_field_name("name")
                alias = node.child_by_field_name("alias") or imported
                if imported is not None:
                    named[_text(alias, content)] = (module, _text(imported, content))
            elif node.type == "namespace_import":
                for c in node.named_children:
                    if c.type == "identifier":
                        spaces[_text(c, content)] = module
            else:
                stack.extend(node.named_children)
    # const { RequestType } = require("vscode-jsonrpc")
    stack = [root]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        if node.type != "variable_declarator":
            continue
        value = node.child_by_field_name("value")
        name = node.child_by_field_name("name")
        if value is None or name is None or value.type != "call_expression":
            continue
        function = value.child_by_field_name("function")
        arguments = value.child_by_field_name("arguments")
        if function is None or _text(function, content) != "require":
            continue
        first = next(iter(arguments.named_children), None) if arguments else None
        if first is None or first.type != "string":
            continue
        module = _text(first, content).strip("'\"`")
        if name.type == "identifier":
            spaces[_text(name, content)] = module
        elif name.type == "object_pattern":
            for item in name.named_children:
                if item.type == "shorthand_property_identifier_pattern":
                    local = _text(item, content)
                    named[local] = (module, local)
                elif item.type == "pair_pattern":
                    key = item.child_by_field_name("key")
                    target = item.child_by_field_name("value")
                    if key is not None and target is not None:
                        named[_text(target, content)] = (module, _text(key, content))
    return named, spaces


def _string_value(node, content):
    if node is not None and node.type == "string":
        text = _text(node, content)[1:-1]
        return text if "\\" not in text else None
    return None


def _message_type(node, content, named, spaces, strings):
    """The method a ``new RequestType("method")`` (a vscode-jsonrpc message
    type) gives, else None. The method is a string, or a constant
    ``strings`` gives (the declaring scope's string constants)."""
    if node is None or node.type != "new_expression":
        return None
    constructor = node.child_by_field_name("constructor")
    arguments = node.child_by_field_name("arguments")
    if constructor is None or arguments is None:
        return None
    if constructor.type == "identifier":
        module, imported = named.get(_text(constructor, content), (None, None))
    elif constructor.type == "member_expression":
        space = constructor.child_by_field_name("object")
        prop = constructor.child_by_field_name("property")
        module = spaces.get(_text(space, content)) if space is not None else None
        imported = _text(prop, content) if prop is not None else None
    else:
        return None
    if module is None or not _script_package(module):
        return None
    if not imported or not _MESSAGE_TYPE.fullmatch(imported):
        return None
    first = next(iter(arguments.named_children), None)
    if first is not None and first.type == "identifier":
        return strings.get(_text(first, content))
    return _string_value(first, content)


def message_types(tree, content):
    """{name: method} of the vscode-jsonrpc message types a script declares
    at its top level: ``const X = new RequestType("m")`` as ``X``, and
    ``namespace X { export const type = new RequestType("m") }`` (the
    language server protocol's own style) as ``X.type``."""
    named, spaces = script_imports(tree.root_node, content)
    found = {}

    def constants(body):
        # const declarations in this scope, in order: (name, value node, const)
        for statement in body.named_children:
            if statement.type == "export_statement":
                inner = statement.child_by_field_name("declaration")
                statement = inner if inner is not None else statement
            if statement.type in ("lexical_declaration", "variable_declaration"):
                const = statement.type == "lexical_declaration" and (
                    statement.child(0) is not None
                    and statement.child(0).type == "const"
                )
                for declarator in statement.named_children:
                    if declarator.type != "variable_declarator":
                        continue
                    name = declarator.child_by_field_name("name")
                    value = declarator.child_by_field_name("value")
                    if name is not None and name.type == "identifier":
                        yield _text(name, content), value, const

    def namespaces(body):
        for statement in body.named_children:
            if statement.type in ("export_statement", "expression_statement"):
                inner = statement.child_by_field_name("declaration")
                if inner is None and statement.named_children:
                    inner = statement.named_children[0]
                statement = inner if inner is not None else statement
            if statement.type in ("internal_module", "module"):
                name = statement.child_by_field_name("name")
                inner = statement.child_by_field_name("body")
                if name is not None and inner is not None:
                    yield _text(name, content), inner

    def declarators(body, prefix, outer):
        # The scope's string constants shadow the enclosing scope's.
        strings = dict(outer)
        for name, value, const in constants(body):
            text = _string_value(value, content) if const else None
            if text:
                strings[name] = text
            else:
                strings.pop(name, None)
        for name, value, _ in constants(body):
            method = _message_type(value, content, named, spaces, strings)
            if method:
                found[prefix + name] = method
        if not prefix:
            for name, inner in namespaces(body):
                declarators(inner, name + ".", strings)

    declarators(tree.root_node, "", {})
    return found


def script_uses(file, tree, content, types_of, evaluate):
    """The JSON-RPC methods a script that imports vscode-jsonrpc (or a
    package built on it) sends (``x.sendRequest(m, ...)``,
    ``x.sendNotification``) or registers a handler for (``x.onRequest(m,
    handler)``, ``x.onNotification``). ``m`` is a string, a message type
    the file declares (``message_types``) or imports from a repository
    module (``types_of(file, module)`` gives that module's), or a string
    ``evaluate(node)`` folds (None when it cannot)."""
    root = tree.root_node
    named, spaces = script_imports(root, content)
    if not any(_script_package(m) for m, _ in named.values()) and not any(
        _script_package(m) for m in spaces.values()
    ):
        return []
    own = message_types(tree, content)

    def method(node):
        value = _string_value(node, content)
        if value:
            return value
        key, local = None, None
        if node.type == "identifier":
            key = local = _text(node, content)
        elif node.type == "member_expression":
            head = node.child_by_field_name("object")
            prop = node.child_by_field_name("property")
            if head is None or prop is None:
                return None
            if head.type == "identifier":
                key = _text(node, content)
                local = _text(head, content)
                if local in spaces:
                    # ns.X: the module's X.
                    found = types_of(file, spaces[local]) or {}
                    return found.get(_text(prop, content))
        if key is not None and key in own:
            return own[key]
        if local in named:
            module, imported = named[local]
            found = types_of(file, module) or {}
            return found.get(imported + key[len(local) :])
        return evaluate(node)

    found = []
    stack = [root]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        if node.type != "call_expression":
            continue
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        if function is None or arguments is None:
            continue
        if function.type != "member_expression":
            continue
        prop = function.child_by_field_name("property")
        called = _text(prop, content) if prop is not None else ""
        if called not in SCRIPT_SENDS and called not in SCRIPT_HANDLES:
            continue
        first = next(iter(arguments.named_children), None)
        name = method(first) if first is not None else None
        if not name or _PLACEHOLDER in name:
            continue
        found.append(
            JsonRpcScriptUse(
                file,
                node.start_point[0] + 1,
                node.start_point[1],
                name,
                called in SCRIPT_HANDLES,
                called,
            )
        )
    return found
