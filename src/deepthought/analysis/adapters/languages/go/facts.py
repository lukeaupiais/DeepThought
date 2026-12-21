"""Facts about Go code from the Go type checker (go/types).

``gofacts/main.go`` type-checks the packages of each Go module from source
with the standard library's go/types and prints the facts the data-contracts
tool reads: method calls with the package declaring the method, the
packages of its result types and the string value of each of its first
arguments (constants, locals assigned once, ``+`` joins), and GORM
``TableName`` methods returning a constant. Name resolution, constant
folding and method selection are the compiler's, not rules of ours.

Before the run, the engine downloads the modules providing the packages each
module imports, with ``go list -deps -test`` (and, with GOTOOLCHAIN=auto, the
Go release a module asks for), into copies of its go.mod and go.sum,
so imports are typed from the module cache. The Go toolchain is required:
without it ``collect`` raises ``GoMissing``.

The program is built once per (source, toolchain) with the Go toolchain on
``PATH`` (or ``DEEPTHOUGHT_GO``) into a cache directory. It builds nothing of
the analyzed repository and runs none of its code; imports from outside a
module come from the module cache, read with ``GOPROXY=off`` and
``-mod=readonly``, so a dependency not downloaded leaves its types unknown
and the package is reported as partly checked. A module asking for a newer
Go than the one on hand is checked with that release when the module cache
holds it (``golang.org/toolchain``, where ``go`` with GOTOOLCHAIN=auto
puts it), since an older go/types does not know newer language features. Files the facts do not cover
are listed with a reason, for the tree-sitter rules to read.
"""

import base64
import gzip
from collections import defaultdict
from dataclasses import dataclass, field
from functools import cache
from hashlib import sha256
from importlib import resources
import json
import os
from pathlib import Path
import posixpath
import re
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor

from deepthought.common import scratch as scratch_directories
from deepthought.analysis.tools.components.dependencies import _go_directives
from deepthought.common.cache import cache_directory

PLACEHOLDER = "\x00"  # gofacts' stand-in for text the code does not fix


class GoMissing(RuntimeError):
    """The Go toolchain, which types Go code for the engine, is not installed."""


class GoVersionUnreadable(RuntimeError):
    """``go env GOVERSION`` names no Go release the engine can compare."""


@dataclass(frozen=True)
class GoValue:
    """What gofacts knows of an argument or a keyed literal element."""

    text: str | None = None  # its string value, when only one reaches it
    strings: tuple[str | None, ...] | None = None  # a []string's elements
    # (line, column, result index, field) of the call whose result's field
    # it is: q.Name after q, err := ch.QueueDeclare(...).
    result: tuple[int, int, int, str] | None = None
    # A chain of struct fields: its configuration key path ("redis.address").
    field: str | None = None
    # An environment lookup: the variable's name.
    env: str | None = None
    # With env: the text the code uses when the variable is unset or empty,
    # when it gives one (a function returning the lookup, else a constant).
    default: str | None = None
    # A chain of struct fields through a type the repository decodes its
    # configuration into: the value's key path from the document's root
    # ("kafkatopics.orders.name"), lowercased.
    config: str | None = None
    # A concatenation whose one operand not fixed is a configuration or
    # environment read ("/" + cfg.Prefix): that operand's value (config, env,
    # default); text holds the concatenation with PLACEHOLDER for it.
    part: "GoValue | None" = None


@dataclass(frozen=True)
class GoBuilderTable:
    """A call of a module function that passes a query builder call's table
    on (a wrapper of the builder): where the call is, the builder method and
    package, the builder method's receiver type name ("" for a package
    function), and the table text the call gives."""

    file: str
    line: int
    column: int  # 0-based
    method: str
    declared: str
    receiver: str
    text: str


@dataclass(frozen=True)
class GoLiteral:
    file: str
    line: int
    column: int  # 0-based
    type: tuple[str, str]  # (import path, type name)
    elements: tuple[tuple[str, GoValue], ...]
    # {key: (import path, type name)} of the elements of a named type.
    element_types: tuple = ()


@dataclass(frozen=True)
class GoObject:
    """A Kubernetes API object a Go program builds as a typed literal, as it
    serializes, as far as the source gives it (text it does not fix is
    PLACEHOLDER). ``literal`` is where the literal is written when the
    object is given at a call of the function that writes it, which names
    it (``file:line:column``); else empty."""

    file: str
    line: int
    column: int  # 0-based
    object: dict
    literal: str = ""


@dataclass(frozen=True)
class GoCall:
    file: str
    line: int
    column: int  # 0-based, as tree-sitter counts
    method: str
    declared: str  # import path of the package declaring the method
    results: tuple[str, ...]  # import paths of the named result types
    receiver: tuple[str, str] | None  # (import path, type name)
    # Each of the first arguments' string values, one per path that reaches
    # the call (None: not known).
    texts: tuple[tuple[str, ...] | None, ...]
    types: tuple[tuple[str, str] | None, ...]  # and its named type
    values: tuple[GoValue, ...] = ()
    # The named type of each of the callee's results (None: not named), and
    # where the method name is written (0-based column).
    result_types: tuple[tuple[str, str] | None, ...] = ()
    # The protobuf message types (a ProtoReflect method) its arguments and
    # results are built from, type arguments included.
    messages: tuple[tuple[str, str], ...] = ()
    name_line: int | None = None
    name_column: int | None = None
    # (file, line) of the declaration of each argument's named type, when it
    # is in the module tree (None otherwise).
    declarations: tuple[tuple[str, int] | None, ...] = ()
    # Whether each argument's static type is an interface.
    interfaces: tuple[bool, ...] = ()
    # References (see GoRef) of the receiver expression and of what the
    # result is assigned to; of each argument, the variable, field or call it
    # is, the module's function it names or calls, and a func literal's first
    # parameter.
    operand: tuple | None = None
    assigned: tuple | None = None
    reference: tuple | None = None
    refs: tuple = ()
    functions: tuple = ()
    literal_parameters: tuple = ()
    # The first parameter of the module's function or method an argument
    # names as a value.
    callback_parameters: tuple = ()
    # An environment lookup reached through the module's function of this
    # name (an environment helper), at the call of the helper.
    via: str = ""
    # The type parameter each argument's static type is (through pointers,
    # slices and arrays), by name, else None.
    type_parameters: tuple = ()
    # A generic package function's type arguments, (import path, type name)
    # or None.
    type_arguments: tuple = ()
    # The one module function or method a call argument is given as a value
    # (auth(handler, false)), by its reference.
    wrapped: tuple = ()
    # The module function or method called (its "f" reference), when the
    # module declares it; whether the last argument is spread (f(xs...)).
    callee: tuple | None = None
    ellipsis: bool = False
    # The call whose func literal argument the call is written in.
    inside: tuple | None = None
    # Of each argument that is a map literal keyed by constant strings
    # (gin.H{"data": item}), its entries: (key, named type of the value or
    # None, (file, line) of that type's declaration or None, whether the
    # value's static type is an interface, the entries of a value that is
    # itself such a literal, (file, line, column) of the key, (line, column)
    # of the literal; columns 0-based bytes); None for any other argument.
    entries: tuple = ()
    # Of a call through an interface the module declares: the import paths
    # of the packages its package imports whose types implement it.
    implementers: tuple = ()


@dataclass(frozen=True)
class GoParams:
    """The parameters of a module function shaped like a route registration
    (a string parameter and a func or interface one): their references, in
    order, whether the last is variadic, and {range variable reference:
    parameter index} of the loops over them."""

    params: tuple
    variadic: bool
    ranges: dict
    # What each parameter can be in a route: "s" a string, "h" a handler.
    kinds: tuple = ()
    # The reference of a method's receiver.
    receiver: tuple | None = None


@dataclass(frozen=True)
class GoRecord:
    """A struct literal of a module type shaped like a route record (a
    string field and a handler field), made in the module function
    ``function``: {field reference: parts}, each part ("s", text), ("p",
    parameter index, spread), ("f", field reference), ("fn", function
    reference) or ("?",)."""

    file: str
    line: int
    function: tuple
    fields: dict


# A reference gofacts gives: ("o", file, line, column) of a variable or field
# declaration, ("c", file, line, column) of a call, ("f", file, line, column)
# of a function or method declaration; columns 0-based. One object gives the
# same reference in every file of its module.


