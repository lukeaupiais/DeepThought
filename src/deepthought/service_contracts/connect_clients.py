"""TypeScript and JavaScript clients of Connect and nice-grpc services.

The generated descriptor of a service names it in full: protoc-gen-connect-es
writes ``export const XService = { typeName: "pkg.XService", methods }`` and
ts-proto's nice-grpc output ``export const XServiceDefinition = { name,
fullName: "pkg.XService", methods }`` beside ``interface XServiceClient``.
A client is a factory call (``createPromiseClient``, ``createClient``,
``createCallbackClient``, ``factory.create``) whose first argument is such a
descriptor, or a call of a function of the repository that returns a
factory call on its first parameter; a value declared with
``PromiseClient<typeof X>``, ``Client<typeof X>``, ``CallbackClient<typeof
X>`` or ts-proto's ``XServiceClient`` is one too. Descriptors, wrappers and
exported clients are followed through imports (relative paths, tsconfig
``paths`` and workspace packages) into the files that use them; a method
called on a name bound in a file only to clients of one service is a call
of that service's rpc.
"""

from __future__ import annotations

import re

from .grpc import GrpcCall, _enclosing
from ..syntax import identifier

CONNECT_CALL = "service-contracts.grpc-connect-client-call"
CONNECT_IMPL = "service-contracts.grpc-ts-service-impl"  # grpc.CONNECT_TS_IMPL
GRPC_JS_SERVER = "service-contracts.grpc-js-server-interface"  # grpc.GRPC_JS_SERVER
FACTORIES = frozenset(
    {"createPromiseClient", "createClient", "createCallbackClient", "create"}
)
_TEST_FILE = re.compile(
    r"(?:^|/)__tests__/|\.(?:spec|test)(?:\.[\w-]+)?\.[cm]?[jt]sx?$"
)
CLIENT_TYPES = frozenset({"PromiseClient", "Client", "CallbackClient"})


def _text(node, content):
    return content[node.start_byte : node.end_byte].decode("utf-8")


def _walk(node):
    stack = [node]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.named_children))


def _strip(node):
    """The expression under parentheses, ``await``, ``as``, ``satisfies``
    and non-null assertions."""
    while node is not None and node.type in (
        "parenthesized_expression",
        "await_expression",
        "as_expression",
        "satisfies_expression",
        "non_null_expression",
    ):
        if not node.named_children:
            break
        node = node.named_children[0]
    return node


def _string(node, content):
    if node is None or node.type != "string":
        return None
    return _text(node, content)[1:-1]


def _object(node, content):
    found = {}
    if node is None or node.type != "object":
        return found
    for pair in node.named_children:
        if pair.type == "pair":
            key = pair.child_by_field_name("key")
            found[_text(key, content).strip("'\"")] = pair.child_by_field_name("value")
    return found


def _exported(root):
    """(name node, value node, kind) of the file's top-level declarations,
    and whether each is exported."""
    for statement in root.named_children:
        exported = statement.type == "export_statement"
        declaration = (
            statement.child_by_field_name("declaration") if exported else statement
        )
        if declaration is None:
            continue
        if declaration.type in ("lexical_declaration", "variable_declaration"):
            for item in declaration.named_children:
                if item.type == "variable_declarator":
                    yield (
                        item.child_by_field_name("name"),
                        item.child_by_field_name("value"),
                        item,
                        exported,
                    )
        elif declaration.type in (
            "function_declaration",
            "interface_declaration",
            "class_declaration",
        ):
            yield declaration.child_by_field_name("name"), None, declaration, exported


def imports(root, content):
    """{local name: (module, export)}; ``export`` is None for a namespace,
    "default" for a default import."""
    names = {}
    for node in root.named_children:
        if node.type != "import_statement":
            continue
        source = _string(node.child_by_field_name("source"), content)
        if source is None:
            continue
        for clause in node.named_children:
            if clause.type != "import_clause":
                continue
            for item in clause.named_children:
                if item.type == "identifier":
                    names[_text(item, content)] = (source, "default")
                elif item.type == "namespace_import":
                    names[_text(item.named_children[-1], content)] = (source, None)
                elif item.type == "named_imports":
                    for spec in item.named_children:
                        if spec.type != "import_specifier":
                            continue
                        name = spec.child_by_field_name("name")
                        alias = spec.child_by_field_name("alias") or name
                        names[_text(alias, content)] = (
                            source,
                            _text(name, content).strip("'\""),
                        )
    return names


