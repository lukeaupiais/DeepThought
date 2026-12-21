"""gRPC contracts: services declared in .proto files, their servers and stubs.

A method's identity is its fully qualified protobuf name
(``package.Service/Method``), which is what travels on the wire, so copies of
one .proto file in several services declare one method. Code refers to a
service by its simple name (``NewCartServiceClient``, ``CartServiceStub``,
``CartServiceGrpc``); a simple name declared by more than one package is
ambiguous and links nothing.
"""

from collections import defaultdict
import dataclasses
from dataclasses import dataclass, replace
from hashlib import sha256
import os
from pathlib import Path
import re

from deepthought.core.definition_files import in_directory, in_file
from deepthought.common.path_patterns import matches_any
from deepthought.analysis.tools.tree_sitter.syntax import identifier, make_parser
from ..routes.web import _js_modules

# Generated code declares every service's stub and base class; it is not a
# server or a client of its own.
GENERATED_SUFFIXES = (
    ".pb.go",
    "_grpc.pb.go",
    "_pb2.py",
    "_pb2_grpc.py",
    "_pb.js",
    "_grpc_pb.js",
    "_pb.d.ts",
    "_grpc_pb.d.ts",
)


@dataclass(frozen=True)
class ProtoMethod:
    """An ``rpc`` of a ``service`` in a .proto file."""

    service: str  # fully qualified: package.Service
    method: str
    file: str
    line: int
    # unary | client | server | bidi, or None when the signature is not read.
    streaming: str | None = None
    # The request and response message types, fully qualified (pkg.Point).
    request: str | None = None
    response: str | None = None

    @property
    def full_name(self):
        return f"{self.service}/{self.method}"


@dataclass(frozen=True)
class GrpcHandler:
    """A declaration that serves one rpc, and the registration that says so."""

    file: str
    line: int
    handler_id: str
    service: str  # simple service name as written
    method: str  # rpc name as written by the server
    rule: str


@dataclass(frozen=True)
class GrpcCall:
    """A call of an rpc on a stub, as written."""

    id: str
    file: str
    line: int
    column: int
    caller_id: str | None
    service: str  # simple service name of the stub
    method: str  # method name as written
    test_source: bool = False  # made from a test source file
    rule: str = "service-contracts.grpc-stub-call"


def lower_camel(name):
    return name[:1].lower() + name[1:]


class ProtoIndex:
    """Proto services by simple name, and their rpcs."""

    def __init__(self, methods):
        self.methods = {}
        for method in sorted(methods, key=lambda m: (m.file, m.line)):
            self.methods.setdefault((method.service, method.method), []).append(method)
        self.full = {service for service, _ in self.methods}
        self.by_simple = {}
        for service, _ in self.methods:
            self.by_simple.setdefault(service.rpartition(".")[2], set()).add(service)

    def service(self, simple):
        """(full name, None) or (None, reason); a full name stands for
        itself."""
        if "." in simple:
            if simple in self.full:
                return simple, None
            return None, "no_proto_service"
        found = self.by_simple.get(simple)
        if not found:
            return None, "no_proto_service"
        if len(found) > 1:
            return None, "several_proto_packages"
        return next(iter(found)), None

    def method(self, service, written):
        """The rpc name a written method name denotes, or None.

        Go and Python stubs and servers use the rpc name; Java and
        JavaScript use it with a lowercase first letter.
        """
        names = {m for s, m in self.methods if s == service}
        if written in names:
            return written
        matches = [m for m in names if lower_camel(m) == written]
        return matches[0] if len(matches) == 1 else None


# --- language tables -------------------------------------------------------

_CALL = {
    "go": ("call_expression", "function", "selector_expression", "operand", "field"),
    "python": ("call", "function", "attribute", "object", "attribute"),
    "java": ("method_invocation", None, None, "object", "name"),
    "javascript": (
        "call_expression",
        "function",
        "member_expression",
        "object",
        "property",
    ),
    "typescript": (
        "call_expression",
        "function",
        "member_expression",
        "object",
        "property",
    ),
}
_LAST_NAME_TYPES = {
    "identifier",
    "field_identifier",
    "property_identifier",
}


def _text(node, content):
    return content[node.start_byte : node.end_byte].decode("utf-8")


def _method_call(node, language, content):
    """(receiver node, method name) of a method call node, or None."""
    call_type, function_field, member_type, object_field, name_field = _CALL[language]
    if node.type != call_type:
        return None
    if language == "java":
        receiver = node.child_by_field_name(object_field)
        name = node.child_by_field_name(name_field)
    else:
        function = node.child_by_field_name(function_field)
        if function is None or function.type != member_type:
            return None
        receiver = function.child_by_field_name(object_field)
        name = function.child_by_field_name(name_field)
    if receiver is None or name is None:
        return None
    return receiver, _text(name, content)


def _name_node(node, language):
    """The method name node of a method call node."""
    _, function_field, _, _, name_field = _CALL[language]
    if language == "java":
        return node.child_by_field_name(name_field)
    function = node.child_by_field_name(function_field)
    return None if function is None else function.child_by_field_name(name_field)


def _callee_name(node, language, content):
    """The last name of a plain or member call's callee (``pb.NewXClient``)."""
    call_type = _CALL[language][0]
    if node.type != call_type:
        return None
    if language == "java":
        name = node.child_by_field_name("name")
        return None if name is None else _text(name, content)
    function = node.child_by_field_name("function")
    if function is None:
        return None
    if function.type == "identifier":
        return _text(function, content)
    found = _method_call(node, language, content)
    return None if found is None else found[1]


# grpc-tools' ``x_grpc_pb`` and protoc-gen-grpc-web's ``x_grpc_web_pb``
# (commonjs) or ``XServiceClientPb`` (typescript) client modules.
_GRPC_PB = re.compile(r"(?:_grpc_pb|_grpc_web_pb|ServiceClientPb)(?:\.[cm]?[jt]s)?$")


def generated_js_names(root, content):
    """(modules, members) of a JavaScript file: the names bound to a whole
    grpc-tools ``*_grpc_pb`` module (require, default or namespace import),
    and {local name: export} of the names imported from one."""
    modules, members = set(), {}
    for name, source in _js_modules(root, content).items():
        if source is None:
            continue
        if _GRPC_PB.search(source):
            modules.add(name)
            continue
        module, _, export = source.rpartition(".")
        if module and _GRPC_PB.search(module):
            members[name] = export
    return modules, members