@dataclass(frozen=True)
class GoPass:
    """A call of the module's own function passing values of library types:
    (argument reference, callee parameter reference) pairs."""

    file: str
    line: int
    column: int
    callee: tuple
    arguments: tuple
    # The arguments given to interface parameters (v any): (argument
    # reference, parameter reference, named type, declaration (file, line)
    # or None, whether the argument's static type is an interface).
    typed: tuple = ()
    # The type assertions the call runs behind: (reference of the asserted
    # value, named type or None for an interface).
    guards: tuple = ()


@dataclass(frozen=True)
class GoServer:
    """A gRPC or Connect service registration
    (``pb.RegisterXServer(s, impl)``, ``xconnect.NewXHandler(impl)``): the
    service's simple name, "grpc" or "connect", the static type of the
    value serving it (None when it is an interface, whose dynamic type is
    not known), and (method name, file, line) of each method of its method
    set the module declares. When the type is an interface, the methods
    are those of the module's types that implement it (``implemented``)."""

    file: str
    line: int
    column: int
    service: str
    protocol: str
    type: tuple | None
    methods: tuple = ()
    implemented: bool = False


@dataclass(frozen=True)
class GoWireCall:
    """A call of a method a generated stub sends on the wire: the method
    as written, and the "/package.Service/Method" names it sends (a call
    through an interface several stubs implement may send more than
    one)."""

    file: str
    line: int
    column: int
    method: str
    wires: tuple[str, ...]
    name_line: int | None = None
    name_column: int | None = None


@dataclass(frozen=True)
class GoNew:
    """A call of a library's constructor: a package function whose first
    result is a type of its own package (gin.Default())."""

    file: str
    line: int
    column: int
    type: tuple[str, str]
    function: str
    assigned: tuple | None
    reference: tuple | None = None


@dataclass(frozen=True)
class GoField:
    """A field of a struct type declared in the module (exported or
    embedded): the (file, line, name) of the module's named types its type
    holds, and whether it holds an interface."""

    name: str
    line: int
    embedded: bool
    types: tuple[tuple[str, int, str], ...]
    interface: bool


@dataclass(frozen=True)
class GoStruct:
    file: str
    line: int  # of the type's name
    name: str
    fields: tuple[GoField, ...]


@dataclass(frozen=True)
class GoProtoFile:
    """A protoimpl.TypeBuilder protoc-gen-go writes in a generated file:
    the serialized FileDescriptorProto it embeds, how many enums and
    messages that file declares, and the Go type of each GoTypes entry as
    (file, line of its name, name), None for a map entry or a library's
    type. protobuf-go lists the file's enums, then its messages, in its
    flattened ordering, then the types they depend on."""

    file: str
    line: int
    descriptor: bytes
    enums: int
    messages: int
    types: tuple


@dataclass(frozen=True)
class GoSignature:
    """The named types a function's parameters and results are built from
    (``namedIn`` in gofacts), at the function's name."""

    file: str
    line: int
    column: int  # 0-based
    types: tuple[tuple[str, str], ...]  # (import path, type name)


@dataclass(frozen=True)
class GoMetadataUse:
    """A Kubernetes annotation or label key, or status condition type
    (``kind``), that Go code writes or reads, as the type checker resolves
    it (gofacts metadataUses); ``constant`` is ``pkg.Name`` of the constant
    it is written as, "" for a literal; ``column`` 0-based."""

    file: str
    line: int
    column: int
    kind: str
    key: str
    writes: bool
    constant: str


@dataclass(frozen=True)
class GoConfigRead:
    """A chain of struct fields, one of them json- or yaml-tagged, that
    reads a configuration key path (``cfg.Redis.Address``:
    "redis.address"); ``column`` 0-based."""

    file: str
    line: int
    column: int
    path: str


@dataclass(frozen=True)
class GoTableName:
    file: str
    line: int
    column: int
    package: str
    type_name: str
    type_file: str
    table: str


@dataclass(frozen=True)
class GoModelField:
    name: str
    embedded: bool
    tag: str  # the raw struct tag
    line: int
    column: int  # 0-based
    # How GORM's schema parser takes its type: "value", "struct", "many" or
    # "other" (gormKind in gofacts).
    kind: str
    type: tuple[str, str] | None  # (import path, type name), when named


@dataclass(frozen=True)
class GoModel:
    """A named struct type a file declares, with all its fields, as GORM's
    schema parser would read it ("model" in gofacts)."""

    file: str
    line: int
    column: int  # 0-based, where its name is written
    type: tuple[str, str]  # (import path, type name)
    fields: tuple[GoModelField, ...]


@dataclass(frozen=True)
class GoInstance:
    """A place a file instantiates a generic type or function ("instance" in
    gofacts): the generic declaration (import path, name), and per type
    argument a named type (import path, name) or the name and index of a
    type parameter of ``owner``, the declaration the place is written in
    (a generic type, or a function, or for a method its receiver's base
    type; "" outside them)."""

    file: str
    line: int
    column: int  # 0-based
    generic: tuple[str, str]
    owner: str
    arguments: tuple  # of ("type", (import path, name)) or ("parameter", name, index)


@dataclass(frozen=True)
class GoImplements:
    """A named type (or a pointer to it) that implements an interface, as
    the type checker decides it, both declared in the repository: each
    declaration is (file, line, name). ``dispatches`` pairs each interface
    method with the method of the type a call through it runs (promoted
    methods included), where both are declared in the repository."""

    type: tuple
    interface: tuple
    dispatches: tuple


@dataclass(frozen=True)
class GopathPackage:
    """How a package outside every module was checked: as a module of its own
    whose imports resolved to their latest versions when it was analyzed
    (status ``gopath_latest``). ``modules`` are the (path, version) pairs the
    go.mod of that check required, direct and indirect, and
    ``go_sum_sha256`` the digest of the go.sum it produced (None without
    one), so that a result can be traced and reproduced."""

    status: str
    modules: tuple
    go_sum_sha256: str | None