def descriptors(root, content):
    """({descriptor name: full service name}, {client type name: full
    service name}, {server interface name: full service name}) of a
    generated file's top-level declarations: ts-proto's nice-grpc output
    declares ``XClient`` and ``XServiceImplementation`` beside
    ``XDefinition``."""
    found, interfaces = {}, set()
    for name, value, declaration, _ in _exported(root):
        if name is None:
            continue
        if declaration.type == "interface_declaration":
            interfaces.add(_text(name, content))
            continue
        fields = _object(_strip(value), content)
        if "methods" not in fields:
            continue
        full = _string(fields.get("typeName"), content) or _string(
            fields.get("fullName"), content
        )
        if full and "." in full:
            found[_text(name, content)] = full
    types, implementations = {}, {}
    for name, full in found.items():
        if name.endswith("Definition"):
            stem = name.removesuffix("Definition")
            if stem + "Client" in interfaces:
                types[stem + "Client"] = full
            if stem + "Implementation" in interfaces:
                implementations[stem + "Implementation"] = full
    return found, types, implementations


def _parameters(function):
    parameters = function.child_by_field_name("parameters")
    if parameters is None:
        parameter = function.child_by_field_name("parameter")
        return [parameter] if parameter is not None else []
    return [
        p.child_by_field_name("pattern") or p
        for p in parameters.named_children
        if p.type in ("required_parameter", "optional_parameter", "identifier")
    ]


def _first_argument(call):
    arguments = call.child_by_field_name("arguments")
    if arguments is None or not arguments.named_children:
        return None
    return _strip(arguments.named_children[0])


def _callee(call, content):
    function = call.child_by_field_name("function")
    if function is None:
        return None
    if function.type == "identifier":
        return _text(function, content)
    if function.type == "member_expression":
        return _text(function.child_by_field_name("property"), content)
    return None


def wrappers(root, content):
    """Names of the file's top-level functions that return a factory call
    on their first parameter (directly or inside the returned expression)."""
    found = set()
    for name, value, declaration, _ in _exported(root):
        function = declaration if declaration.type == "function_declaration" else value
        if name is None or function is None:
            continue
        if function.type not in (
            "function_declaration",
            "arrow_function",
            "function_expression",
            "function",
        ):
            continue
        parameters = _parameters(function)
        if not parameters or parameters[0].type != "identifier":
            continue
        first = _text(parameters[0], content)
        body = function.child_by_field_name("body")
        if body is None:
            continue
        returned = (
            [body]
            if body.type != "statement_block"
            else [
                r.named_children[0]
                for r in _walk(body)
                if r.type == "return_statement" and r.named_children
            ]
        )
        for expression in returned:
            if any(
                n.type == "call_expression"
                and _callee(n, content) in FACTORIES
                and (argument := _first_argument(n)) is not None
                and argument.type == "identifier"
                and _text(argument, content) == first
                for n in _walk(expression)
            ):
                found.add(_text(name, content))
                break
    return found