def _generated_export(node, content, generated, suffix):
    """``X`` when ``node`` is ``m.X<suffix>`` for a ``*_grpc_pb`` module ``m``,
    or a name imported as ``X<suffix>`` from one; else None."""
    if generated is None:
        return None
    modules, members = generated
    if node.type == "member_expression":
        owner = node.child_by_field_name("object")
        if owner is None or owner.type != "identifier":
            return None
        if _text(owner, content) not in modules:
            return None
        export = _text(node.child_by_field_name("property"), content)
    elif node.type == "identifier":
        export = members.get(_text(node, content))
    else:
        return None
    if suffix == "Client" and export and export.endswith("PromiseClient"):
        # protoc-gen-grpc-web also declares XPromiseClient.
        suffix = "PromiseClient"
    if export and export.endswith(suffix) and len(export) > len(suffix):
        return export[: -len(suffix)]
    return None


def _stub_service(node, language, content, generated=None):
    """The simple service name if ``node`` constructs a stub, else None.

    ``generated`` is the file's ``generated_js_names``: a grpc-tools client
    ``new m.XClient(...)`` names service X.
    """
    if language in ("javascript", "typescript"):
        if node.type != "new_expression":
            return None
        constructor = node.child_by_field_name("constructor")
        if constructor is None:
            return None
        static = _generated_export(constructor, content, generated, "Client")
        if static is not None:
            return static
        if constructor.type != "member_expression":
            return None
        return _text(constructor.child_by_field_name("property"), content)
    name = _callee_name(node, language, content)
    if name is None:
        return None
    if language == "go":
        match = re.fullmatch(r"New(\w+)Client", name)
    elif language == "python":
        match = re.fullmatch(r"(\w+)Stub", name)
    else:  # java: XGrpc.newStub / newBlockingStub / newFutureStub
        target = node.child_by_field_name("object")
        if (
            name not in ("newStub", "newBlockingStub", "newFutureStub")
            or target is None
        ):
            return None
        match = re.fullmatch(r"(?:.*\.)?(\w+)Grpc", _text(target, content))
    return match.group(1) if match else None


def _last_name(node, content):
    """The last name of an identifier or member access (``fe.cartClient``)."""
    if node.type in _LAST_NAME_TYPES:
        return _text(node, content)
    for field in ("field", "attribute", "property", "name"):
        child = node.child_by_field_name(field)
        if child is not None and child.type in _LAST_NAME_TYPES:
            return _text(child, content)
    return None


def _bindings(root, language, content):
    """(name, value node) pairs of assignments and declarations in a file."""
    pairs = []
    stack = [root]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        kind = node.type
        if kind in ("short_var_declaration", "assignment_statement"):  # go
            left = node.child_by_field_name("left").named_children
            right = node.child_by_field_name("right").named_children
            if len(left) == len(right):
                pairs.extend(zip(left, right))
        elif kind == "var_spec":
            names = node.children_by_field_name("name")
            value = node.child_by_field_name("value")
            if value is not None and len(names) == len(value.named_children):
                pairs.extend(zip(names, value.named_children))
        elif kind in ("assignment", "assignment_expression"):  # python, java, js
            left, right = (
                node.child_by_field_name("left"),
                node.child_by_field_name("right"),
            )
            if left is not None and right is not None:
                pairs.append((left, right))
        elif kind == "variable_declarator":  # java, js
            name, value = (
                node.child_by_field_name("name"),
                node.child_by_field_name("value"),
            )
            if name is not None and value is not None:
                pairs.append((name, value))
    return [
        (name, value)
        for target, value in pairs
        if (name := _last_name(target, content)) is not None
    ]


def _unwrap(node):
    """Go's ``&T{}``; parentheses."""
    while node.type in ("unary_expression", "parenthesized_expression") and (
        node.named_children
    ):
        node = node.named_children[-1]
    return node


def _enclosing(definitions, file):
    spans = sorted(
        (
            ((d.line, d.column), (d.end_line, d.end_column), d.id)
            for d in in_file(definitions, file)
        ),
        reverse=True,
    )

    def find(node):
        start = (node.start_point.row + 1, node.start_point.column)
        end = (node.end_point.row + 1, node.end_point.column)
        return next((i for s, e, i in spans if s <= start and end <= e), None)

    return find


def extract_calls(
    tree, content, repository_id, file, language, definitions, services=None
):
    """Stub calls of one file.

    Go, Python and Java stubs are named by their generated factories. A
    JavaScript stub is any ``new x.S(...)``, so there ``S`` must also be one
    of ``services`` (simple proto service names) when given.
    """
    root = tree.root_node
    generated = (
        generated_js_names(root, content)
        if language in ("javascript", "typescript")
        else None
    )

    def stub(node):
        service = _stub_service(_unwrap(node), language, content, generated)
        if (
            service is not None
            and services is not None
            and language in ("javascript", "typescript")
            and service not in services
        ):
            return None
        return service

    bound = {}
    for name, value in _bindings(root, language, content):
        bound.setdefault(name, set()).add(stub(value))
    # A name bound to stubs of one service only, and to nothing else.
    stubs = {
        name: next(iter(services))
        for name, services in bound.items()
        if len(services) == 1 and None not in services
    }
    find = _enclosing(definitions, file)
    calls, ordinals = [], {}
    stack = [root]
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.named_children))
        found = _method_call(node, language, content)
        if found is None:
            continue
        receiver, method = found
        # A chained call (``NewXClient(c).\n Method(...)``) is placed at the
        # method's name.
        at = _name_node(node, language) or node
        service = stub(receiver)
        if service is None:
            name = _last_name(receiver, content)
            service = stubs.get(name) if name is not None else None
        if service is None:
            continue
        key = f"{service}.{method}"
        ordinal = ordinals.get(key, 0)
        ordinals[key] = ordinal + 1
        calls.append(
            GrpcCall(
                id=identifier(repository_id, file, key, "GrpcCall", ordinal),
                file=file,
                line=at.start_point.row + 1,
                column=at.start_point.column,
                caller_id=find(node),
                service=service,
                method=method,
            )
        )
    return calls


# Grpc.Tools nests the client class XClient in the static class X.
_CSHARP_CLIENT = re.compile(r"(?:.*\.)?(\w+)\.\1Client")
_CSHARP_TYPES = {
    "class_declaration",
    "struct_declaration",
    "record_declaration",
    "interface_declaration",
}
_CSHARP_SCOPES = _CSHARP_TYPES | {
    "compilation_unit",
    "method_declaration",
    "constructor_declaration",
    "local_function_statement",
    "lambda_expression",
    "anonymous_method_expression",
    "accessor_declaration",
    "operator_declaration",
}


def _csharp_aliases(root, content):
    """{alias: target} of a C# file's ``using A = X.Y;`` directives."""
    aliases = {}
    for node in _csharp_walk(root):
        if node.type != "using_directive":
            continue
        alias = node.child_by_field_name("name")
        targets = [c for c in node.named_children if c != alias]
        if alias is not None and len(targets) == 1:
            aliases[_text(alias, content)] = _text(targets[0], content)
    return aliases