@dataclass
class GoFacts:
    calls: list[GoCall] = field(default_factory=list)
    table_names: list[GoTableName] = field(default_factory=list)
    # {(import path, type name, method): text} of the module's methods with
    # no parameters that return one constant string (gofacts
    # constant_method).
    constant_methods: dict = field(default_factory=dict)
    # {(file, line, column 0-based): ((import path, type name) | None, ...)}
    # of the module's calls passing a value of a type with a constant
    # method: each argument's type when it is one (gofacts argument_types).
    argument_types: dict = field(default_factory=dict)
    config_reads: list[GoConfigRead] = field(default_factory=list)
    # Chains of struct fields through a type the repository decodes its
    # configuration into, with the value's key path from the document's
    # root (path), whatever their tags.
    config_values: list[GoConfigRead] = field(default_factory=list)
    # Names of string constants given to calls and composite literals:
    # (file, line, 0-based column, value).
    constant_values: list[tuple] = field(default_factory=list)
    # Expressions that read an environment variable (a field an env
    # library sets, a field written once from a read, a helper call):
    # (file, line, 0-based column, name, fallback text or None, whether
    # the expression is a call).
    env_values: list[tuple] = field(default_factory=list)
    # Calls into a package outside the module and the standard library
    # that reads an environment variable in its own code (gofacts
    # library_env): (file, line, 0-based column, import path, variable,
    # where the package reads it).
    library_env: list[tuple] = field(default_factory=list)
    # {import path: (package name, {function: ((variable, where read),
    # ...)})} of the libraries the module imports that read a variable:
    # what each exported function reaches, "" what loading the package
    # reads (gofacts package_env).
    package_env: dict = field(default_factory=dict)
    # Fields the module writes once with a []string literal of constants,
    # where read: (file, line, 0-based column, (element, ...)).
    constant_items: list[tuple] = field(default_factory=list)
    # Calls of a concrete type's method without parameters whose body is
    # one return of a string or []string: (file, line, 0-based column of
    # the call, the method (kind, file, line, 0-based column of its name)).
    method_returns: list[tuple] = field(default_factory=list)
    # Reads of struct fields a constructor sets from one of its parameters:
    # (file, line, 0-based column, constructor (kind, file, line, 0-based
    # column of its name), parameter index).
    field_params: list[tuple] = field(default_factory=list)
    metadata: list[GoMetadataUse] = field(default_factory=list)
    # (file, line, column 0-based, method) of each JSON-RPC method a Go
    # server dispatches on (gofacts jsonrpcHandles).
    jsonrpc_handles: list[tuple] = field(default_factory=list)
    # (file, line, address) of each address a program listens on (gofacts
    # listenAddresses: net/http, net and an http.Server literal's Addr).
    listens: list[tuple] = field(default_factory=list)
    literals: list[GoLiteral] = field(default_factory=list)
    passes: list[GoPass] = field(default_factory=list)
    # Struct literals of the module's types setting an interface-typed field
    # to one of their function's interface parameters, or to a value of a
    # named type (gofacts fill): (file, line, 0-based column, ((field
    # reference, parameter reference or None, (import path, type name) or
    # None, declaration (file, line) or None), ...)).
    fills: list[tuple] = field(default_factory=list)
    # Calls of the module's own functions giving an interface parameter a
    # value of a named type the module declares (gofacts interface_pass):
    # (file, line, 0-based column, callee reference, ((argument reference,
    # parameter reference, (import path, type name), parameter index), ...)).
    interface_passes: list[tuple] = field(default_factory=list)
    # (assigned reference, assigned-from reference) of library-typed values
    # assigned from a variable, field or parameter.
    aliases: list[tuple] = field(default_factory=list)
    constructors: list[GoNew] = field(default_factory=list)
    # (function reference, returned reference) of the module's functions
    # that return a library-typed variable (a router they build) or call
    # result (a query they start).
    returns: list[tuple] = field(default_factory=list)
    # (call reference, function reference, assigned reference) of calls of
    # module functions by name whose first result is library-typed.
    held_calls: list[tuple] = field(default_factory=list)
    # {function reference: GoParams} of the module's functions shaped like a
    # route registration, and the calls of such package functions.
    params: dict = field(default_factory=dict)
    module_calls: list = field(default_factory=list)
    # {parameter reference (GoRef): {(file, line): texts}} of the module's
    # functions and methods: the text each call passes to the parameter,
    # where it is known (gofacts text_param).
    text_params: dict = field(default_factory=dict)
    # {function reference: {field reference: ("param", index) or ("field",
    # receiver field reference)}} of the library-typed fields a module
    # function's returned struct literal sets (gofacts builtFields).
    built: dict = field(default_factory=dict)
    # Route-record literals (GoRecord), and the route-shaped methods of the
    # module's types serving HTTP.
    records: list = field(default_factory=list)
    # {method reference: (index of the func parameter it calls, {field
    # reference: parts})} of the methods setting fields of their receiver
    # before calling a func parameter (a group's prefix, see "scoped").
    scoped: dict = field(default_factory=dict)
    # {method reference: (receiver fields it reads, methods it calls on its
    # receiver)}.
    field_reads: dict = field(default_factory=dict)
    serves_http: set = field(default_factory=set)
    structs: list[GoStruct] = field(default_factory=list)
    proto_files: list[GoProtoFile] = field(default_factory=list)
    # (import path, "<import path>/<file>.pb.go", serialized
    # FileDescriptorProto) of the protoc-gen-go output in packages the
    # module imports from other modules (gofacts protodependency).
    proto_dependencies: list[tuple] = field(default_factory=list)
    signatures: list[GoSignature] = field(default_factory=list)
    models: list[GoModel] = field(default_factory=list)
    # Fields and methods template files read off the data the module's
    # code executes them with (gofacts template_read): (template file,
    # line, 0-based column, (import path, type name), member, (declaring
    # file, line)).
    template_reads: list[tuple] = field(default_factory=list)
    # Calls of the module running a template file (gofacts
    # template_execute): (file, line, 0-based column, template file).
    template_executions: list[tuple] = field(default_factory=list)
    objects: list[GoObject] = field(default_factory=list)
    servers: list[GoServer] = field(default_factory=list)
    wire_calls: list[GoWireCall] = field(default_factory=list)
    implementations: set = field(default_factory=set)  # of GoImplements
    # Import paths of packages with a SQL query builder's API (gofacts
    # queryBuilderShape: a fork or copy of one, whatever it is called).
    query_builders: set = field(default_factory=set)
    builder_tables: list = field(default_factory=list)  # of GoBuilderTable
    instances: list[GoInstance] = field(default_factory=list)
    # Files the type checker read, and the reason for the others.
    checked: set[str] = field(default_factory=set)
    partial: dict[str, str] = field(default_factory=dict)  # file -> first error
    uncovered: dict[str, str] = field(default_factory=dict)  # file -> reason
    modules: dict[str, str] = field(default_factory=dict)  # directory -> status
    toolchains: dict[str, str] = field(default_factory=dict)  # directory -> Go
    downloads: dict[str, str] = field(default_factory=dict)  # directory -> status
    # Directories of packages outside every module, checked as modules of
    # their own (GOPATH-era code).
    gopath: dict[str, GopathPackage] = field(default_factory=dict)
    requires: dict[str, frozenset[str]] = field(default_factory=dict)

    def module_of(self, file):
        """The directory of the deepest module holding ``file``, or None."""
        return next(
            (
                d
                for d in sorted(self.requires, key=lambda d: (-len(d), d))
                if not d or file.startswith(d + "/")
            ),
            None,
        )

    def requires_module(self, file, prefixes):
        """Whether the go.mod of ``file``'s module requires a module path
        equal to or under one of ``prefixes``."""
        module = self.module_of(file)
        return module is not None and any(
            path == p or path.startswith(p + "/")
            for path in self.requires[module]
            for p in prefixes
        )


def toolchain():
    """The Go command, or None."""
    return os.environ.get("DEEPTHOUGHT_GO") or shutil.which("go")


def _version(name):
    """(1, 26, 10) for "go1.26.10", None for a name that is not a release."""
    match = re.fullmatch(r"go(\d+)\.(\d+)(?:\.(\d+))?", name or "")
    return tuple(int(part or 0) for part in match.groups()) if match else None


def installed_version(goversion):
    """The release of the installed Go command, from ``go env GOVERSION``:
    (1, 27, 4) for "go1.27.4", and for an experiment build such as
    "go1.27.4-X:nodwarf5" or "go1.27.4 X:nodwarf5", whose experiment
    suffix does not change the release. Raises GoVersionUnreadable for
    anything else."""
    version = _version(re.sub(r"[- ]X:\S*$", "", goversion or ""))
    if version is None:
        raise GoVersionUnreadable(
            f"cannot read the Go release from GOVERSION {goversion!r}; "
            "install a Go release (go1.N.M)"
        )
    return version


def module_path(text):
    """The module path a go.mod's module directive names, or None."""
    return next(
        (
            tokens[0].strip('"')
            for verb, tokens in _go_directives(text)
            if verb == "module" and tokens
        ),
        None,
    )


def held_modules(root, texts):
    """The module paths of ``texts`` (go.mod texts by workspace-relative
    directory) that exactly one directory declares, each with its absolute
    directory."""
    found = defaultdict(list)
    for directory, text in texts.items():
        path = module_path(text)
        if path:
            found[path].append(Path(root) / directory)
    return {path: str(dirs[0]) for path, dirs in found.items() if len(dirs) == 1}


def wanted_toolchain(text):
    """The toolchain a go.mod asks for: its toolchain line, else the release
    its go line names (go 1.26.0 is go1.26.0; from Go 1.21, go 1.22 is
    go1.22.0), or None."""
    found = {verb: tokens[0] for verb, tokens in _go_directives(text) if tokens}
    if "toolchain" in found and _version(found["toolchain"]):
        return found["toolchain"]
    line = found.get("go", "")
    if re.fullmatch(r"\d+\.\d+", line) and _version("go" + line) >= (1, 21, 0):
        line += ".0"
    return "go" + line if _version("go" + line) else None


def module_toolchain(go, info, text):
    """The Go command for a module: ``go`` itself, unless the module asks
    for a newer release that the module cache already holds (as ``go``
    with GOTOOLCHAIN=auto would download it). Nothing is downloaded."""
    wanted = wanted_toolchain(text)
    if wanted is None or _version(wanted) <= installed_version(info["GOVERSION"]):
        return go
    cached = (
        Path(info["GOMODCACHE"])
        / "golang.org"
        / f"toolchain@v0.0.1-{wanted}.{info['GOOS']}-{info['GOARCH']}"
        / "bin"
        / "go"
    )
    return str(cached) if cached.is_file() else go


def declared_toolchain(go, info, text):
    """The Go command a module is built with: the release its go.mod asks
    for (its toolchain line, else its go line) when that is ``go`` itself or
    the module cache holds it, older or newer than ``go``; else
    ``module_toolchain``. A newer Go than a module asks for can fail on its
    dependencies (golang.org/x/net's http2 server is left out of builds by
    Go 1.27 before x/net v0.56.0), so a module's packages are loaded as its
    own toolchain builds them. Nothing is downloaded."""
    wanted = wanted_toolchain(text)
    if wanted is None or _version(wanted) == installed_version(info["GOVERSION"]):
        return go
    cached = (
        Path(info["GOMODCACHE"])
        / "golang.org"
        / f"toolchain@v0.0.1-{wanted}.{info['GOOS']}-{info['GOARCH']}"
        / "bin"
        / "go"
    )
    return str(cached) if cached.is_file() else module_toolchain(go, info, text)