class Scripts:
    """Per-file facts of the repository's scripts, and import resolution."""

    def __init__(self, trees, resolve):
        self.trees = trees  # {path: (content, tree)}
        self.resolve = resolve  # (file, module) -> path or None
        self.imports, self.descriptors, self.types, self.wrappers = {}, {}, {}, {}
        self.implementations = {}
        for path, (content, tree) in trees.items():
            root = tree.root_node
            self.imports[path] = imports(root, content)
            (
                self.descriptors[path],
                self.types[path],
                self.implementations[path],
            ) = descriptors(root, content)
            self.wrappers[path] = wrappers(root, content)
        self.exported = {}  # {path: {name: full service}}
        self._wrapper_table = {
            p: dict.fromkeys(w, True) for p, w in self.wrappers.items()
        }

    def origin(self, file, name):
        """(file, export) an imported name comes from, else None."""
        found = self.imports[file].get(name)
        if found is None or found[1] is None:
            return None
        target = self.resolve(file, found[0])
        return (
            None
            if target is None or target not in self.trees
            else (
                target,
                found[1],
            )
        )

    def _lookup(self, table, file, node, content):
        """table[file][name] of a local or imported name, or of ``ns.name``
        for a namespace import."""
        if node is None:
            return None
        if node.type in ("identifier", "type_identifier"):
            name = _text(node, content)
            if name in table.get(file, ()):
                return table[file][name]
            origin = self.origin(file, name)
            return None if origin is None else table.get(origin[0], {}).get(origin[1])
        if node.type in ("member_expression", "nested_type_identifier"):
            owner = node.named_children[0]
            last = node.named_children[-1]
            if owner.type != "identifier":
                return None
            found = self.imports[file].get(_text(owner, content))
            if found is None or found[1] is not None:
                return None
            target = self.resolve(file, found[0])
            return (
                None
                if target is None
                else table.get(target, {}).get(_text(last, content))
            )
        return None

    def descriptor(self, file, node, content):
        return self._lookup(self.descriptors, file, _strip(node), content)

    def client(self, file, node, content):
        """The full service name if ``node`` makes a client, else None."""
        node = _strip(node)
        if node is None:
            return None
        if node.type == "new_expression":  # new Proxy(client, handler)
            constructor = node.child_by_field_name("constructor")
            if constructor is not None and _text(constructor, content) == "Proxy":
                arguments = node.child_by_field_name("arguments")
                if arguments is not None and arguments.named_children:
                    return self.client(file, arguments.named_children[0], content)
            return None
        if node.type != "call_expression":
            return None
        service = self.descriptor(file, _first_argument(node), content)
        if service is None:
            return None
        name = _callee(node, content)
        if name in FACTORIES:
            return service
        function = node.child_by_field_name("function")
        if function is not None and self._lookup(
            self._wrapper_table,
            file,
            function,
            content,
        ):
            return service
        return None

    def typed(self, file, type_node, content):
        """The full service name a declared type names, else None."""
        if type_node is None:
            return None
        if type_node.type == "type_annotation" and type_node.named_children:
            type_node = type_node.named_children[0]
        if type_node.type == "generic_type":
            name = type_node.child_by_field_name("name")
            arguments = type_node.child_by_field_name("type_arguments")
            if (
                name is not None
                and _text(name, content).rpartition(".")[2] in CLIENT_TYPES
                and arguments is not None
                and len(arguments.named_children) == 1
                and arguments.named_children[0].type == "type_query"
                and arguments.named_children[0].named_children
            ):
                return self.descriptor(
                    file, arguments.named_children[0].named_children[0], content
                )
            type_node = name
        return self._lookup(self.types, file, type_node, content)

    def implemented(self, file, type_node, content):
        """The full service name a class's ``implements`` type serves:
        ``ServiceImpl<typeof X>`` (Connect) or ts-proto's
        ``XServiceImplementation``, also inside ``Partial<...>``."""
        if type_node is None:
            return None
        if type_node.type == "generic_type":
            name = type_node.child_by_field_name("name")
            arguments = type_node.child_by_field_name("type_arguments")
            written = _text(name, content).rpartition(".")[2] if name else ""
            inner = (
                arguments.named_children[0]
                if arguments is not None and len(arguments.named_children) == 1
                else None
            )
            if written == "Partial" and inner is not None:
                return self.implemented(file, inner, content)
            if (
                written == "ServiceImpl"
                and inner is not None
                and inner.type == "type_query"
                and inner.named_children
            ):
                return self.descriptor(file, inner.named_children[0], content)
            type_node = name
        return self._lookup(self.implementations, file, type_node, content)


def providers(scripts, definitions, index):
    """GrpcHandlers of classes that implement a service: ``class C
    implements ServiceImpl<typeof X>`` (what a Connect router's
    ``router.service(X, impl)`` takes) or ts-proto's
    ``XServiceImplementation`` (nice-grpc's ``server.add``). The method
    of C named as an rpc (lowerCamel) serves it."""
    from .grpc import GrpcHandler, lower_camel

    by_file = {}
    for d in definitions:
        if d.kind in ("Class", "Method"):
            by_file.setdefault(d.file, []).append(d)
    found = set()
    for file, (content, tree) in scripts.trees.items():
        if _TEST_FILE.search(file):
            continue  # a test's fake serves nothing
        own = by_file.get(file, [])
        for node in _walk(tree.root_node):
            if node.type not in ("class_declaration", "abstract_class_declaration"):
                continue
            heritage = next(
                (c for c in node.named_children if c.type == "class_heritage"), None
            )
            clause = (
                None
                if heritage is None
                else next(
                    (
                        c
                        for c in heritage.named_children
                        if c.type == "implements_clause"
                    ),
                    None,
                )
            )
            if clause is None:
                continue
            services = {}
            for t in clause.named_children:
                service = scripts.implemented(file, t, content)
                if service is not None:
                    services[service] = CONNECT_IMPL
                    continue
                # grpc-js's generated server interface, imported:
                # IXServer (grpc-tools typings) or XServer (ts-proto).
                written = _text(t, content)
                last = written.rpartition(".")[2]
                if not last.endswith("Server") or (
                    "." not in written and written not in scripts.imports.get(file, {})
                ):
                    continue
                stem = last.removesuffix("Server")
                for simple in (stem[1:] if stem.startswith("I") else None, stem):
                    service = index.service(simple)[0] if simple else None
                    if service is not None:
                        services.setdefault(service, GRPC_JS_SERVER)
                        break
            line = node.start_point.row + 1
            owners = [d for d in own if d.kind == "Class" and d.line == line]
            if len(owners) != 1:
                continue
            for service, rule in sorted(services.items()):
                for rpc in sorted({m for s, m in index.methods if s == service}):
                    symbol = f"{owners[0].symbol}.{lower_camel(rpc)}"
                    found.update(
                        GrpcHandler(d.file, d.line, d.id, service, rpc, rule)
                        for d in own
                        if d.kind == "Method" and d.symbol == symbol
                    )
    return found