def _csharp_walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.named_children))


def extract_csharp_calls(tree, content, repository_id, file, definitions):
    """Stub calls of one C# file.

    A stub is a value of a generated client type ``X.XClient`` (written
    out, or through a ``using`` alias): ``new X.XClient(...)``, a
    parameter, field, property or local declared with that type (``var``
    takes the type of a ``new``), or a call to a method of the file that
    returns it. A name is looked up in the innermost enclosing member,
    function or type that declares it (``this.x`` in types only); a name
    declared there with any other type, or with clients of two services,
    is not a stub, and neither is a method name declared with two return
    types. Each ``stub.M(...)`` is a call
    of ``M``; ``MAsync`` denotes rpc ``M`` when the proto has no
    ``MAsync`` (see ``resolve_call``).
    """
    root = tree.root_node
    aliases = _csharp_aliases(root, content)

    def service_of(type_node):
        if type_node is None:
            return None
        written = re.sub(r"\s+", "", _text(type_node, content))
        written = aliases.get(written, written).removeprefix("global::")
        match = _CSHARP_CLIENT.fullmatch(written)
        return match.group(1) if match else None

    def created(node):
        while node is not None and node.type == "parenthesized_expression":
            node = node.named_children[0] if node.named_children else None
        if node is not None and node.type == "object_creation_expression":
            return service_of(node.child_by_field_name("type"))
        return None

    def scope(node):
        """The innermost member, function or type that encloses ``node``."""
        node = node.parent
        while node is not None and node.type not in _CSHARP_SCOPES:
            node = node.parent
        return node

    def span(node):
        return None if node is None else (node.start_byte, node.end_byte, node.type)

    def declare(where, name, service):
        declared.setdefault((span(scope(where)), _text(name, content)), set()).add(
            service
        )

    declared, returns = {}, {}
    for node in _csharp_walk(root):
        if node.type in ("parameter", "property_declaration"):
            name = node.child_by_field_name("name")
            if name is not None:
                declare(node, name, service_of(node.child_by_field_name("type")))
        elif node.type == "variable_declaration":
            type_node = node.child_by_field_name("type")
            implicit = type_node is not None and type_node.type == "implicit_type"
            for declarator in node.named_children:
                if declarator.type != "variable_declarator":
                    continue
                name = declarator.child_by_field_name("name")
                if name is None:
                    continue
                if implicit:
                    values = [c for c in declarator.named_children if c != name]
                    service = created(values[-1]) if values else None
                else:
                    service = service_of(type_node)
                declare(node, name, service)
        elif node.type in ("method_declaration", "local_function_statement"):
            name = node.child_by_field_name("name")
            if name is not None:
                returns.setdefault(_text(name, content), set()).add(
                    service_of(node.child_by_field_name("returns"))
                )

    def one(services):
        if services is None or len(services) != 1 or None in services:
            return None
        return next(iter(services))

    def lookup(at, name, members_only):
        """The service of the innermost declaration of ``name`` seen from
        ``at``, or None; ``this.name`` skips locals and parameters."""
        where = scope(at)
        while where is not None:
            if not members_only or where.type in _CSHARP_TYPES:
                found = declared.get((span(where), name))
                if found is not None:
                    return one(found)
            where = scope(where)
        return one(declared.get((None, name)))

    def own(node):
        """(identifier, written with this.) of ``x`` or ``this.x``, else None."""
        members_only = False
        if node is not None and node.type == "member_access_expression":
            if not _text(node, content).startswith("this."):
                return None
            node, members_only = node.child_by_field_name("name"), True
        if node is not None and node.type == "identifier":
            return _text(node, content), members_only
        return None

    def stub(receiver):
        service = created(receiver)
        if service is not None:
            return service
        if receiver.type == "invocation_expression":
            found = own(receiver.child_by_field_name("function"))
            return one(returns.get(found[0])) if found is not None else None
        found = own(receiver)
        return lookup(receiver, *found) if found is not None else None

    find = _enclosing(definitions, file)
    calls, ordinals = [], {}
    for node in _csharp_walk(root):
        if node.type != "invocation_expression":
            continue
        function = node.child_by_field_name("function")
        if function is None or function.type != "member_access_expression":
            continue
        receiver = function.child_by_field_name("expression")
        name = function.child_by_field_name("name")
        if receiver is None or name is None or name.type != "identifier":
            continue
        service = stub(receiver)
        if service is None:
            continue
        method = _text(name, content)
        key = f"{service}.{method}"
        ordinal = ordinals.get(key, 0)
        ordinals[key] = ordinal + 1
        calls.append(
            GrpcCall(
                id=identifier(repository_id, file, key, "GrpcCall", ordinal),
                file=file,
                line=name.start_point.row + 1,
                column=name.start_point.column,
                caller_id=find(node),
                service=service,
                method=method,
            )
        )
    return calls


GO_REGISTER = "service-contracts.grpc-go-register"
GO_REGISTER_CONSTRUCTOR = "service-contracts.grpc-go-register-constructor"
GO_REGISTER_TYPED = "service-contracts.grpc-go-register-typed"
GO_CONNECT_HANDLER = "service-contracts.connect-go-handler"
GO_SERVER_IMPLEMENTER = "service-contracts.grpc-go-server-implementer"
# A value passed to a generated function's parameter of an interface that
# generated code dispatches wire methods to (go_facts.GoServer, protocol
# "generated"), whatever the generator names its functions.
GO_GENERATED_REGISTRATION = "service-contracts.grpc-go-generated-registration"
CONNECT_TS_IMPL = "service-contracts.grpc-ts-service-impl"
GRPC_JS_SERVER = "service-contracts.grpc-js-server-interface"
NEST_METHOD = "service-contracts.grpc-nest-method"  # connect_clients.NEST_METHOD
NEST_CONTROLLER = "service-contracts.grpc-nest-controller-methods"
PYTHON_SERVICER = "service-contracts.grpc-python-servicer"
JAVA_IMPL_BASE = "service-contracts.grpc-java-impl-base"
CSHARP_SERVICE_BASE = "service-contracts.grpc-csharp-service-base"
NODE_ADD_SERVICE = "service-contracts.grpc-node-add-service"
NODE_STATIC_ADD_SERVICE = "service-contracts.grpc-node-static-add-service"
STUB_CALL = "service-contracts.grpc-stub-call"


def go_constructors(tree, content):
    """{function: T} of the top-level functions of a Go file whose only
    result is ``T`` or ``*T`` for a type ``T`` of the package."""
    found = {}
    for node in tree.root_node.named_children:
        if node.type != "function_declaration":
            continue
        result = node.child_by_field_name("result")
        if result is not None and result.type == "pointer_type":
            result = result.named_children[-1] if result.named_children else None
        if result is not None and result.type == "type_identifier":
            found[_text(node.child_by_field_name("name"), content)] = _text(
                result, content
            )
    return found