@cache
def _info(go):
    names = ("GOVERSION", "GOOS", "GOARCH", "GOROOT", "GOMODCACHE")
    values = subprocess.run(
        [go, "env", *names],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
        env=_environment(go),
    ).stdout.split("\n")
    return dict(zip(names, values))


MODULE_CACHE_VARIABLE = "DEEPTHOUGHT_GO_MODCACHE"


def module_cache(environ=None):
    """The module cache every go command the engine runs reads and fills:
    ``$DEEPTHOUGHT_GO_MODCACHE``, else ``go/mod`` in the engine's cache
    directory. scip-go's dependencies, gofacts' and the call graph's are one
    set of downloads, kept between runs; the machine's own module cache is
    neither read nor changed."""
    environ = os.environ if environ is None else environ
    configured = environ.get(MODULE_CACHE_VARIABLE)
    if configured:
        return Path(configured)
    if environ.get("DEEPTHOUGHT_CACHE"):
        base = Path(environ["DEEPTHOUGHT_CACHE"])
    else:
        home = environ.get("HOME")
        base = (
            Path(environ.get("XDG_CACHE_HOME") or Path(home or Path.home()) / ".cache")
            / "deepthought"
        )
    return base / "go" / "mod"


def _environment(go, goroot=None, modfile=None):
    """The environment gofacts and the go command run in: offline, the
    module files read only, the toolchain on hand. A binary built with
    -trimpath knows no GOROOT, so the run is told the toolchain's."""
    environment = dict(os.environ)
    # A GOROOT inherited from the caller belongs to another toolchain (a
    # module asking for a newer Go runs the cached one): each go command
    # finds its own unless the toolchain's is given.
    environment.pop("GOROOT", None)
    if goroot:
        environment["GOROOT"] = goroot
    environment.update(
        GOFLAGS="-mod=readonly -modcacherw"
        + (f" -modfile={modfile}" if modfile else ""),
        GOMODCACHE=str(module_cache()),
        GOPROXY="off",
        GOTOOLCHAIN="local",
        GOWORK="off",
        # cgo files are type-checked as the build sees them (confluent-kafka-
        # go declares its types there): the source importer runs cgo, which
        # reads the C headers; nothing is linked or run.
        CGO_ENABLED="1",
        GOTELEMETRY="off",
    )
    return environment


def module_environment(environment, directory):
    """``environment`` for the go command run in the module at ``directory``:
    a vendored module (see ``common.walk.is_go_vendor``) builds from its
    vendor directory, which ``-mod=readonly`` would bypass for the module
    cache, where nothing is downloaded for it."""
    from deepthought.common.walk import is_go_vendor

    if not is_go_vendor(Path(directory) / "vendor"):
        return environment
    flags = environment.get("GOFLAGS", "").split()
    flags = [f for f in flags if not f.startswith("-mod=")] + ["-mod=vendor"]
    return {**environment, "GOFLAGS": " ".join(flags)}


def module_files(directory, scratch, held=None):
    """Copies of a module's go.mod and go.sum in ``scratch``, so that the go
    command records what it resolves there and never writes the analyzed
    repository; the path of the go.mod copy (for -modfile).

    ``held`` maps the module paths the repository holds to their
    directories: the copy replaces each one the module does not already
    replace with the repository's own directory, as the ``go.work`` a
    developer joins the repository's modules with does. A module requiring
    another module of the same repository at a release is then checked
    against the code beside it, and the declarations it uses are the
    repository's."""
    copy = Path(scratch) / "go.mod"
    shutil.copyfile(Path(directory) / "go.mod", copy)
    if held:
        text = copy.read_text("utf-8", "replace")
        replaced = {
            tokens[0].strip('"')
            for verb, tokens in _go_directives(text)
            if verb == "replace" and tokens
        }
        own = module_path(text)
        lines = [
            f'replace "{path}" => "{os.path.abspath(target)}"'
            for path, target in sorted(held.items())
            if path != own and path not in replaced
        ]
        if lines:
            with copy.open("a", encoding="utf-8") as out:
                out.write("\n" + "\n".join(lines) + "\n")
    if (Path(directory) / "go.sum").is_file():
        shutil.copyfile(Path(directory) / "go.sum", Path(scratch) / "go.sum")
    return str(copy)


def download(go, directory, modfile, timeout=900):
    """Download what type-checking a module needs, with ``modfile`` (a copy
    of its go.mod) taking the updates: ``go list -deps -test ./...`` fetches
    the modules providing every package its packages and tests import (and
    the Go release it asks for) into the module cache. "downloaded", or
    "download_failed: <first line of the error>"."""
    environment = dict(os.environ)
    environment.pop("GOROOT", None)
    environment.update(
        GOFLAGS=f"-mod=mod -modcacherw -modfile={modfile}",
        GOMODCACHE=str(module_cache()),
        GOTOOLCHAIN="auto",
        GOWORK="off",
        GOTELEMETRY="off",
    )
    try:
        subprocess.run(
            # The modules of the packages the module's own packages and
            # tests import, and nothing else of the module graph.
            [go, "list", "-e", "-deps", "-test", "-f", "", "./..."],
            cwd=directory,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=True,
            env=environment,
        )
    except subprocess.CalledProcessError as error:
        first = (error.stderr or "").strip().splitlines()
        return "download_failed: " + (first[0] if first else str(error.returncode))
    except (OSError, subprocess.SubprocessError) as error:
        return f"download_failed: {type(error).__name__}"
    return "downloaded"


def build(go, timeout=300, program="gofacts", package=None, directory=None):
    """(path of the ``program`` binary for this source and toolchain, built
    into the cache directory when missing; the toolchain's GOROOT).
    ``directory`` (a package resource directory, by default this package's
    ``native/<program>``) holds its main.go. With ``package``, the directory
    holds only a go.mod (and go.sum) pinning another module's command, and
    that package is built with the go.mod's versions."""
    if directory is None:
        directory = resources.files(__package__).joinpath("native", program)
    source = b"" if package else directory.joinpath("main.go").read_bytes()
    # A program with its own go.mod pins its dependencies there (go.sum
    # holds their checksums); building it downloads them once into the
    # module cache. Programs without one use the standard library only.
    module = {
        name: directory.joinpath(name).read_bytes()
        for name in ("go.mod", "go.sum")
        if directory.joinpath(name).is_file()
    }
    environment = _environment(go)
    if module:
        for name in ("GOPROXY", "GOFLAGS"):
            if name in os.environ:
                environment[name] = os.environ[name]
            else:
                environment.pop(name, None)
        environment["GOFLAGS"] = "-mod=readonly -modcacherw"
    info = _info(go)
    version = [info["GOVERSION"], info["GOOS"], info["GOARCH"], info["GOROOT"]]
    key = sha256(
        source + b"".join(module.values()) + "\0".join(version[:3]).encode()
    ).hexdigest()[:16]
    binary = cache_directory() / f"{program}-{key}"
    if binary.is_file():
        return binary, version[3]
    binary.parent.mkdir(parents=True, exist_ok=True)
    with scratch_directories.temporary_directory(f"deepthought-{program}-") as scratch:
        if not package:
            (Path(scratch) / "main.go").write_bytes(source)
        for name, content in module.items():
            (Path(scratch) / name).write_bytes(content)
        output = Path(scratch) / program
        subprocess.run(
            [go, "build", "-trimpath", "-o", str(output)]
            + ([package] if package else ["."] if module else ["main.go"]),
            cwd=scratch,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=True,
            env=environment,
        )
        # Rename into place, so a concurrent build never leaves half a file.
        staged = binary.with_name(binary.name + f".{os.getpid()}")
        shutil.copy2(output, staged)
        os.replace(staged, binary)
    return binary, version[3]


def _part(item, ref):
    kind = item.get("kind", "?")
    if kind == "s":
        return ("s", item.get("value", ""))
    if kind == "p":
        return ("p", item.get("index", 0), bool(item.get("spread")))
    if kind in ("f", "fn"):
        return (kind, ref(item.get("value")))
    return ("?",)


def _type(value):
    return (value["package"], value["name"]) if value else None