def _bound(scripts, file, content, root):
    """{name: {full service or None}} of the names a file binds: variables,
    assignments (``this.x = ...``), class fields and parameters."""
    bound = {}

    def bind(name_node, service):
        if name_node is None:
            return
        if name_node.type == "member_expression":
            name_node = name_node.child_by_field_name("property")
        if name_node is None or name_node.type not in (
            "identifier",
            "property_identifier",
            "private_property_identifier",
        ):
            return
        bound.setdefault(_text(name_node, content), set()).add(service)

    for node in _walk(root):
        kind = node.type
        if kind == "variable_declarator" or kind in (
            "public_field_definition",
            "field_definition",
        ):
            name = node.child_by_field_name("name") or node.child_by_field_name(
                "property"
            )
            value = node.child_by_field_name("value")
            typed = scripts.typed(file, node.child_by_field_name("type"), content)
            if typed is not None:
                bind(name, typed)
            elif value is not None:
                bind(name, scripts.client(file, value, content))
        elif kind == "assignment_expression":
            bind(
                node.child_by_field_name("left"),
                scripts.client(file, node.child_by_field_name("right"), content),
            )
        elif kind in ("required_parameter", "optional_parameter"):
            typed = scripts.typed(file, node.child_by_field_name("type"), content)
            if typed is not None:
                bind(node.child_by_field_name("pattern"), typed)
    return bound


def extract(scripts, repository_id, definitions):
    """GrpcCalls of every script file, with rule ``CONNECT_CALL``."""
    bound = {}
    for file, (content, tree) in scripts.trees.items():
        bound[file] = _bound(scripts, file, content, tree.root_node)
        exported = {}
        for name, value, declaration, is_exported in _exported(tree.root_node):
            if not is_exported or name is None:
                continue
            services = bound[file].get(_text(name, content), set())
            if len(services) == 1 and None not in services:
                exported[_text(name, content)] = next(iter(services))
        scripts.exported[file] = exported
    calls = []
    for file, (content, tree) in scripts.trees.items():
        names = bound[file]
        for local in scripts.imports[file]:
            origin = scripts.origin(file, local)
            if origin is not None and origin[1] in scripts.exported.get(origin[0], {}):
                names.setdefault(local, set()).add(
                    scripts.exported[origin[0]][origin[1]]
                )
        clients = {
            name: next(iter(services))
            for name, services in names.items()
            if len(services) == 1 and None not in services
        }
        find = _enclosing(definitions, file)
        ordinals = {}
        for node in _walk(tree.root_node):
            if node.type != "call_expression":
                continue
            function = node.child_by_field_name("function")
            if function is None or function.type != "member_expression":
                continue
            receiver = _strip(function.child_by_field_name("object"))
            method = function.child_by_field_name("property")
            if receiver is None or method is None:
                continue
            service = scripts.client(file, receiver, content)
            if service is None:
                last = receiver
                if receiver.type == "member_expression":
                    last = receiver.child_by_field_name("property")
                if last is not None and last.type in (
                    "identifier",
                    "property_identifier",
                    "private_property_identifier",
                ):
                    service = clients.get(_text(last, content))
            if service is None:
                continue
            key = f"{service}.{_text(method, content)}"
            ordinal = ordinals.get(key, 0)
            ordinals[key] = ordinal + 1
            calls.append(
                GrpcCall(
                    id=identifier(repository_id, file, key, "GrpcCall", ordinal),
                    file=file,
                    line=method.start_point.row + 1,
                    column=method.start_point.column,
                    caller_id=find(node),
                    service=service,
                    method=_text(method, content),
                    rule=CONNECT_CALL,
                )
            )
    return calls