def go_struct_types(tree, content):
    """Names of the struct types a Go file declares at the top level."""
    names = set()
    for node in tree.root_node.named_children:
        if node.type != "type_declaration":
            continue
        for spec in node.named_children:
            value = spec.child_by_field_name("type")
            if spec.type == "type_spec" and value is not None:
                if value.type == "struct_type":
                    names.add(_text(spec.child_by_field_name("name"), content))
    return names


def _go_declared_type(node, name, content):
    """The local type a Go function declares ``name`` with, as its receiver
    or a parameter (``func (s *Server) Register(...)``), when the type is a
    plain or pointer type name; else None."""
    function = node.parent
    while function is not None and function.type not in (
        "function_declaration",
        "method_declaration",
        "func_literal",
    ):
        function = function.parent
    if function is None:
        return None
    lists = [function.child_by_field_name("parameters")]
    if function.type == "method_declaration":
        lists.insert(0, function.child_by_field_name("receiver"))
    for parameters in lists:
        if parameters is None:
            continue
        for parameter in parameters.named_children:
            if parameter.type != "parameter_declaration":
                continue
            names = [
                _text(c, content) for c in parameter.children_by_field_name("name")
            ]
            if name not in names:
                continue
            kind = parameter.child_by_field_name("type")
            if kind is not None and kind.type == "pointer_type":
                kind = kind.named_children[0] if kind.named_children else None
            if kind is not None and kind.type == "type_identifier":
                return _text(kind, content)
            return None
    return None


def _go_connect_packages(root, content):
    """{name: import path} of the protoc-gen-connect-go packages a Go file
    imports: the generator names each package for its proto package with
    a ``connect`` suffix (``.../session/v2/sessionconnect``)."""
    names = {}
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type != "import_spec":
            stack.extend(node.named_children)
            continue
        path = node.child_by_field_name("path")
        if path is None:
            continue
        imported = _text(path, content).strip('"`')
        last = imported.rpartition("/")[2]
        alias = node.child_by_field_name("name")
        name = _text(alias, content) if alias is not None else last
        if last.endswith("connect") and name not in ("_", "."):
            names[name] = imported
    return names


def _service_of_package(index, simple, generated):
    """The service named ``simple`` whose .proto file sits in the
    directory the generated Go package's own directory ends as (the
    connect package ``.../session/v2/sessionconnect`` belongs to the
    package ``.../session/v2``): the one with the longest such match,
    when several proto packages declare the name; None otherwise."""
    found = sorted(index.by_simple.get(simple, ()))
    if generated is None or len(found) < 2:
        return None
    parts = generated.split("/")[:-1]

    def shared(service):
        method = next(
            m for (s, _), ms in index.methods.items() if s == service for m in ms
        )
        directory = method.file.split("/")[:-1]
        count = 0
        while (
            count < min(len(parts), len(directory))
            and parts[-1 - count] == directory[-1 - count]
        ):
            count += 1
        return count

    scored = sorted(((shared(s), s) for s in found), reverse=True)
    if scored[0][0] == 0 or scored[0][0] == scored[1][0]:
        return None
    return scored[0][1]


def go_registrations(tree, content, constructors=None):
    """(service, implementation type, rule, line, generated package) of
    ``pb.RegisterXServer(s, impl)`` and ``xconnect.NewXHandler(impl)`` (the
    import path of ``xconnect``; None for the former).

    ``constructors`` maps the functions of the package to the type they
    return (None when several files declare the name), so that
    ``RegisterXServer(s, newServer())`` names ``newServer``'s type.
    """
    constructors = constructors or {}
    root = tree.root_node
    values = {}
    for name, value in _bindings(root, "go", content):
        values.setdefault(name, []).append(_unwrap(value))
    generated = _go_connect_packages(root, content)
    found = []
    stack = [root]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        name = _callee_name(node, "go", content)
        match = re.fullmatch(r"Register(\w+)Server", name or "")
        position, package = 1, None
        if not match:
            # protoc-gen-connect-go's xconnect.NewXHandler(impl, opts...),
            # read here where the type checker could not (the generated
            # package is built, not committed).
            match = re.fullmatch(r"New(\w+)Handler", name or "")
            function = node.child_by_field_name("function")
            if (
                not match
                or function is None
                or function.type != "selector_expression"
                or _text(function.child_by_field_name("operand"), content)
                not in generated
            ):
                continue
            position = 0
            package = generated[_text(function.child_by_field_name("operand"), content)]
        arguments = node.child_by_field_name("arguments").named_children
        if len(arguments) != 2 if position else not arguments:
            continue
        implementation = _unwrap(arguments[position])
        declared = None
        if implementation.type == "identifier":
            name = _text(implementation, content)
            assigned = values.get(name, [])
            declared = _go_declared_type(node, name, content) if not assigned else None
            implementation = assigned[0] if len(assigned) == 1 else None
        type_name, rule = None, GO_REGISTER if position else GO_CONNECT_HANDLER
        if declared is not None:
            type_name = declared
        if implementation is not None and implementation.type == "composite_literal":
            type_name = _text(implementation.child_by_field_name("type"), content)
        elif implementation is not None and implementation.type == "call_expression":
            function = implementation.child_by_field_name("function")
            called = _text(function, content)
            if called == "new":
                args = implementation.child_by_field_name("arguments").named_children
                type_name = _text(args[0], content) if len(args) == 1 else None
            elif function.type == "identifier" and called in constructors:
                type_name, rule = constructors[called], GO_REGISTER_CONSTRUCTOR
        found.append(
            (match.group(1), type_name, rule, node.start_point.row + 1, package)
        )
    return found


# The functions protoc-gen-go-http (Kratos) and grpc-gateway generate to
# serve a service's google.api.http routes on an HTTP server.
_GO_HTTP_REGISTER = re.compile(
    r"Register(\w+?)(?:HTTPServer|Handler(?:FromEndpoint|Server|Client)?)"
)


def go_http_registrations(tree, content):
    """Simple names of the services whose generated HTTP handlers a Go file
    registers (``v1.RegisterXHTTPServer(srv, s)``,
    ``gw.RegisterXHandlerFromEndpoint(ctx, mux, addr, opts)``)."""
    found = set()
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        match = _GO_HTTP_REGISTER.fullmatch(_callee_name(node, "go", content) or "")
        if match:
            found.add(match.group(1))
    return found


