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

protoc-gen-es (v2) declares a descriptor as ``export const XService:
GenService<...> = serviceDesc(file_x, 0)``, which names the service only
through the encoded file, and the ``x_pb`` module is often built, not
committed. A name imported from ``.../x_pb`` that no file of the
repository declares a descriptor for is the service of that simple name
in the proto file ``x.proto`` whose path shares the longest unique tail
with the module's. A repository function that returns a function making
a client on its first parameter (``createClientFor(X)`` returning
``(transport) => createClient(X, transport)``) makes, when called on a
descriptor, a maker: a call of the maker, or a value declared
``ReturnType<typeof maker>``, is a client of that service.
"""

from __future__ import annotations

import re

from deepthought.analysis.tools.service_contracts.rpc.grpc import (
    _GRPC_PB,
    STUB_CALL,
    GrpcCall,
    _enclosing,
)
from deepthought.analysis.tools.tree_sitter.syntax import (
    adjacent_decorators,
    identifier,
)

CONNECT_CALL = "service-contracts.grpc-connect-client-call"
CONNECT_IMPL = "service-contracts.grpc-ts-service-impl"  # grpc.CONNECT_TS_IMPL
GRPC_JS_SERVER = "service-contracts.grpc-js-server-interface"  # grpc.GRPC_JS_SERVER
FACTORIES = frozenset(
    {"createPromiseClient", "createClient", "createCallbackClient", "create"}
)
_TEST_FILE = re.compile(
    r"(?:^|/)__tests__/|\.(?:spec|test)(?:\.[\w-]+)?\.[cm]?[jt]sx?$"
)
# protoc-gen-es writes the descriptors of ``x.proto`` to ``x_pb.(js|ts)``.
_PB = re.compile(r"_pb(?:\.[cm]?[jt]s|\.d\.ts)?$")
_FULL_NAME = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
CLIENT_TYPES = frozenset({"PromiseClient", "Client", "CallbackClient"})
# NestJS's gRPC transport: ClientGrpc.getService(name) makes a client of
# the proto service of that name; @GrpcMethod(service?, rpc?) (and its
# streaming forms) routes an rpc to the decorated controller method.
NEST_MODULE = "@nestjs/microservices"
NEST_DECORATORS = frozenset({"GrpcMethod", "GrpcStreamMethod", "GrpcStreamCall"})
NEST_CALL = "service-contracts.grpc-nest-client-call"
NEST_METHOD = "service-contracts.grpc-nest-method"
NEST_CONTROLLER = "service-contracts.grpc-nest-controller-methods"


class _NestService(str):
    """A service name ClientGrpc.getService gave: the simple (or full)
    name as written, marked so its calls carry ``NEST_CALL``."""


class _GeneratedClient(str):
    """The simple service name of a client class imported from a generated
    client module (``XServiceClient`` from protoc-gen-grpc-web's
    ``x_grpc_web_pb`` or ``XServiceClientPb``, grpc-tools' ``x_grpc_pb``),
    marked so its calls carry the stub-call rule. The module need not be in
    the repository: generated code is often built, not committed."""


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
    service name}, {server interface name: full service name}, {client
    class name: full service name}) of a generated file's top-level
    declarations: ts-proto's nice-grpc output declares ``XClient`` and
    ``XServiceImplementation`` beside ``XDefinition``; its grpc-js output
    declares the client class ``XClient = makeGenericClientConstructor(
    XService, "pkg.X")`` beside ``interface XClient``."""
    found, interfaces, constructors = {}, set(), {}
    for name, value, declaration, _ in _exported(root):
        if name is None:
            continue
        if declaration.type == "interface_declaration":
            interfaces.add(_text(name, content))
            continue
        made = _strip(value)
        if (
            made is not None
            and made.type == "call_expression"
            and _callee(made, content) == "makeGenericClientConstructor"
        ):
            # grpc-js: makeGenericClientConstructor(definition, serviceName)
            # makes the client class of serviceName (ts-proto's grpc-js
            # output writes the full name, ``"pkg.XService"``).
            arguments = made.child_by_field_name("arguments")
            given = arguments.named_children if arguments is not None else []
            full = _string(given[1], content) if len(given) > 1 else None
            if full and _FULL_NAME.fullmatch(full):
                constructors[_text(name, content)] = full
            continue
        fields = _object(made, content)
        if "methods" not in fields:
            continue
        full = _string(fields.get("typeName"), content) or _string(
            fields.get("fullName"), content
        )
        # A proto without a package names its service alone ("Dispatcher").
        if full and _FULL_NAME.fullmatch(full):
            found[_text(name, content)] = full
    types, implementations = {}, {}
    for name, full in found.items():
        if name.endswith("Definition"):
            stem = name.removesuffix("Definition")
            if stem + "Client" in interfaces:
                types[stem + "Client"] = full
            if stem + "Implementation" in interfaces:
                implementations[stem + "Implementation"] = full
    # ts-proto's grpc-js output declares the client's interface under the
    # class's name (``interface XServiceClient extends Client``).
    types.update(
        (name, full) for name, full in constructors.items() if name in interfaces
    )
    return found, types, implementations, constructors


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
    """{name: curried} of the file's top-level functions that return a
    factory call on their first parameter (directly or inside the returned
    expression); curried when what they return is itself a function."""
    found = {}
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
                found[_text(name, content)] = expression.type in (
                    "arrow_function",
                    "function_expression",
                    "function",
                )
                break
    return found


def _class_fields(root, content):
    """{class name: {field name: declared type node}} of the file's
    top-level classes."""
    found = {}
    for name, _, declaration, _ in _exported(root):
        if name is None or declaration.type != "class_declaration":
            continue
        fields = found.setdefault(_text(name, content), {})
        body = declaration.child_by_field_name("body")
        for member in body.named_children if body is not None else ():
            if member.type in ("public_field_definition", "field_definition"):
                field = member.child_by_field_name(
                    "name"
                ) or member.child_by_field_name("property")
                kind = member.child_by_field_name("type")
                if field is not None and kind is not None:
                    fields[_text(field, content)] = kind
            elif member.type == "method_definition":
                # constructor(private readonly x: T)
                if _text(member.child_by_field_name("name"), content) != "constructor":
                    continue
                parameters = member.child_by_field_name("parameters")
                for parameter in parameters.named_children if parameters else ():
                    if not any(
                        c.type in ("accessibility_modifier", "readonly")
                        or _text(c, content) == "readonly"
                        for c in parameter.children
                    ):
                        continue
                    pattern = parameter.child_by_field_name("pattern")
                    kind = parameter.child_by_field_name("type")
                    if pattern is not None and kind is not None:
                        fields[_text(pattern, content)] = kind
    return found


def _type_name(kind):
    """The type identifier a type annotation names, else None."""
    if kind is not None and kind.type == "type_annotation" and kind.named_children:
        kind = kind.named_children[0]
    if kind is not None and kind.type in ("type_identifier", "nested_type_identifier"):
        return kind
    return None


def _enclosing_class(node, content):
    """The name of the top-level class declaration around ``node``."""
    found = None
    while node is not None:
        if node.type == "class_declaration":
            name = node.child_by_field_name("name")
            found = None if name is None else _text(name, content)
        node = node.parent
    return found


def _constants(root, content):
    """{name: string} of the file's top-level constants holding a string
    literal (ts-proto's ``export const X_SERVICE_NAME = "XService"``)."""
    found = {}
    for name, value, declaration, _ in _exported(root):
        if name is None or declaration.type != "variable_declarator":
            continue
        parent = declaration.parent
        if parent is None or parent.type != "lexical_declaration":
            continue
        if not any(c.type == "const" for c in parent.children):
            continue
        text = _string(_strip(value), content)
        if text is not None:
            found[_text(name, content)] = text
    return found


def _return_types(root, content):
    """{name: declared return type node} of the file's top-level
    functions."""
    found = {}
    for name, value, declaration, _ in _exported(root):
        function = declaration if declaration.type == "function_declaration" else value
        if name is None or function is None:
            continue
        if function.type not in ("function_declaration", "arrow_function"):
            continue
        kind = function.child_by_field_name("return_type")
        if kind is not None:
            found[_text(name, content)] = kind
    return found


class Scripts:
    """Per-file facts of the repository's scripts, and import resolution."""

    def __init__(self, trees, resolve, services=None):
        self.trees = trees  # {path: (content, tree)}
        self.resolve = resolve  # (file, module) -> path or None
        # {proto file path: {simple service name: full name}}
        self.services = services or {}
        self.imports, self.descriptors, self.types, self.wrappers = {}, {}, {}, {}
        self.implementations, self.returns = {}, {}
        self.constructors = {}
        self.fields, self.classes = {}, {}
        self.strings, self.controllers = {}, {}
        for path, (content, tree) in trees.items():
            root = tree.root_node
            self.imports[path] = imports(root, content)
            (
                self.descriptors[path],
                self.types[path],
                self.implementations[path],
                self.constructors[path],
            ) = descriptors(root, content)
            self.wrappers[path] = wrappers(root, content)
            self.returns[path] = {
                name: (path, kind)
                for name, kind in _return_types(root, content).items()
            }
            self.fields[path] = _class_fields(root, content)
            self.classes[path] = {name: (path, name) for name in self.fields[path]}
            self.strings[path] = _constants(root, content)
        for path, (content, tree) in trees.items():
            self.controllers[path] = self._controller_functions(
                path, tree.root_node, content
            )
        self.exported = {}  # {path: {name: full service}}
        self._reexport_table = {}
        self._wrapper_table = {
            p: dict.fromkeys(w, True) for p, w in self.wrappers.items()
        }
        self._curried_table = {
            p: {name: True for name, curried in w.items() if curried}
            for p, w in self.wrappers.items()
        }
        # {path: {name: full service}} of top-level values a curried
        # wrapper made on a descriptor.
        self.makers = {}
        for path, (content, tree) in trees.items():
            self.makers[path] = {}
            for name, value, _, _ in _exported(tree.root_node):
                made = _strip(value)
                if name is None or made is None or made.type != "call_expression":
                    continue
                if not self._lookup(
                    self._curried_table,
                    path,
                    made.child_by_field_name("function"),
                    content,
                ):
                    continue
                service = self.descriptor(path, _first_argument(made), content)
                if service is not None:
                    self.makers[path][_text(name, content)] = service

    def nest(self, file):
        """{local name: export} of the names a file imports from
        @nestjs/microservices."""
        return {
            local: export
            for local, (module, export) in self.imports[file].items()
            if module == NEST_MODULE and export is not None
        }

    def text(self, file, node, content):
        """The string a literal, or a constant followed through imports,
        holds; else None."""
        node = _strip(node)
        return _string(node, content) or self._lookup(self.strings, file, node, content)

    def _controller_functions(self, file, root, content):
        """{name: service} of the file's top-level functions whose body
        applies @nestjs/microservices's GrpcMethod (or a streaming form)
        with one service name, as ts-proto's ``XControllerMethods()``
        class decorator does to the methods of the class it decorates."""
        decorators = {
            local
            for local, export in self.nest(file).items()
            if export in NEST_DECORATORS
        }
        found = {}
        if not decorators:
            return found
        for name, value, declaration, _ in _exported(root):
            function = (
                declaration if declaration.type == "function_declaration" else value
            )
            if name is None or function is None:
                continue
            services = {
                self.text(file, _first_argument(n), content)
                for n in _walk(function)
                if n.type == "call_expression"
                and _callee(n, content) in decorators
                and n.child_by_field_name("function").type == "identifier"
            }
            if len(services) == 1 and None not in services:
                found[_text(name, content)] = services.pop()
        return found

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

    def _generated_client(self, file, name):
        """The simple service of a client class ``name`` imports from a
        generated client module, else None."""
        found = self.imports[file].get(name)
        if found is None or found[1] is None or not _GRPC_PB.search(found[0]):
            return None
        export = found[1]
        for suffix in ("PromiseClient", "Client"):
            if export.endswith(suffix) and len(export) > len(suffix):
                return _GeneratedClient(export[: -len(suffix)])
        return None

    def _generated_descriptor(self, module, export):
        """The full name of service ``export`` of the proto file a
        generated descriptor module ``module`` (``.../x_pb``) was made
        from: of the proto files declaring a service of that simple name,
        the one whose path shares the longest tail with the module's,
        when one does."""
        if export is None or not _PB.search(module):
            return None
        stem = _PB.sub("", module).split("/")
        stem[-1] += ".proto"
        best, ties = 0, []
        for proto, names in self.services.items():
            full = names.get(export)
            if full is None:
                continue
            parts = proto.split("/")
            shared = 0
            while (
                shared < min(len(parts), len(stem))
                and parts[-1 - shared] == stem[-1 - shared]
            ):
                shared += 1
            if shared > best:
                best, ties = shared, [full]
            elif shared == best and shared:
                ties.append(full)
        return ties[0] if len(set(ties)) == 1 else None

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
            found = None if origin is None else self.exported_from(table, *origin)
            if found is None and table in (self.types, self.constructors):
                found = self._generated_client(file, name)
            if found is None and table is self.descriptors:
                found = self._generated_descriptor(
                    *self.imports[file].get(name, ("", None))
                )
            return found
        if node.type in ("member_expression", "nested_type_identifier"):
            owner = node.named_children[0]
            last = node.named_children[-1]
            if owner.type != "identifier":
                return None
            found = self.imports[file].get(_text(owner, content))
            if found is None or found[1] is not None:
                return None
            target = self.resolve(file, found[0])
            made = (
                None
                if target is None
                else self.exported_from(table, target, _text(last, content))
            )
            if made is None and table is self.descriptors:
                made = self._generated_descriptor(found[0], _text(last, content))
            return made
        return None

    def exported_from(self, table, path, name, depth=0):
        """table[path][name], or the same name a file re-exports from
        another (``export * from "./x"``, ``export { a as name } from
        "./x"``, as a barrel index does)."""
        found = table.get(path, {}).get(name)
        if found is not None or depth > 8 or path not in self.trees:
            return found
        for module, names in self._reexports(path):
            if names is None:
                exported = name
            elif name in names:
                exported = names[name]
            else:
                continue
            target = self.resolve(path, module)
            if target is not None and target != path:
                found = self.exported_from(table, target, exported, depth + 1)
                if found is not None:
                    return found
        return None

    def _reexports(self, path):
        """[(module, {exported name: name in module} or None for all)] of
        a file's ``export ... from`` statements."""
        if path not in self._reexport_table:
            content, tree = self.trees[path]
            found = []
            for node in tree.root_node.named_children:
                if node.type != "export_statement":
                    continue
                module = _string(node.child_by_field_name("source"), content)
                if module is None:
                    continue
                clause = next(
                    (c for c in node.named_children if c.type == "export_clause"), None
                )
                if clause is None:
                    if not any(
                        c.type == "namespace_export" for c in node.named_children
                    ):
                        found.append((module, None))
                    continue
                names = {}
                for spec in clause.named_children:
                    if spec.type == "export_specifier":
                        name = spec.child_by_field_name("name")
                        alias = spec.child_by_field_name("alias") or name
                        names[_text(alias, content)] = _text(name, content)
                found.append((module, names))
            self._reexport_table[path] = found
        return self._reexport_table[path]

    def descriptor(self, file, node, content):
        return self._lookup(self.descriptors, file, _strip(node), content)

    def client(self, file, node, content):
        """The full service name if ``node`` makes a client, else None."""
        node = _strip(node)
        if node is None:
            return None
        if node.type == "new_expression":
            constructor = node.child_by_field_name("constructor")
            # new XServiceClient(address, credentials) of a grpc-js client
            # class.
            made = self._lookup(self.constructors, file, constructor, content)
            if made is not None:
                return made
            # new Proxy(client, handler)
            if constructor is not None and _text(constructor, content) == "Proxy":
                arguments = node.child_by_field_name("arguments")
                if arguments is not None and arguments.named_children:
                    return self.client(file, arguments.named_children[0], content)
            return None
        if node.type != "call_expression":
            return None
        function = node.child_by_field_name("function")
        if (
            function is not None
            and function.type == "member_expression"
            and _callee(node, content) == "getService"
            and NEST_MODULE in {m for m, _ in self.imports[file].values()}
        ):
            service = self.text(file, _first_argument(node), content)
            return None if service is None else _NestService(service)
        # A repository function declared to return a client type
        # (``function createEventsRpc(t): EventsServiceClient``).
        returned = self._lookup(self.returns, file, function, content)
        if returned is not None:
            path, kind = returned
            service = self.typed(path, kind, self.trees[path][0])
            if service is not None:
                return service
        # A call of a maker (``createXClient(transport)``).
        made = self._lookup(self.makers, file, function, content)
        if made is not None:
            return made
        service = self.descriptor(file, _first_argument(node), content)
        if service is None:
            return None
        name = _callee(node, content)
        if name in FACTORIES:
            return service
        if (
            function is not None
            and self._lookup(self._wrapper_table, file, function, content)
            and not self._lookup(self._curried_table, file, function, content)
        ):
            return service
        return None

    def field(self, file, receiver, content):
        """The full service name of ``this.x`` or ``this.x.y`` by the
        declared types of the enclosing class's fields (``client:
        XServiceClient``; ``x: Wrapper`` whose ``y`` is one), which the
        compiler holds every value assigned to them to; else None."""
        if receiver is None or receiver.type != "member_expression":
            return None
        owner = _strip(receiver.child_by_field_name("object"))
        name = receiver.child_by_field_name("property")
        if owner is None or name is None:
            return None
        cls = _enclosing_class(receiver, content)
        if cls is None:
            return None
        path = file
        if owner.type == "member_expression":
            inner = _strip(owner.child_by_field_name("object"))
            held = owner.child_by_field_name("property")
            if inner is None or inner.type != "this" or held is None:
                return None
            declared = self.fields[file].get(cls, {}).get(_text(held, content))
            if declared is None:
                return None
            found = self._lookup(self.classes, file, _type_name(declared), content)
            if found is None:
                return None
            path, cls = found
        elif owner.type != "this":
            return None
        declared = self.fields[path].get(cls, {}).get(_text(name, content))
        if declared is None:
            return None
        return self.typed(path, declared, self.trees[path][0])

    def typed(self, file, type_node, content):
        """The full service name a declared type names, else None."""
        if type_node is None:
            return None
        if type_node.type == "type_annotation" and type_node.named_children:
            type_node = type_node.named_children[0]
        if type_node.type == "generic_type":
            name = type_node.child_by_field_name("name")
            arguments = type_node.child_by_field_name("type_arguments")
            written = "" if name is None else _text(name, content)
            # ReturnType<typeof maker>
            if (
                written == "ReturnType"
                and arguments is not None
                and len(arguments.named_children) == 1
                and arguments.named_children[0].type == "type_query"
                and arguments.named_children[0].named_children
            ):
                return self._lookup(
                    self.makers,
                    file,
                    arguments.named_children[0].named_children[0],
                    content,
                )
            if (
                name is not None
                and written.rpartition(".")[2] in CLIENT_TYPES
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
    from deepthought.analysis.tools.service_contracts.rpc.grpc import (
        GrpcHandler,
        lower_camel,
    )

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


def _decorators(node):
    """The decorators written on a class declaration (also those on the
    ``export`` statement around it) or, for a class member, the ones
    written just before it in the class body."""
    found = [c for c in node.named_children if c.type == "decorator"]
    if node.type in ("class_declaration", "abstract_class_declaration"):
        parent = node.parent
        if parent is not None and parent.type == "export_statement":
            found = [c for c in parent.named_children if c.type == "decorator"] + found
        return found
    return adjacent_decorators(node)[0] + found


def nest_handlers(scripts, definitions, index):
    """GrpcHandlers of NestJS gRPC controllers.

    A method decorated ``@GrpcMethod(service?, rpc?)`` (or
    ``GrpcStreamMethod``/``GrpcStreamCall``), imported from
    @nestjs/microservices, serves the rpc of ``service`` (by default the
    class's name) named ``rpc`` (by default the method's name with its
    first letter capitalized), as NestJS routes it: the rpc as the proto
    writes it or in lowerCamel. A class decorated with a function that
    applies GrpcMethod for one service (ts-proto's ``XControllerMethods()``)
    serves each rpc of that service by its method named lowerCamel."""
    from deepthought.analysis.tools.service_contracts.rpc.grpc import (
        GrpcHandler,
        lower_camel,
    )

    by_file = {}
    for d in definitions:
        if d.kind in ("Class", "Method"):
            by_file.setdefault(d.file, []).append(d)
    found = set()
    for file, (content, tree) in scripts.trees.items():
        if _TEST_FILE.search(file):
            continue
        own = by_file.get(file, [])
        nest = {
            local
            for local, export in scripts.nest(file).items()
            if export in NEST_DECORATORS
        }
        for node in _walk(tree.root_node):
            if node.type not in ("class_declaration", "abstract_class_declaration"):
                continue
            name = node.child_by_field_name("name")
            body = node.child_by_field_name("body")
            line = node.start_point.row + 1
            owners = [d for d in own if d.kind == "Class" and d.line == line]
            if name is None or body is None or len(owners) != 1:
                continue
            owner = owners[0]

            def method(written):
                return [
                    d
                    for d in own
                    if d.kind == "Method" and d.symbol == f"{owner.symbol}.{written}"
                ]

            for decorator in _decorators(node):
                call = decorator.named_children[0] if decorator.named_children else None
                if call is None or call.type != "call_expression":
                    continue
                simple = scripts._lookup(
                    scripts.controllers,
                    file,
                    call.child_by_field_name("function"),
                    content,
                )
                service = None if simple is None else index.service(simple)[0]
                if service is None:
                    continue
                for rpc in sorted({m for s, m in index.methods if s == service}):
                    found.update(
                        GrpcHandler(d.file, d.line, d.id, service, rpc, NEST_CONTROLLER)
                        for d in method(lower_camel(rpc))
                    )
            if not nest:
                continue
            for member in body.named_children:
                if member.type != "method_definition":
                    continue
                key = member.child_by_field_name("name")
                if key is None:
                    continue
                written = _text(key, content)
                for decorator in _decorators(member):
                    call = (
                        decorator.named_children[0]
                        if decorator.named_children
                        else None
                    )
                    if (
                        call is None
                        or call.type != "call_expression"
                        or _callee(call, content) not in nest
                        or call.child_by_field_name("function").type != "identifier"
                    ):
                        continue
                    arguments = call.child_by_field_name("arguments")
                    given = [
                        scripts.text(file, a, content)
                        for a in (arguments.named_children if arguments else ())
                    ]
                    simple = (given[0] if given else None) or _text(name, content)
                    rpc_name = (given[1] if len(given) > 1 else None) or (
                        written[:1].upper() + written[1:]
                    )
                    service = index.service(simple)[0]
                    rpc = None if service is None else index.method(service, rpc_name)
                    if rpc is None:
                        continue
                    found.update(
                        GrpcHandler(d.file, d.line, d.id, service, rpc, NEST_METHOD)
                        for d in method(written)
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
            service = (
                None
                if origin is None
                else scripts.exported_from(scripts.exported, *origin)
            )
            if service is not None:
                names.setdefault(local, set()).add(service)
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
            service = scripts.client(file, receiver, content) or scripts.field(
                file, receiver, content
            )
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
                    rule=NEST_CALL
                    if isinstance(service, _NestService)
                    else STUB_CALL
                    if isinstance(service, _GeneratedClient)
                    else CONNECT_CALL,
                )
            )
    return calls