def _entries(found, relative):
    """The map literal entries (GoCall.entries) of a gofacts argument."""
    if not found:
        return None
    return tuple(
        (
            e["key"],
            _type(e.get("type")),
            (relative(e["type"]["file"]), e["type"]["line"])
            if (e.get("type") or {}).get("file")
            else None,
            bool(e.get("interface")),
            _entries(e.get("entries"), relative),
            (relative(e["file"]), e["line"], e["column"] - 1)
            if e.get("file")
            else None,
            (e["at"][0], e["at"][1] - 1) if e.get("at") else None,
        )
        for e in found
    )


def collect(root, files, module_directories, *, timeout=1800):
    """GoFacts of the Go ``files`` (relative paths) of ``root``, one gofacts
    run per module directory (relative, "" for the root). ``timeout`` bounds
    each run: type-checking every package of a large module from source
    (guacsec/guac, 1.2k packages) takes about ten minutes."""
    facts = GoFacts()
    files = sorted(files)
    modules = sorted(module_directories, key=lambda d: (-len(d), d))

    def module_of(file):
        return next(
            (d for d in modules if not d or file == d or file.startswith(d + "/")),
            None,
        )

    root = Path(root)
    texts = {}
    for directory in modules:
        try:
            text = (root / directory / "go.mod").read_text("utf-8", "replace")
        except OSError:
            text = ""
        texts[directory] = text
        facts.requires[directory] = frozenset(
            tokens[0].strip('"')
            for verb, tokens in _go_directives(text)
            if verb == "require" and tokens
        )
    owned = defaultdict(list)
    for file in files:
        owned[module_of(file)].append(file)
    # Files outside every module are GOPATH-era packages: each directory is
    # checked on its own, as a module of its own whose imports resolve to
    # their latest versions (what `go get` gave such a package).
    packages = defaultdict(list)
    for file in owned.pop(None, ()):
        packages[posixpath.dirname(file)].append(file)
    go = toolchain()
    if go is None and (owned or packages):
        raise GoMissing("the Go toolchain is required to type Go code")
    # Each module (and GOPATH-era package) is downloaded and type-checked on
    # its own, so they run side by side, as many as memory holds; their facts
    # are then read in a fixed order, so the result does not depend on which
    # finished first. A module checked earlier in this process with the same
    # sources is not checked again (several tools ask for the same facts).
    jobs = [(directory, True) for directory in sorted(packages)]
    jobs += [(directory, False) for directory in sorted(owned)]
    built, lock = {}, threading.Lock()
    gate = _MemoryGate(FACTS_MEMORY_BYTES)

    def job(item):
        directory, gopath = item
        key = _run_key(root, directory, gopath)
        with _RUNS_LOCK:
            known = _RUNS.get(key) if key is not None else None
        if known is not None:
            return known
        with gate:
            if gopath:
                found = _check_gopath(root, directory, go, built, lock, timeout)
            else:
                found = _check_module(root, directory, go, texts, built, lock, timeout)
        if key is not None and found.status == "checked":
            with _RUNS_LOCK:
                _RUNS[key] = found
                while len(_RUNS) > _RUNS_KEPT:
                    _RUNS.pop(next(iter(_RUNS)))
        return found

    with ThreadPoolExecutor(max_workers=facts_workers(len(jobs))) as pool:
        runs = list(pool.map(job, jobs))
    for (directory, gopath), found in zip(jobs, runs):
        members = packages[directory] if gopath else owned[directory]
        if gopath and found.resolved is not None:
            facts.gopath[directory] = found.resolved
        if found.download is not None:
            facts.downloads[directory] = found.download
        if found.toolchain is not None:
            facts.toolchains[directory] = found.toolchain
        if found.status == "no_go_module":
            facts.uncovered.update(dict.fromkeys(members, "no_go_module"))
            continue
        facts.modules[directory] = found.status
        if found.status != "checked":
            facts.uncovered.update(dict.fromkeys(members, found.status))
            continue
        _read(found.output, directory, set(members), facts)
    for file in files:
        if file not in facts.checked and file not in facts.uncovered:
            facts.uncovered[file] = "not_checked"  # build constraints, parse errors
    return facts


@dataclass(frozen=True)
class _Run:
    """What checking one module produced, before its facts are read."""

    status: str
    output: str = ""
    download: str | None = None
    toolchain: str | None = None
    resolved: "GopathPackage | None" = None


# How much memory one gofacts run may take: type-checking a large module from
# source holds its packages' syntax and types (about 1.5 GB for the largest
# module of a large Go monorepo).
FACTS_MEMORY_BYTES = 2 * 1024**3
FACTS_WORKERS_VARIABLE = "DEEPTHOUGHT_GO_FACTS_WORKERS"
# Runs kept for later calls in this process, by module and source state.
_RUNS = {}
_RUNS_KEPT = 512
_RUNS_LOCK = threading.Lock()


def facts_workers(jobs, environ=None, cpus=None):
    """How many modules are checked at once: ``$DEEPTHOUGHT_GO_FACTS_WORKERS``
    when set, else one per CPU (the memory gate admits each run only while
    memory holds it), at least one and no more than there are jobs."""
    environ = os.environ if environ is None else environ
    configured = environ.get(FACTS_WORKERS_VARIABLE)
    if configured:
        try:
            workers = int(configured)
        except ValueError:
            workers = 0
        if workers < 1:
            raise ValueError(
                f"{FACTS_WORKERS_VARIABLE} must be a positive whole number, not "
                f"{configured!r}"
            )
        return workers
    cpus = (os.cpu_count() or 1) if cpus is None else cpus
    return max(1, min(cpus, jobs))


class _MemoryGate:
    """Admits a run while available memory holds one more besides the share
    each running one may still grow into; one may always run."""

    def __init__(self, share):
        self.share = share
        self.condition = threading.Condition()
        self.running = 0

    def __enter__(self):
        from deepthought.common.memory import available_memory

        with self.condition:
            while self.running:
                free = available_memory()
                if free is None or free >= (self.running + 1) * self.share:
                    break
                self.condition.wait(timeout=1)
            self.running += 1

    def __exit__(self, *exc):
        with self.condition:
            self.running -= 1
            self.condition.notify_all()


def _run_key(root, directory, gopath):
    """The module's identity and the state of every file the check reads
    (Go sources, go.mod, go.sum, go.work), or None when it cannot be read."""
    base = Path(root) / directory
    digest = sha256()
    try:
        if gopath:
            entries = sorted(
                (p.name, p.read_bytes())
                for p in base.iterdir()
                if p.suffix == ".go" and p.is_file()
            )
            for name, content in entries:
                digest.update(name.encode() + b"\0" + sha256(content).digest())
        else:
            for directory_path, names, filenames in os.walk(base):
                names[:] = sorted(n for n in names if n not in {".git", "node_modules"})
                for name in sorted(filenames):
                    if name.endswith(".go") or name in {"go.mod", "go.sum", "go.work"}:
                        path = Path(directory_path) / name
                        stat = path.stat()
                        digest.update(
                            f"{path.relative_to(base)}\0{stat.st_size}\0"
                            f"{stat.st_mtime_ns}\0".encode()
                        )
    except OSError:
        return None
    return (str(Path(root).resolve()), directory, gopath, digest.hexdigest())


def _check_gopath(root, directory, go, built, lock, timeout):
    """Check a GOPATH-era package as a module of its own whose imports
    resolve to their latest versions (what `go get` gave such a package)."""
    with scratch_directories.temporary_directory("deepthought-gopath-") as scratch:
        copy = Path(scratch) / "package"
        target = copy / directory if directory else copy
        target.mkdir(parents=True)
        try:
            for source in (Path(root) / directory).iterdir():
                if source.suffix == ".go" and source.is_file():
                    shutil.copyfile(source, target / source.name)
        except OSError:
            return _Run("no_go_module")
        version = ".".join(_info(go)["GOVERSION"].removeprefix("go").split(".")[:2])
        text = f"module gopath.local/package\n\ngo {version}\n"
        (target / "go.mod").write_text(text, encoding="utf-8")
        return _check_module(
            copy, directory, go, {directory: text}, built, lock, timeout, gopath=True
        )