def class_bases(tree, content, language):
    """{class name: (class node, [base names as written])} of a file."""
    classes = {}
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        if language == "python" and node.type == "class_definition":
            bases = node.child_by_field_name("superclasses")
            written = (
                []
                if bases is None
                else [
                    _text(b, content)
                    for b in bases.named_children
                    if b.type in ("identifier", "attribute")
                ]
            )
        elif language == "java" and node.type == "class_declaration":
            superclass = node.child_by_field_name("superclass")
            written = (
                []
                if superclass is None
                else [_text(c, content) for c in superclass.named_children]
            )
        elif language == "csharp" and node.type == "class_declaration":
            bases = next(
                (c for c in node.named_children if c.type == "base_list"), None
            )
            written = (
                []
                if bases is None
                else [
                    _text(b, content).replace(" ", "")
                    for b in bases.named_children
                    if b.type in ("identifier", "qualified_name")
                ]
            )
        else:
            continue
        name = _text(node.child_by_field_name("name"), content)
        classes.setdefault(name, []).append((node, written))
    return {n: v[0] for n, v in classes.items() if len(v) == 1}


def node_add_service(tree, content, language):
    """(service, rpc key, handler symbol, rule, line) of
    ``x.addService(S.service, {...})``, or of ``x.addService(m.SService,
    {...})`` for a grpc-tools ``*_grpc_pb`` module ``m``."""
    generated = generated_js_names(tree.root_node, content)
    found = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        call = _method_call(node, language, content)
        if call is None or call[1] != "addService":
            continue
        arguments = node.child_by_field_name("arguments").named_children
        if len(arguments) != 2 or arguments[1].type != "object":
            continue
        service_node = arguments[0]
        service = _generated_export(service_node, content, generated, "Service")
        rule = NODE_STATIC_ADD_SERVICE
        if service is None:
            rule = NODE_ADD_SERVICE
            if (
                service_node.type != "member_expression"
                or _text(service_node.child_by_field_name("property"), content)
                != "service"
            ):
                continue
            owner = service_node.child_by_field_name("object")
            service = _last_name(owner, content)
        if service is None:
            continue
        for entry in arguments[1].named_children:
            if entry.type == "shorthand_property_identifier":
                key = symbol = _text(entry, content)
            elif entry.type == "pair":
                key_node = entry.child_by_field_name("key")
                key = _text(key_node, content).strip("'\"")
                value = entry.child_by_field_name("value")
                # H.C.bind(this) names H.C.
                if value.type == "call_expression":
                    call_value = _method_call(value, language, content)
                    if call_value is not None and call_value[1] == "bind":
                        value = call_value[0]
                if value.type == "identifier":
                    symbol = _text(value, content)
                elif value.type == "member_expression":
                    symbol = _text(value, content)
                    symbol = None if symbol.startswith("this.") else symbol
                else:
                    symbol = None  # an inline function has no declaration
            else:
                continue
            found.append((service, key, symbol, rule, entry.start_point.row + 1))
    return found


# --- servers ----------------------------------------------------------------


def _class_definition(definitions, file, node):
    """The Class definition a class node declares, or None."""
    line = node.start_point.row + 1
    found = [
        d for d in in_file(definitions, file) if d.kind == "Class" and d.line == line
    ]
    return found[0] if len(found) == 1 else None


def _servicer_families(classes, pattern):
    """{class name: service} of classes whose base matches ``pattern``, and of
    their subclasses in the same file named by a bare base name."""
    families = {}
    for name, (_, bases) in classes.items():
        services = {
            m.group(1) for b in bases if (m := re.fullmatch(pattern, b)) is not None
        }
        if len(services) == 1:
            families[name] = next(iter(services))
    changed = True
    while changed:
        changed = False
        for name, (_, bases) in classes.items():
            if name in families:
                continue
            inherited = {families[b] for b in bases if b in families}
            if len(inherited) == 1:
                families[name] = next(iter(inherited))
                changed = True
    return families


def server_handlers(
    tree, content, file, language, definitions, index, constructors=None
):
    """(handlers, unread) of one file.

    Handlers name the fully qualified service and the rpc; unread are
    (line, reason) of servers seen but not tied to a proto method.
    ``constructors`` are Go's, by package directory (see go_constructors).
    """
    handlers, unread = [], []

    def rpcs(simple, line):
        service, reason = index.service(simple)
        if service is None:
            unread.append((line, reason))
            return None, []
        return service, sorted({m for s, m in index.methods if s == service})

    if language == "go":
        directory = file.rpartition("/")[0]
        local = [
            d
            for d in in_directory(definitions, directory)
            if d.kind == "Method" and not is_test(d.file)
        ]
        package = (constructors or {}).get(directory, {})
        for simple, type_name, rule, line, generated in go_registrations(
            tree, content, package
        ):
            if type_name is None:
                unread.append((line, "implementation_not_read"))
                continue
            service = _service_of_package(index, simple, generated)
            if service is not None:
                names = sorted({m for s, m in index.methods if s == service})
            else:
                service, names = rpcs(simple, line)
            for rpc in names:
                found = [d for d in local if d.symbol == f"{type_name}.{rpc}"]
                if len(found) == 1:
                    handlers.append(
                        GrpcHandler(
                            found[0].file,
                            found[0].line,
                            found[0].id,
                            service,
                            rpc,
                            rule,
                        )
                    )
    elif language in ("python", "java", "csharp"):
        classes = class_bases(tree, content, language)
        if language == "python":
            families = _servicer_families(classes, r"(?:.*\.)?(\w+)Servicer")
            spelled, rule = str, PYTHON_SERVICER
        elif language == "csharp":
            # Grpc.Tools nests the base class XBase in the static class X.
            families = _servicer_families(classes, r"(?:.*\.)?(\w+)\.\1Base")
            spelled, rule = str, CSHARP_SERVICE_BASE
        else:
            families = _servicer_families(classes, r"(?:.*\.)?(\w+)ImplBase")
            spelled, rule = lower_camel, JAVA_IMPL_BASE
        own = [d for d in in_file(definitions, file) if d.kind == "Method"]
        for name, simple in sorted(families.items()):
            node = classes[name][0]
            owner = _class_definition(definitions, file, node)
            if owner is None:
                continue
            service, names = rpcs(simple, node.start_point.row + 1)
            for rpc in names:
                symbol = f"{owner.symbol}.{spelled(rpc)}"
                handlers.extend(
                    GrpcHandler(d.file, d.line, d.id, service, rpc, rule)
                    for d in own
                    if d.symbol == symbol
                )
    elif language in ("javascript", "typescript"):
        own = in_file(definitions, file)
        for simple, key, symbol, rule, line in node_add_service(
            tree, content, language
        ):
            service, _ = rpcs(simple, line)
            if service is None:
                continue
            rpc = index.method(service, key)
            if rpc is None:
                unread.append((line, "no_proto_method"))
                continue
            found = [d for d in own if symbol is not None and d.symbol == symbol]
            if len(found) != 1:
                unread.append((line, "handler_not_declared"))
                continue
            handlers.append(
                GrpcHandler(
                    found[0].file,
                    found[0].line,
                    found[0].id,
                    service,
                    rpc,
                    rule,
                )
            )
    return handlers, unread


# --- the whole repository ----------------------------------------------------


@dataclass(frozen=True)
class CallResolution:
    """What one stub call denotes: a proto method, or why none."""

    call_id: str
    status: str  # linked | unresolved
    reason: str | None = None
    service: str | None = None  # fully qualified
    method: str | None = None


@dataclass
class GrpcFacts:
    proto_files: dict  # path -> sha256
    index: ProtoIndex
    handlers: list
    calls: list
    resolutions: list
    unread: list  # (file, line, kind, reason)
    # path -> "protoc" (compiled) | "not_compiled" (protoc rejected it)
    proto_readers: dict = dataclasses.field(default_factory=dict)
    # protoc.HttpBinding of the rpcs' google.api.http options
    http_bindings: list = dataclasses.field(default_factory=list)
    # simple service name -> Go files that register its generated HTTP
    # handlers (go_http_registrations)
    http_servers: dict = dataclasses.field(default_factory=dict)
    # protoc.ProtoMessage | protoc.ProtoEnum of the compiled files
    proto_types: list = dataclasses.field(default_factory=list)


_SKIPPED_DIRECTORIES = {".git", ".venv", "node_modules", "__pycache__", "vendor"}
_SUFFIXES = {
    "go": ".go",
    "python": ".py",
    "java": ".java",
    "csharp": ".cs",
    "javascript": ".js",
    "typescript": ".ts",
}


# The languages whose servers and stub calls are read.
SERVER_LANGUAGES = tuple(_SUFFIXES)
CALL_LANGUAGES = tuple(sorted({*_CALL, "csharp"}))


def proto_files(root, include=("*",), exclude=()):
    """Relative paths of the .proto files under ``root``, sorted."""
    found = []
    for directory, dirs, files in os.walk(root):
        dirs[:] = sorted(
            d for d in dirs if d not in _SKIPPED_DIRECTORIES and not d.startswith(".")
        )
        for name in files:
            if not name.endswith(".proto"):
                continue
            relative = (Path(directory) / name).relative_to(root).as_posix()
            if matches_any(relative, include) and not matches_any(relative, exclude):
                found.append(relative)
    return sorted(found)


def is_generated(path):
    return path.endswith(GENERATED_SUFFIXES)


def is_test(path):
    """A Go or Python test file (test source sets are skipped by the tool)."""
    name = path.rpartition("/")[2]
    return name.endswith("_test.go") or (
        name.startswith("test_") and name.endswith(".py")
    )


def resolve_call(call, index):
    service, reason = index.service(call.service)
    if service is None:
        return CallResolution(call.id, "unresolved", reason)
    method = index.method(service, call.method)
    if method is None and call.file.endswith(".cs") and call.method.endswith("Async"):
        # Grpc.Tools gives rpc M a blocking M and an asynchronous MAsync.
        method = index.method(service, call.method.removesuffix("Async"))
    if method is None:
        return CallResolution(call.id, "unresolved", "no_proto_method", service)
    return CallResolution(call.id, "linked", None, service, method)


def typed_handlers(servers, definitions, index):
    """(handlers, unread, sites) of the gRPC and Connect registrations the
    Go type checker read (go_facts.GoServer): each rpc of the service is
    served by the method of the registered value's type named as it,
    wherever the module declares it. ``sites`` are the (file, line) of the
    registrations, which the syntax reading leaves to these."""
    methods = {
        (d.file, d.line): d
        for d in definitions
        if d.kind == "Method" and d.file.endswith(".go")
    }
    handlers, unread, sites = set(), [], set()
    # A package checked in two runs gives the same registration twice.
    for server in dict.fromkeys(servers):
        if is_test(server.file) or is_generated(server.file):
            continue
        sites.add((server.file, server.line))
        if server.type is None and not server.methods:
            unread.append(
                (server.file, server.line, "server", "implementation_interface")
            )
            continue
        service, reason = index.service(server.service)
        if service is None:
            unread.append((server.file, server.line, "server", reason))
            continue
        declared = {}
        for name, file, line in server.methods:
            declared.setdefault(name, []).append((file, line))
        if server.type is None:
            rule = GO_SERVER_IMPLEMENTER
        elif server.protocol == "generated":
            rule = GO_GENERATED_REGISTRATION
        elif server.protocol == "connect":
            rule = GO_CONNECT_HANDLER
        else:
            rule = GO_REGISTER_TYPED
        for rpc in sorted({m for s, m in index.methods if s == service}):
            for at in declared.get(rpc, ()):
                found = methods.get(at)
                if found is not None and not is_test(found.file):
                    handlers.add(
                        GrpcHandler(
                            found.file, found.line, found.id, service, rpc, rule
                        )
                    )
    # A handler serves once: under a generator's own registration rule,
    # else under the generated-registration rule, else as an implementer.
    for weaker in (GO_GENERATED_REGISTRATION, GO_SERVER_IMPLEMENTER):
        stronger = {
            (h.handler_id, h.service, h.method)
            for h in handlers
            if h.rule not in (weaker, GO_SERVER_IMPLEMENTER)
        }
        handlers = {
            h
            for h in handlers
            if h.rule != weaker or (h.handler_id, h.service, h.method) not in stronger
        }
    return handlers, unread, sites


def script_resolver(root, files):
    """(file, module) -> the repository script an import names: a relative
    path, a tsconfig ``paths`` alias or a workspace package."""
    from deepthought.analysis.tools.data_contracts.tables import (
        read_package_entries,
        read_tsconfig_out,
        read_tsconfig_paths,
        resolve_script_alias,
        resolve_script_module,
        resolve_workspace_module,
        workspace_links,
    )

    packages, outputs, aliases, manifests = [], {}, {}, []
    for directory, dirs, names in os.walk(root):
        dirs[:] = sorted(
            d for d in dirs if d not in _SKIPPED_DIRECTORIES and not d.startswith(".")
        )
        for name in sorted(names):
            if name != "package.json" and not re.fullmatch(
                r"tsconfig(?:\.[\w-]+)*\.json", name
            ):
                continue
            path = (Path(directory) / name).relative_to(root).as_posix()
            content = (Path(directory) / name).read_bytes()
            if name == "package.json":
                manifests.append((path, content))
                found = read_package_entries(path, content)
                if found is not None:
                    packages.append(found)
                continue
            found = read_tsconfig_out(path, content)
            if found is not None:
                outputs.setdefault(path.rpartition("/")[0], []).append(found)
            found = read_tsconfig_paths(path, content)
            if found is not None:
                aliases[path.rpartition("/")[0]] = found
    linked = workspace_links(manifests)
    cache = {}
    unbuilt = []

    def unbuilt_entry(module):
        # A workspace package whose entry points at a build output that
        # was never built (a bundle under dist/): the entry's one source
        # module (``js_dependencies.unbuilt_entries``).
        if not unbuilt:
            from deepthought.analysis.adapters.languages.typescript.dependencies import (
                unbuilt_entries,
            )

            found = {}
            for name, source in unbuilt_entries(root).items():
                try:
                    found[name] = Path(source).relative_to(Path(root).resolve())
                except ValueError:
                    continue
            unbuilt.append(found)
        source = unbuilt[0].get(module)
        if source is None or source.as_posix() not in files:
            return None
        return source.as_posix()

    def resolve(file, module):
        key = (file, module)
        if key not in cache:
            cache[key] = (
                resolve_script_module(file, module, files)
                or resolve_script_alias(file, module, files, aliases)
                or resolve_workspace_module(
                    file, module, files, packages, outputs, linked
                )
                or (unbuilt_entry(module) if not module.startswith(".") else None)
            )
        return cache[key]

    return resolve