def _check_module(root, directory, go, texts, built, lock, timeout, gopath=False):
    """Download one module's dependencies and run gofacts on it. For a
    GOPATH-era package (``gopath``), what the download resolved is kept."""
    with scratch_directories.temporary_directory("deepthought-gomod-") as scratch:
        resolved = None
        try:
            modfile = module_files(
                Path(root) / directory,
                scratch,
                None if gopath else held_modules(root, texts),
            )
        except OSError:
            modfile = None
            downloaded = "download_failed: no go.mod"
        else:
            downloaded = download(go, Path(root) / directory, modfile)
            if gopath:
                resolved = _resolved(modfile)
        try:
            command = module_toolchain(go, _info(go), texts[directory])
            with lock:
                if command not in built:
                    built[command] = build(command)
            binary, goroot = built[command]
            toolchain = _info(command)["GOVERSION"]
        except (OSError, subprocess.SubprocessError):
            return _Run("gofacts_build_failed", download=downloaded, resolved=resolved)
        environment = module_environment(
            _environment(command, goroot, modfile), Path(root) / directory
        )
        key = None
        if not gopath and downloaded == "downloaded":
            key = facts_key(
                Path(root) / directory, command, binary, toolchain, modfile, environment
            )
            kept = _kept_output(key)
            if kept is not None:
                return _Run("checked", kept, downloaded, toolchain, resolved)
        try:
            run = subprocess.run(
                [str(binary), str(Path(root) / directory)],
                cwd=Path(root) / directory,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=True,
                env=environment,
            )
        except subprocess.TimeoutExpired:
            status, output = "gofacts_timeout", ""
        except (OSError, subprocess.SubprocessError):
            status, output = "gofacts_failed", ""
        else:
            status, output = "checked", run.stdout
            _keep_output(key, output)
        return _Run(status, output, downloaded, toolchain, resolved)


# Bumped when what kept gofacts output means changes.
FACTS_RESULTS_VERSION = 3

# The suffixes of the template files gofacts reads (templateSuffixes).
TEMPLATE_SUFFIXES = (".html", ".htm", ".tmpl", ".gohtml", ".tpl", ".gotmpl", ".gotxt")


def facts_key(directory, go, binary, toolchain, modfile, environment):
    """A SHA-256 naming one module's gofacts output by what decides it: the
    gofacts binary, the toolchain, the module's resolved go.mod and go.sum,
    and every package its packages and tests load (``go list -deps
    -test``), a directory outside the module cache and the toolchain by the
    bytes of its files, one inside them by its path (which names a
    version). A package the go command cannot load is named by its import
    path and the errors it reports: with every download done and the module
    cache read-only, those follow from the files the key already covers.
    None when the go command cannot run."""
    try:
        listed = subprocess.run(
            [
                go,
                "list",
                "-e",
                "-deps",
                "-test",
                "-f",
                '{{.Dir}}\t{{if .Error}}\x1f{{printf "%q" .Error.Err}}{{end}}'
                '{{range .DepsErrors}}\x1f{{printf "%q" .Err}}{{end}}'
                "\t{{.ImportPath}}",
                "./...",
            ],
            cwd=directory,
            capture_output=True,
            text=True,
            timeout=600,
            check=True,
            env=environment,
        ).stdout
        settings = subprocess.run(
            [go, "env", "GOROOT", "GOMODCACHE"],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
            env=environment,
        ).stdout.split("\n")
        digest = sha256()
        for part in (
            str(FACTS_RESULTS_VERSION),
            file_digest(binary),
            toolchain,
            file_digest(modfile),
            file_digest(Path(modfile).with_name("go.sum"))
            if Path(modfile).with_name("go.sum").is_file()
            else "",
        ):
            digest.update(part.encode() + b"\0")
        goroot, modcache = Path(settings[0]), Path(settings[1])
        directories, errors = set(), set()
        for line in listed.splitlines():
            found, error, package = (line.split("\t", 2) + ["", ""])[:3]
            if error:
                # The go command lists a package's errors in no fixed order.
                errors.add(f"{package}\t" + "\t".join(sorted(set(error.split("\x1f")))))
            if found:
                directories.add(found)
        for found in sorted(directories):
            path = Path(found)
            for base, kind in ((modcache, "mod"), (goroot, "std")):
                if path.is_relative_to(base):
                    identity = f"{kind}:{path.relative_to(base).as_posix()}"
                    break
            else:
                where = os.path.relpath(path, directory)
                identity = f"src:{where}:{directory_digest(path)}"
            digest.update(identity.encode() + b"\0")
        for error in sorted(errors):
            digest.update(f"error:{error}".encode() + b"\0")
        # Template files gofacts reads wherever they are in the module.
        digest.update(f"templates:{template_digest(directory)}".encode() + b"\0")
    except (OSError, subprocess.SubprocessError, IndexError):
        return None
    return digest.hexdigest()


def file_digest(path):
    digest = sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def template_digest(directory):
    """SHA-256 over the paths and bytes of the module's template files
    (``TEMPLATE_SUFFIXES``), as gofacts walks them: not into folders gofacts
    ignores, node_modules or another module."""
    digest = sha256()
    for base, folders, names in os.walk(directory):
        folders[:] = sorted(
            f
            for f in folders
            if not (
                f.startswith((".", "_")) or f in ("testdata", "vendor", "node_modules")
            )
            and not os.path.isfile(os.path.join(base, f, "go.mod"))
        )
        for name in sorted(names):
            if name.endswith(TEMPLATE_SUFFIXES):
                path = os.path.join(base, name)
                where = os.path.relpath(path, directory)
                try:
                    digest.update(f"{where}\0{file_digest(path)}\0".encode())
                except OSError:
                    continue
    return digest.hexdigest()


def directory_digest(directory):
    """SHA-256 over the names and bytes of a directory's files (embedded
    files and cgo sources too, not its subdirectories)."""
    digest = sha256()
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return "missing"
    for name in names:
        path = Path(directory) / name
        if path.is_file():
            digest.update(name.encode() + b"\0" + file_digest(path).encode())
    return digest.hexdigest()


def _kept_path(key):
    return cache_directory() / "gofacts-results" / key[:2] / f"{key}.json.gz"


def _kept_output(key):
    if key is None:
        return None
    try:
        return gzip.decompress(_kept_path(key).read_bytes()).decode()
    except (OSError, EOFError, UnicodeDecodeError, gzip.BadGzipFile):
        return None


def _keep_output(key, output):
    if key is None:
        return
    path = _kept_path(key)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        staged = path.with_name(f".{path.name}.{os.getpid()}")
        staged.write_bytes(gzip.compress(output.encode(), compresslevel=1))
        os.replace(staged, path)
    except OSError:
        pass


def _resolved(modfile):
    """The GopathPackage a check of a GOPATH-era package resolved: the
    requirements of its go.mod copy and the digest of its go.sum."""
    modules = sorted(
        (tokens[0].strip('"'), tokens[1])
        for verb, tokens in _go_directives(Path(modfile).read_text(encoding="utf-8"))
        if verb == "require" and len(tokens) > 1
    )
    go_sum = Path(modfile).with_name("go.sum")
    digest = sha256(go_sum.read_bytes()).hexdigest() if go_sum.is_file() else None
    return GopathPackage("gopath_latest", tuple(modules), digest)


def gopath_report(facts):
    """{directory: {status, modules, go_sum_sha256}} of the GOPATH-era
    packages ``facts`` checked, for run metadata."""
    return {
        directory: {
            "status": package.status,
            "modules": dict(package.modules),
            "go_sum_sha256": package.go_sum_sha256,
        }
        for directory, package in sorted(facts.gopath.items())
    }


def _single(texts):
    return texts[0] if texts and len(texts) == 1 else None


def _value(item):
    strings = item.get("strings")
    result = item.get("result")
    return GoValue(
        _single(item.get("texts")),
        None if strings is None else tuple(_single(s) for s in strings),
        None
        if result is None
        else (result["line"], result["column"] - 1, result["index"], result["field"]),
        item.get("field"),
        item.get("env"),
        item.get("default"),
        item.get("config"),
        None if item.get("part") is None else _value(item["part"]),
    )