GO_TYPED_CLIENT_RULE = "service-contracts.grpc-go-typed-client-call"


def go_package_directories(root):
    """A function from a Go import path to the directory of this repository
    that holds that package (by the go.mod files under ``root``), or None
    when no module here declares it."""
    from deepthought.analysis.adapters.languages.go.facts import module_path

    modules = {}
    for go_mod in sorted(Path(root).rglob("go.mod")):
        parts = go_mod.relative_to(root).parts[:-1]
        if any(p.startswith(".") or p in ("vendor", "node_modules") for p in parts):
            continue
        try:
            path = module_path(go_mod.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
        if path and path not in modules:
            modules[path] = go_mod.parent

    def directory(import_path):
        best = max(
            (m for m in modules if import_path == m or import_path.startswith(m + "/")),
            key=len,
            default=None,
        )
        if best is None:
            return None
        found = modules[best] / import_path[len(best) :].lstrip("/")
        return found if found.is_dir() else None

    return directory


def _sends_service(directory, service, cache):
    """Whether a Go file of the package in ``directory`` holds a wire name
    of ``service`` (``"/pkg.Service/``), as the code protoc-gen-go-grpc,
    protoc-gen-connect-go and older protoc-gen-go plugins write for every
    client method does."""
    key = (directory, service)
    if key not in cache:
        needle = f'"/{service}/'.encode()
        cache[key] = any(
            needle in path.read_bytes()
            for path in sorted(directory.glob("*.go"))
            if path.is_file()
        )
    return cache[key]


def typed_clients(
    go_calls, definitions, repository_id, index, tests=frozenset(), directory=None
):
    """GrpcCalls of the Go method calls the type checker resolves to a
    generated client type (``XServiceClient``, as protoc-gen-go-grpc and
    protoc-gen-connect-go declare it) of a service the .proto files
    declare, however the client reached the caller (a struct field, a
    parameter, a constructor's result). When the package declaring the
    client type is in this repository (``directory``: import path to its
    directory, see ``go_package_directories``), it must send the service's
    wire names: a type that only shares the client's name is no client."""
    spans = defaultdict(list)
    for d in definitions:
        spans[d.file].append(((d.line, d.column), (d.end_line, d.end_column), d.id))

    def caller(file, line, column):
        around = [
            (start, ident)
            for start, end, ident in spans[file]
            if start <= (line, column) <= end
        ]
        return max(around)[1] if around else None

    calls, ordinals, sends = [], {}, {}
    for call in go_calls:
        if call.receiver is None or is_generated(call.file):
            continue
        name = call.receiver[1]
        if not name.endswith("Client"):
            continue
        service = name[: -len("Client")]
        if service not in index.by_simple:
            continue
        held = directory(call.receiver[0]) if directory is not None else None
        if held is not None:
            sending = [
                full
                for full in sorted(index.by_simple[service])
                if _sends_service(held, full, sends)
            ]
            if not sending:
                continue
            if len(sending) == 1 and len(index.by_simple[service]) > 1:
                service = sending[0]
        if is_test(call.file) and call.file not in tests:
            continue
        line = call.name_line or call.line
        column = call.name_column if call.name_column is not None else call.column
        key = f"{service}.{call.method}"
        ordinal = ordinals.get((call.file, key), 0)
        ordinals[(call.file, key)] = ordinal + 1
        calls.append(
            GrpcCall(
                id=identifier(repository_id, call.file, key, "GrpcCall", ordinal),
                file=call.file,
                line=line,
                column=column,
                caller_id=caller(call.file, call.line, call.column),
                service=service,
                method=call.method,
                test_source=call.file in tests,
                rule=GO_TYPED_CLIENT_RULE,
            )
        )
    return calls


GO_WIRE_CLIENT_RULE = "service-contracts.grpc-go-wire-stub-call"


def wire_clients(wire_calls, definitions, repository_id, index, tests=frozenset()):
    """GrpcCalls of the Go calls of a method a generated stub sends on the
    wire (go_facts.GoWireCall), one per rpc of the .proto files it may
    send: the service and rpc are the wire name's, whatever the generator
    names the stub."""
    spans = defaultdict(list)
    for d in definitions:
        spans[d.file].append(((d.line, d.column), (d.end_line, d.end_column), d.id))

    def caller(file, line, column):
        around = [
            (start, ident)
            for start, end, ident in spans[file]
            if start <= (line, column) <= end
        ]
        return max(around)[1] if around else None

    calls, ordinals = [], {}
    for call in wire_calls:
        if is_generated(call.file) or (is_test(call.file) and call.file not in tests):
            continue
        line = call.name_line or call.line
        column = call.name_column if call.name_column is not None else call.column
        for wire in sorted(set(call.wires)):
            service, _, rpc = wire.lstrip("/").partition("/")
            if (service, rpc) not in index.methods:
                continue
            key = f"{service}.{rpc}"
            ordinal = ordinals.get((call.file, key), 0)
            ordinals[(call.file, key)] = ordinal + 1
            calls.append(
                GrpcCall(
                    id=identifier(repository_id, call.file, key, "GrpcCall", ordinal),
                    file=call.file,
                    line=line,
                    column=column,
                    caller_id=caller(call.file, call.line, call.column),
                    service=service,
                    method=rpc,
                    test_source=call.file in tests,
                    rule=GO_WIRE_CLIENT_RULE,
                )
            )
    return calls


def dependency_methods(descriptors, declared):
    """ProtoMethods of the services the serialized FileDescriptorProtos
    ``descriptors`` ((package, file, bytes)) declare, other than services
    ``declared`` (the repository's own ProtoMethods) already holds. The
    first file declaring a service wins: generated code copied into
    several modules declares the same service each time."""
    from google.protobuf import descriptor_pb2
    from google.protobuf.message import DecodeError

    from .protoc import _methods

    known = {m.service for m in declared}
    found = []
    for _package, file, data in descriptors:
        descriptor = descriptor_pb2.FileDescriptorProto()
        try:
            descriptor.ParseFromString(data)
        except DecodeError:
            continue
        _, methods, _ = _methods(descriptor, file)
        services = {m.service for m in methods} - known
        found.extend(m for m in methods if m.service in services)
        known |= services
    return found


def collect(
    root,
    sources,
    definitions,
    repository_id,
    protos,
    tests=frozenset(),
    servers=(),
    go_calls=(),
    wire_calls=(),
    dependency_descriptors=(),
):
    """gRPC facts of a repository.

    ``sources`` are (path, language, content) of analyzed files whose digest
    matched; ``protos`` are the .proto paths to read. Of the ``tests`` (test
    source files among ``sources``) only stub calls are read, marked
    ``test_source``; they serve nothing and declare no constructors.
    ``servers`` are the Go registrations the type checker read
    (go_facts.GoServer); the syntax reading of Go registrations covers the
    others. ``go_calls`` are the type checker's Go method calls
    (go_facts.GoCall): those on a generated client type are stub calls
    wherever the client came from (``typed_clients``). ``wire_calls``
    are the calls of methods generated stubs send on the wire
    (go_facts.GoWireCall, ``wire_clients``), for stubs no generator name
    rule reads. ``dependency_descriptors`` are (package, file, serialized
    FileDescriptorProto) of generated code the repository imports from
    other modules (go_facts.proto_dependencies): the services they declare
    that no repository .proto file declares are served and called too.
    """
    from .protoc import read_protos

    methods, digests, texts = [], {}, {}
    for path in protos:
        data = (root / path).read_bytes()
        digests[path] = sha256(data).hexdigest()
        texts[path] = data.decode("utf-8", "replace")
    compiled = read_protos(root, list(protos), texts)
    bindings, types = [], []
    handlers, calls, unread, parsers = set(), [], [], {}
    for path in protos:
        if path not in compiled:
            # protoc rejects the file (a missing import or a syntax error):
            # what it declares is not known.
            unread.append((path, 1, "proto", "not_compiled"))
            continue
        methods.extend(compiled[path][1])
        bindings.extend(compiled[path][2])
        types.extend(compiled[path][3])
    readers = {
        path: "protoc" if path in compiled else "not_compiled" for path in protos
    }
    methods.extend(dependency_methods(dependency_descriptors, methods))
    index = ProtoIndex(methods)
    typed, typed_unread, typed_sites = typed_handlers(servers, definitions, index)
    handlers.update(typed)
    unread.extend(typed_unread)
    typed_keys = {(h.handler_id, h.service, h.method) for h in typed}
    parsed = []
    for path, language, content in sources:
        if (
            language not in _SUFFIXES
            or is_generated(path)
            or (is_test(path) and path not in tests)
        ):
            continue
        suffix = ".tsx" if path.endswith(".tsx") else _SUFFIXES[language]
        if suffix not in parsers:
            parsers[suffix] = make_parser(language, suffix)
        parsed.append((path, language, content, parsers[suffix].parse(content)))
    # Go constructors by package directory; a name that several files
    # declare (as build-tagged variants do) names no type.
    constructors, structs = {}, {}
    for path, language, content, tree in parsed:
        if language != "go" or path in tests:
            continue
        directory = path.rpartition("/")[0]
        structs.setdefault(directory, set()).update(go_struct_types(tree, content))
        package = constructors.setdefault(directory, {})
        for name, type_name in go_constructors(tree, content).items():
            package[name] = type_name if name not in package else None
    # Only a struct of the package serves; an interface's methods do not.
    for directory, package in constructors.items():
        for name, type_name in package.items():
            if type_name not in structs[directory]:
                package[name] = None
    http_servers = {}
    for path, language, content, tree in parsed:
        test = path in tests
        if language == "go" and not test:
            for name in go_http_registrations(tree, content):
                http_servers.setdefault(name, set()).add(path)
        if not test:
            found, skipped = server_handlers(
                tree, content, path, language, definitions, index, constructors
            )
            # A handler the type checker's facts give is theirs.
            handlers.update(
                h
                for h in found
                if (h.handler_id, h.service, h.method) not in typed_keys
            )
            unread.extend(
                (path, line, "server", reason)
                for line, reason in skipped
                if (path, line) not in typed_sites
            )
        if language == "csharp":
            found = extract_csharp_calls(
                tree, content, repository_id, path, definitions
            )
        elif language in _CALL:
            found = extract_calls(
                tree,
                content,
                repository_id,
                path,
                language,
                definitions,
                services=set(index.by_simple),
            )
        else:
            continue
        calls.extend(replace(c, test_source=True) if test else c for c in found)
    if go_calls:
        seen = {(c.file, c.line, c.column) for c in calls}
        for call in typed_clients(
            go_calls,
            definitions,
            repository_id,
            index,
            tests,
            directory=go_package_directories(root),
        ):
            if (call.file, call.line, call.column) not in seen:
                calls.append(call)
    if wire_calls:
        seen = {(c.file, c.line, c.column) for c in calls}
        for call in wire_clients(wire_calls, definitions, repository_id, index, tests):
            if (call.file, call.line, call.column) not in seen:
                calls.append(call)
    scripts = {
        path: (content, tree)
        for path, language, content, tree in parsed
        if language in ("javascript", "typescript")
    }
    if scripts and index.full:
        from deepthought.analysis.adapters.frameworks.connect.clients import (
            Scripts,
            extract as connect_calls,
            nest_handlers,
            providers,
        )

        services = {}
        for (service, _), found in index.methods.items():
            for method in found:
                services.setdefault(method.file, {})[service.rpartition(".")[2]] = (
                    service
                )
        read = Scripts(scripts, script_resolver(root, scripts), services)
        handlers.update(providers(read, definitions, index))
        handlers.update(nest_handlers(read, definitions, index))
        seen = {(c.file, c.line, c.column) for c in calls}
        for call in connect_calls(read, repository_id, definitions):
            if (call.file, call.line, call.column) not in seen:
                calls.append(call)
    calls.sort(key=lambda c: (c.file, c.line, c.column, c.id))
    return GrpcFacts(
        proto_files=digests,
        proto_readers=readers,
        http_bindings=bindings,
        http_servers=http_servers,
        proto_types=types,
        index=index,
        handlers=sorted(
            handlers, key=lambda h: (h.service, h.method, h.file, h.line, h.handler_id)
        ),
        calls=calls,
        resolutions=[resolve_call(c, index) for c in calls],
        unread=sorted(unread),
    )