def _read(text, directory, members, facts):
    def relative(path):
        return posixpath.join(directory, path) if directory and path else path

    def ref(value):
        if not value:
            return None
        kind, rest = value.split(":", 1)
        path, line, column = rest.rsplit(":", 2)
        return (kind, relative(path), int(line), int(column) - 1)

    errors = {}
    seen = set()
    # One JSON object a line: split on newlines only (splitlines also
    # splits on U+0085, which encoding/json leaves in strings).
    for line in text.split("\n"):
        if not line.strip():
            continue
        item = json.loads(line)
        kind = item["kind"]
        if kind == "error":
            rel = item["directory"]
            errors[directory if rel == "." else relative(rel)] = item["message"]
        elif kind == "file":
            file = relative(item["file"])
            if file in members:
                facts.checked.add(file)
        elif kind == "params":
            callee = ref(item.get("callee"))
            if callee is not None:
                facts.params[callee] = GoParams(
                    tuple(ref(p) if p else None for p in item.get("params") or ()),
                    bool(item.get("variadic")),
                    {
                        ref(r["ref"]): r["param"]
                        for r in item.get("ranges") or ()
                        if r.get("ref")
                    },
                    tuple(item.get("kinds") or ()),
                    ref(item.get("recv")),
                )
        elif kind == "field_reads":
            function = ref(item.get("callee"))
            if function is not None:
                facts.field_reads[function] = (
                    frozenset(ref(f) for f in item.get("read_fields") or ()),
                    tuple(ref(m) for m in item.get("methods") or ()),
                )
        elif kind == "scoped":
            function = ref(item.get("callee"))
            if function is not None:
                facts.scoped[function] = (
                    item.get("callback_param") or 0,
                    {
                        ref(f["field"]): tuple(
                            _part(p, ref) for p in f.get("parts") or ()
                        )
                        for f in item.get("record") or ()
                    },
                )
        elif kind == "serves_http":
            facts.serves_http.update(ref(m) for m in item.get("methods") or ())
        elif kind == "record":
            function = ref(item.get("callee"))
            if function is None:
                continue
            key = (relative(item["file"]), item["line"], item["column"], "record")
            if key in seen:
                continue
            seen.add(key)
            facts.records.append(
                GoRecord(
                    relative(item["file"]),
                    item["line"],
                    function,
                    {
                        ref(f["field"]): tuple(
                            _part(p, ref) for p in f.get("parts") or ()
                        )
                        for f in item.get("record") or ()
                    },
                )
            )
        elif kind == "built":
            callee = ref(item.get("callee"))
            if callee is not None:
                facts.built[callee] = {
                    ref(b["field"]): (
                        ("field", ref(b["from"]))
                        if b.get("from")
                        else ("param", b.get("param", 0))
                    )
                    for b in item.get("built") or ()
                }
        elif kind in ("call", "module_call"):
            file = relative(item["file"])
            arguments = item.get("arguments") or ()
            # The calls of one chain all start where it starts: the name
            # tells two Where calls of a chain apart.
            key = (
                file,
                item["line"],
                item["column"],
                item["method"],
                item.get("name_line"),
                item.get("name_column"),
            )
            # A call of the module's own helper around an environment lookup
            # (parseString(&c.Port, "PORT")) is kept wherever it is: the
            # file was not chosen for a lookup it does not spell out.
            helper = kind == "call" and bool(item.get("via"))
            if (file not in members and not helper) or key in seen:
                continue  # a package checked with and without its tests
            seen.add(key)
            (facts.calls if kind == "call" else facts.module_calls).append(
                GoCall(
                    file,
                    item["line"],
                    item["column"] - 1,
                    item["method"],
                    item.get("declared", ""),
                    tuple(item.get("results") or ()),
                    _type(item.get("receiver")),
                    tuple(
                        tuple(a["texts"]) if a.get("texts") else None for a in arguments
                    ),
                    tuple(_type(a.get("type")) for a in arguments),
                    tuple(_value(a) for a in arguments),
                    tuple(_type(t) for t in item.get("result_types") or ()),
                    tuple(dict.fromkeys(_type(t) for t in item.get("messages") or ())),
                    item.get("name_line"),
                    item["name_column"] - 1 if item.get("name_column") else None,
                    tuple(
                        (relative(a["type"]["file"]), a["type"]["line"])
                        if (a.get("type") or {}).get("file")
                        else None
                        for a in arguments
                    ),
                    tuple(bool(a.get("interface")) for a in arguments),
                    ref(item.get("operand")),
                    ref(item.get("assigned")),
                    ref(item.get("self")),
                    tuple(ref(a.get("ref")) for a in arguments),
                    tuple(ref(a.get("function")) for a in arguments),
                    tuple(ref(a.get("literal")) for a in arguments),
                    tuple(ref(a.get("callback")) for a in arguments),
                    item.get("via", ""),
                    tuple(a.get("type_parameter") for a in arguments),
                    tuple(
                        _type(a.get("type")) for a in item.get("type_arguments") or ()
                    ),
                    tuple(ref(a.get("wrapped")) for a in arguments),
                    ref(item.get("callee")),
                    bool(item.get("ellipsis")),
                    ref(item.get("inside")),
                    tuple(_entries(a.get("entries"), relative) for a in arguments),
                    tuple(item.get("implementers") or ()),
                )
            )
        elif kind == "text_param":
            file = relative(item["file"])
            for argument in item.get("arguments") or ():
                param = ref(argument.get("ref"))
                if param is not None and argument.get("texts"):
                    facts.text_params.setdefault(param, {})[(file, item["line"])] = (
                        tuple(argument["texts"])
                    )
        elif kind == "constant_method":
            # Every module type's, whatever files were asked for: a library
            # calls it on a value of the type wherever the value is made.
            # An empty text (omitted from the fact) names nothing.
            if item.get("table"):
                facts.constant_methods.setdefault(
                    (item["type"]["package"], item["type"]["name"], item["method"]),
                    item["table"],
                )
        elif kind == "argument_types":
            facts.argument_types.setdefault(
                (relative(item["file"]), item["line"], item["column"] - 1),
                tuple(_type(t) for t in item.get("types") or ()),
            )
        elif kind == "grpc_wire_call":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "grpc_wire_call")
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.wire_calls.append(
                GoWireCall(
                    file,
                    item["line"],
                    item["column"] - 1,
                    item["method"],
                    tuple(item["wires"]),
                    item.get("name_line"),
                    item["name_column"] - 1 if item.get("name_column") else None,
                )
            )
        elif kind == "grpc_server":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "grpc_server")
            if file not in members or key in seen:
                continue
            seen.add(key)
            methods = []
            for element in item.get("elements") or ():
                found = ref(element.get("ref"))
                if found is not None:
                    methods.append((element["key"], found[1], found[2]))
            facts.servers.append(
                GoServer(
                    file,
                    item["line"],
                    item["column"] - 1,
                    item["method"],
                    item.get("declared", ""),
                    _type(item.get("type")),
                    tuple(sorted(set(methods))),
                    item.get("via") == "implements",
                )
            )
        elif kind == "interface_pass":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], kind)
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.interface_passes.append(
                (
                    file,
                    item["line"],
                    item["column"] - 1,
                    ref(item["callee"]),
                    tuple(
                        (
                            ref(a.get("ref")),
                            ref(a["parameter"]),
                            _type(a.get("type")),
                            a.get("index", 0),
                        )
                        for a in item.get("typed") or ()
                    ),
                )
            )
        elif kind == "fill":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "fill")
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.fills.append(
                (
                    file,
                    item["line"],
                    item["column"] - 1,
                    tuple(
                        (
                            ref(a["ref"]),
                            ref(a.get("parameter")),
                            _type(a.get("type")),
                            (relative(a["type"]["file"]), a["type"]["line"])
                            if (a.get("type") or {}).get("file")
                            else None,
                        )
                        for a in item.get("arguments") or ()
                    ),
                )
            )
        elif kind == "pass":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "pass")
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.passes.append(
                GoPass(
                    file,
                    item["line"],
                    item["column"] - 1,
                    ref(item["callee"]),
                    tuple(
                        (ref(a.get("ref")), ref(a.get("parameter")))
                        for a in item.get("arguments") or ()
                    ),
                    tuple(
                        (
                            ref(a.get("ref")),
                            ref(a["parameter"]),
                            _type(a.get("type")),
                            (relative(a["type"]["file"]), a["type"]["line"])
                            if (a.get("type") or {}).get("file")
                            else None,
                            bool(a.get("interface")),
                        )
                        for a in item.get("typed") or ()
                    ),
                    tuple(
                        (
                            ref(g["ref"]),
                            None if g.get("interface") else _type(g.get("type")),
                        )
                        for g in item.get("guards") or ()
                    ),
                )
            )
        elif kind == "alias":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "alias")
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.aliases.append((ref(item["assigned"]), ref(item["operand"])))
        elif kind == "return":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "return")
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.returns.append((ref(item["callee"]), ref(item["operand"])))
        elif kind == "held_call":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "held_call")
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.held_calls.append(
                (ref(item.get("self")), ref(item["callee"]), ref(item.get("assigned")))
            )
        elif kind == "new":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "new")
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.constructors.append(
                GoNew(
                    file,
                    item["line"],
                    item["column"] - 1,
                    _type(item["type"]),
                    item.get("method", ""),
                    ref(item.get("assigned")),
                    ref(item.get("self")),
                )
            )
        elif kind == "signature":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "signature")
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.signatures.append(
                GoSignature(
                    file,
                    item["line"],
                    item["column"] - 1,
                    tuple(dict.fromkeys(_type(t) for t in item["types"])),
                )
            )
        elif kind == "k8s_object":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], item.get("callee"), "object")
            if file not in members or key in seen:
                continue
            seen.add(key)
            literal = item.get("callee") or ""
            if literal:
                at, _, rest = literal.partition(":")
                literal = relative(at) + ":" + rest
            facts.objects.append(
                GoObject(
                    file, item["line"], item["column"] - 1, item["object"], literal
                )
            )
        elif kind == "literal":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "literal")
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.literals.append(
                GoLiteral(
                    file,
                    item["line"],
                    item["column"] - 1,
                    _type(item["type"]),
                    tuple((e["key"], _value(e)) for e in item.get("elements") or ()),
                    tuple(
                        (e["key"], _type(e["type"]))
                        for e in item.get("elements") or ()
                        if e.get("type")
                    ),
                )
            )
        elif kind == "struct":
            file = relative(item["file"])
            key = (file, item["line"], "struct")
            if key in seen:
                continue  # every package is read, not only the members'
            seen.add(key)
            facts.structs.append(
                GoStruct(
                    file,
                    item["line"],
                    item["type"]["name"],
                    tuple(
                        GoField(
                            f["name"],
                            f["line"],
                            bool(f.get("embedded")),
                            tuple(
                                (relative(t["file"]), t["line"], t["name"])
                                for t in f.get("types") or ()
                            ),
                            bool(f.get("interface")),
                        )
                        for f in item.get("fields") or ()
                    ),
                )
            )
        elif kind == "model":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "model")
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.models.append(
                GoModel(
                    file,
                    item["line"],
                    item["column"] - 1,
                    _type(item["type"]),
                    tuple(
                        GoModelField(
                            f["name"],
                            bool(f.get("embedded")),
                            f.get("tag", ""),
                            f["line"],
                            f["column"] - 1,
                            f["kind"],
                            _type(f.get("type")),
                        )
                        for f in item.get("model_fields") or ()
                    ),
                )
            )
        elif kind == "protofile":
            file = relative(item["file"])
            key = (file, item["line"], "protofile")
            if key in seen:
                continue
            seen.add(key)
            facts.proto_files.append(
                GoProtoFile(
                    file,
                    item["line"],
                    base64.b64decode(item.get("raw") or ""),
                    item.get("enums", 0),
                    item.get("message_count", 0),
                    tuple(
                        (relative(t["file"]), t["line"], t["name"])
                        if t and t.get("file")
                        else None
                        for t in item.get("types") or ()
                    ),
                )
            )
        elif kind == "protodependency":
            key = (item["file"], item["line"], "protodependency")
            if key in seen:
                continue
            seen.add(key)
            facts.proto_dependencies.append(
                (
                    item.get("package", ""),
                    item["file"],
                    base64.b64decode(item.get("raw") or ""),
                )
            )
        elif kind == "config_read":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "config_read")
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.config_reads.append(
                GoConfigRead(file, item["line"], item["column"] - 1, item["path"])
            )
        elif kind == "config_value":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "config_value")
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.config_values.append(
                GoConfigRead(file, item["line"], item["column"] - 1, item["path"])
            )
        elif kind == "constant_value":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "constant_value")
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.constant_values.append(
                (file, item["line"], item["column"] - 1, item.get("value", ""))
            )
        elif kind == "constant_items":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "constant_items")
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.constant_items.append(
                (file, item["line"], item["column"] - 1, tuple(item.get("items") or ()))
            )
        elif kind == "method_return":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "method_return")
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.method_returns.append(
                (file, item["line"], item["column"] - 1, ref(item.get("callee")))
            )
        elif kind == "env_value":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "env_value")
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.env_values.append(
                (
                    file,
                    item["line"],
                    item["column"] - 1,
                    item.get("key", ""),
                    item.get("default"),
                    item.get("path") == "call",
                )
            )
        elif kind == "library_env":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], item.get("value"), "library_env")
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.library_env.append(
                (
                    file,
                    item["line"],
                    item["column"] - 1,
                    item.get("package", ""),
                    item.get("value", ""),
                    item.get("path", ""),
                )
            )
        elif kind == "package_env":
            name, functions = facts.package_env.get(item.get("package", ""), ("", {}))
            read = (item.get("value", ""), item.get("path", ""))
            reads = functions.setdefault(item.get("method", ""), ())
            if read not in reads:
                functions[item.get("method", "")] = (*reads, read)
            facts.package_env[item.get("package", "")] = (
                item.get("declared") or name,
                functions,
            )
        elif kind == "field_param":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "field_param")
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.field_params.append(
                (
                    file,
                    item["line"],
                    item["column"] - 1,
                    ref(item.get("callee")),
                    int(item.get("value") or 0),
                )
            )
        elif kind == "jsonrpc_handle":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "jsonrpc", item["key"])
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.jsonrpc_handles.append(
                (file, item["line"], item["column"] - 1, item["key"])
            )
        elif kind == "listen":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "listen", item["key"])
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.listens.append((file, item["line"], item["key"]))
        elif kind == "k8s_metadata":
            file = relative(item["file"])
            key = (
                file,
                item["line"],
                item["column"],
                item["meta_kind"],
                item["key"],
                bool(item.get("writes")),
            )
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.metadata.append(
                GoMetadataUse(
                    file,
                    item["line"],
                    item["column"] - 1,
                    item["meta_kind"],
                    item["key"],
                    bool(item.get("writes")),
                    item.get("constant") or "",
                )
            )
        elif kind == "implements":
            # Declarations of other modules of the repository are written
            # relative to this one ("../store/db.go"); those outside it are
            # dropped.
            def declared(at):
                path = posixpath.normpath(posixpath.join(directory, at["file"]))
                if path.startswith("../") or path == ".." or path.startswith("/"):
                    return None
                return (path, at["line"], at["name"])

            type_, interface = (
                declared(item["implementer"]),
                declared(item["interface"]),
            )
            if type_ is None or interface is None:
                continue
            pairs = []
            for pair in item.get("dispatches") or ():
                ends = declared(pair["from"]), declared(pair["to"])
                if None not in ends:
                    pairs.append(ends)
            facts.implementations.add(
                GoImplements(type_, interface, tuple(sorted(pairs)))
            )
        elif kind == "instance":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "instance")
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.instances.append(
                GoInstance(
                    file,
                    item["line"],
                    item["column"] - 1,
                    _type(item["type"]),
                    item.get("method", ""),
                    tuple(
                        ("parameter", a["parameter"], a.get("index", 0))
                        if a.get("parameter")
                        else ("type", _type(a.get("type")))
                        for a in item.get("type_arguments") or ()
                    ),
                )
            )
        elif kind == "query_builder":
            facts.query_builders.add(item["path"])
        elif kind == "builder_table":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "builder_table", item["value"])
            if file not in members or key in seen:
                continue
            seen.add(key)
            receiver = item.get("receiver")
            facts.builder_tables.append(
                GoBuilderTable(
                    file,
                    item["line"],
                    item["column"] - 1,
                    item["method"],
                    item["declared"],
                    receiver["name"] if receiver else "",
                    item["value"],
                )
            )
        elif kind == "template_execute":
            file = relative(item["file"])
            key = (file, item["line"], item["column"], "execute", item["path"])
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.template_executions.append(
                (file, item["line"], item["column"] - 1, relative(item["path"]))
            )
        elif kind == "template_read":
            file = relative(item["file"])
            declared, _, _ = item["path"].rpartition(":")
            declared_file, _, declared_line = declared.rpartition(":")
            key = (file, item["line"], item["column"], "template", item["path"])
            if key in seen or not declared_line.isdigit():
                continue
            seen.add(key)
            facts.template_reads.append(
                (
                    file,
                    item["line"],
                    item["column"] - 1,
                    (item["type"]["package"], item["type"]["name"]),
                    item["value"],
                    (relative(declared_file), int(declared_line)),
                )
            )
        elif kind == "table_name":
            file = relative(item["file"])
            key = (file, item["line"], "TableName")
            if file not in members or key in seen:
                continue
            seen.add(key)
            facts.table_names.append(
                GoTableName(
                    file,
                    item["line"],
                    item["column"] - 1,
                    item["type"]["package"],
                    item["type"]["name"],
                    relative(item["type"].get("file", "")),
                    item["table"],
                )
            )
    for file in facts.checked & members:
        message = errors.get(posixpath.dirname(file))
        if message is not None:
            facts.partial[file] = message
