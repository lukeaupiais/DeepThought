"""tRPC procedures and the client calls that reach them.

Servers. In a package depending on ``@trpc/server``, a router is a call
with one object literal argument whose values are procedures (a call chain
ending in ``.query(...)``, ``.mutation(...)`` or ``.subscription(...)``),
routers (a name bound to one, in the file or imported from a repository
module), or nested object literals of these (tRPC 11). ``mergeRouters``
calls merge the routers they are given. A router that no other includes is
a root, and its procedures' paths are the keys leading to them joined by
dots (``post.byId``). Over HTTP a query is ``GET {endpoint}/{path}``, a
mutation ``POST {endpoint}/{path}`` and a subscription a ``GET``; the
endpoint is the literal ``endpoint`` option given to an adapter of
``@trpc/server/adapters``, or the path an Express-style ``use`` mounts an
adapter's middleware at, when the repository has exactly one. Without one,
routes keep an unknown base and requests are written without it.

Clients. A tRPC value is a name bound to a call of a function imported from
an ``@trpc/`` package (``createTRPCReact``, ``createTRPCClient``,
``createTRPCContext``...), destructured from one, bound to a call of
another tRPC value (``const trpc = useTRPC()``), or imported from a
repository module that binds one. A call ``x.a.b.useQuery(...)`` (or another
of the client's query, mutation and subscription methods) on a tRPC value
``x`` requests procedure ``a.b``.
"""

from dataclasses import dataclass
import json
import re
from pathlib import PurePosixPath

from deepthought.core.definition_files import in_file
from deepthought.analysis.tools.tree_sitter.syntax import identifier
from deepthought.analysis.tools.service_contracts.values.folding import text
from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from deepthought.analysis.tools.service_contracts.model import HttpRequest, HttpRoute

_KINDS = {"query": "GET", "mutation": "POST", "subscription": "GET"}
_QUERY = frozenset(
    {
        "useQuery",
        "useSuspenseQuery",
        "useInfiniteQuery",
        "useSuspenseInfiniteQuery",
        "usePrefetchQuery",
        "usePrefetchInfiniteQuery",
        "query",
        "queryOptions",
        "infiniteQueryOptions",
        "fetch",
        "fetchInfinite",
        "prefetch",
        "prefetchInfinite",
        "ensureData",
    }
)
_MUTATION = frozenset({"useMutation", "mutate", "mutationOptions"})
_SUBSCRIPTION = frozenset({"useSubscription", "subscribe", "subscriptionOptions"})
_DEPTH = 8
_NEXT_PAGES = re.compile(r"(?:^|/)pages/api/(.+)/\[\w+\]\.[cm]?[jt]sx?$")


def _walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.named_children))


def _string(node, content):
    if node is None or node.type != "string":
        return None
    return text(node, content)[1:-1]


def _arguments(call):
    arguments = call.child_by_field_name("arguments")
    return [
        a
        for a in (arguments.named_children if arguments else ())
        if a.type != "comment"
    ]


def _imports(root, content):
    """{local name: (module, imported name or None for a namespace)}."""
    found = {}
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
                    found[text(item, content)] = (source, "default")
                elif item.type == "namespace_import":
                    for name in item.named_children:
                        found[text(name, content)] = (source, None)
                elif item.type == "named_imports":
                    for spec in item.named_children:
                        if spec.type != "import_specifier":
                            continue
                        name = spec.child_by_field_name("name")
                        alias = spec.child_by_field_name("alias") or name
                        found[text(alias, content)] = (source, text(name, content))
    return found


def _bindings(root, content):
    """{name: (value node, destructured)} of a module's top-level const
    bindings (exported or not)."""
    found = {}
    for node in root.named_children:
        declaration = node
        if node.type == "export_statement":
            declaration = node.child_by_field_name("declaration")
        if declaration is None or declaration.type not in (
            "lexical_declaration",
            "variable_declaration",
        ):
            continue
        for declarator in declaration.named_children:
            if declarator.type != "variable_declarator":
                continue
            name = declarator.child_by_field_name("name")
            value = declarator.child_by_field_name("value")
            if name is None or value is None:
                continue
            if name.type == "identifier":
                found[text(name, content)] = (value, False)
            elif name.type == "object_pattern":
                for item in name.named_children:
                    if item.type == "shorthand_property_identifier_pattern":
                        found[text(item, content)] = (value, True)
                    elif item.type == "pair_pattern":
                        local = item.child_by_field_name("value")
                        if local is not None and local.type == "identifier":
                            found[text(local, content)] = (value, True)
    return found


def _unwrap(node):
    while node is not None and node.type in (
        "as_expression",
        "satisfies_expression",
        "parenthesized_expression",
        "non_null_expression",
    ):
        node = node.named_children[0] if node.named_children else None
    return node


def _callee(call):
    function = call.child_by_field_name("function")
    while function is not None and function.type == "call_expression":
        function = function.child_by_field_name("function")
    return function


def _procedure(node, content):
    """The kind of a procedure chain (``p.input(x).query(fn)``), else None."""
    node = _unwrap(node)
    if node is None or node.type != "call_expression":
        return None
    function = node.child_by_field_name("function")
    if function is None or function.type != "member_expression":
        return None
    return _KINDS.get(text(function.child_by_field_name("property"), content)) and (
        text(function.child_by_field_name("property"), content)
    )


@dataclass
class _Module:
    file: str
    content: bytes
    root: object
    imports: dict
    bindings: dict
    server: bool


def _depends(root, file, package, cache):
    """Whether ``file`` can import ``package``: a manifest of its folder or
    any folder above lists it. Node looks for a package in the
    ``node_modules`` of every folder up from the importing file, so a
    workspace package listing nothing still imports what the workspace
    root installs (hoisted dependencies)."""
    for directory in PurePosixPath(file).parents:
        key = directory.as_posix()
        if key not in cache:
            manifest = root / key / "package.json"
            listed = set()
            if manifest.is_file():
                try:
                    data = json.loads(manifest.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    data = {}
                for field in ("dependencies", "devDependencies", "peerDependencies"):
                    if isinstance(data, dict) and isinstance(data.get(field), dict):
                        listed.update(data[field])
            cache[key] = listed
        if package in cache[key]:
            return True
    return False


class Trpc:
    """The procedures of the repository's tRPC routers, their endpoint, and
    the client calls of each file."""

    def __init__(self, root, sources, resolve):
        """``sources``: (file, content, tree) of JavaScript and TypeScript
        files; ``resolve(file, specifier)``: the repository file a module
        specifier names, else None."""
        self.resolve = resolve
        self.root = root
        self.manifests = {}
        self.sources = {file: (content, tree) for file, content, tree in sources}
        self._modules = {}
        self.routers = {}  # (file, name) -> router entries
        self.endpoints = set()
        for file, (content, _) in self.sources.items():
            if b"trpc" in content.lower():
                self._read_server(self.module(file))
        # A candidate is a router when it has procedures or includes one.
        real = {
            key
            for key, entries in self.routers.items()
            if any(entry[0] == "procedure" for _, entry in self._flat(entries))
        }
        changed = True
        while changed:
            changed = False
            for key, entries in self.routers.items():
                if key not in real and any(r in real for r in self._refs(entries)):
                    real.add(key)
                    changed = True
        self.routers = {k: v for k, v in self.routers.items() if k in real}
        included = {
            ref for entries in self.routers.values() for ref in self._refs(entries)
        }
        self.procedures = {}  # path -> (method, file, node)
        for key in sorted(self.routers):
            if key not in included:
                self._collect(self.routers[key], "", self.procedures, 0)
        self.endpoint = next(iter(self.endpoints)) if len(self.endpoints) == 1 else None
        self.firsts = {path.split(".")[0] for path in self.procedures}

    def module(self, file):
        """The facts of one source file, read when first asked for."""
        if file not in self.sources:
            return None
        if file not in self._modules:
            content, tree = self.sources[file]
            self._modules[file] = _Module(
                file,
                content,
                tree.root_node,
                _imports(tree.root_node, content),
                _bindings(tree.root_node, content),
                _depends(self.root, file, "@trpc/server", self.manifests),
            )
        return self._modules[file]

    def covers(self, file):
        """Whether a file may call procedures: some first path segment of a
        procedure is written as a member in it."""
        if not self.procedures or file not in self.sources:
            return False
        content = self.sources[file][0]
        return any(f".{first}.".encode() in content for first in self.firsts)

    def _router(self, module, node, depth=0):
        """Entries of a router call or object literal: [(key or None for a
        merged router, ("procedure", method, node) | ("ref", file, name) |
        ("nested", entries))], else None when ``node`` is not one."""
        node = _unwrap(node)
        if node is None or depth > _DEPTH:
            return None
        content = module.content
        if node.type == "call_expression":
            arguments = _arguments(node)
            callee = _callee(node)
            factory = self._factory(module, callee, 0)
            if factory is None:
                return None
            if factory == "mergeRouters" and arguments:
                entries = []
                for argument in arguments:
                    ref = self._ref(module, argument)
                    found = (
                        [(None, ref)]
                        if ref is not None
                        else self._router(module, argument, depth + 1)
                    )
                    if found is None:
                        return None
                    entries.extend(found)
                return entries
            if len(arguments) != 1 or arguments[0].type != "object":
                return None
            node = arguments[0]
        if node.type != "object":
            return None
        entries, procedures = [], 0
        for pair in node.named_children:
            if pair.type != "pair":
                if pair.type == "shorthand_property_identifier":
                    ref = self._ref(module, pair)
                    if ref is None:
                        return None
                    entries.append((text(pair, content), ref))
                    continue
                if pair.type == "comment":
                    continue
                return None
            key = text(pair.child_by_field_name("key"), content).strip("'\"`")
            value = pair.child_by_field_name("value")
            kind = _procedure(value, content)
            if kind is not None:
                entries.append((key, ("procedure", _KINDS[kind], value, module.file)))
                procedures += 1
                continue
            ref = self._ref(module, value)
            if ref is not None:
                entries.append((key, ref))
                continue
            nested = self._router(module, value, depth + 1)
            if nested is None or _unwrap(value).type != "object":
                return None
            entries.append((key, ("nested", nested)))
            procedures += 1
        return entries or None

    def _ref(self, module, node):
        node = _unwrap(node)
        if node is None or node.type not in (
            "identifier",
            "shorthand_property_identifier",
        ):
            return None
        name = text(node, module.content)
        if name in module.bindings:
            return ("ref", module.file, name)
        imported = module.imports.get(name)
        if imported is not None and imported[1] not in (None, "default"):
            target = self.resolve(module.file, imported[0])
            if target is not None:
                return ("ref", target, imported[1])
        return None

    def _factory(self, module, callee, depth):
        """ "router" or "mergeRouters" when ``callee`` is tRPC's router or
        mergeRouters (``t.router`` of ``initTRPC...create()``, or a name
        bound or imported as one), else None."""
        if callee is None or depth > _DEPTH:
            return None
        content = module.content
        if callee.type == "member_expression":
            name = text(callee.child_by_field_name("property"), content)
            if name not in ("router", "mergeRouters"):
                return None
            head = callee.child_by_field_name("object")
            while head is not None and head.type in (
                "member_expression",
                "call_expression",
            ):
                head = (
                    head.child_by_field_name("object")
                    if head.type == "member_expression"
                    else head.child_by_field_name("function")
                )
            if head is None or head.type != "identifier":
                return None
            return (
                name
                if self._from_trpc(module, text(head, content), depth + 1)
                else None
            )
        if callee.type != "identifier":
            return None
        name = text(callee, content)
        imported = module.imports.get(name)
        if imported is not None:
            if imported[0].startswith("@trpc/server"):
                return (
                    imported[1] if imported[1] in ("router", "mergeRouters") else None
                )
            target = self.resolve(module.file, imported[0])
            other = self.module(target)
            if other is None or imported[1] not in other.bindings:
                return None
            value = _unwrap(other.bindings[imported[1]][0])
            return self._factory(other, value, depth + 1)
        bound = module.bindings.get(name)
        if bound is None or bound[1]:
            return None
        return self._factory(module, _unwrap(bound[0]), depth + 1)

    def _from_trpc(self, module, name, depth):
        """Whether ``name`` is imported from ``@trpc/server`` or bound to a
        chain rooted at such a name (``t = initTRPC.create()``)."""
        if depth > _DEPTH:
            return False
        imported = module.imports.get(name)
        if imported is not None:
            if imported[0].startswith("@trpc/server"):
                return True
            other = self.module(self.resolve(module.file, imported[0]))
            return (
                other is not None
                and imported[1] not in (None, "default")
                and self._from_trpc(other, imported[1], depth + 1)
            )
        bound = module.bindings.get(name)
        if bound is None:
            return False
        head = _unwrap(bound[0])
        while head is not None and head.type in (
            "member_expression",
            "call_expression",
        ):
            head = (
                head.child_by_field_name("object")
                if head.type == "member_expression"
                else head.child_by_field_name("function")
            )
        return (
            head is not None
            and head.type == "identifier"
            and self._from_trpc(module, text(head, module.content), depth + 1)
        )

    def _read_server(self, module):
        content = module.content
        for name, (value, destructured) in module.bindings.items():
            if destructured or not module.server:
                continue
            entries = self._router(module, value)
            if entries:
                self.routers[(module.file, name)] = entries
        for node in _walk(module.root):
            if node.type == "pair":
                key = text(node.child_by_field_name("key"), content).strip("'\"")
                value = _string(node.child_by_field_name("value"), content)
                if key == "endpoint" and value is not None:
                    call = node.parent.parent if node.parent is not None else None
                    if call is not None and call.type == "arguments":
                        call = call.parent
                    if call is not None and self._adapter(module, call):
                        self.endpoints.add("/" + value.strip("/"))
            elif node.type == "call_expression" and self._adapter(module, node):
                # Next.js's pages/api/<path>/[param] file: the adapter
                # serves the procedure named by the last segment.
                match = _NEXT_PAGES.search(module.file)
                if match:
                    self.endpoints.add("/api/" + match.group(1))
            if node.type == "call_expression":
                function = node.child_by_field_name("function")
                arguments = _arguments(node)
                if (
                    function is not None
                    and function.type == "member_expression"
                    and text(function.child_by_field_name("property"), content) == "use"
                    and len(arguments) >= 2
                    and _string(arguments[0], content) is not None
                    and arguments[-1].type == "call_expression"
                    and self._adapter(module, arguments[-1])
                ):
                    self.endpoints.add("/" + _string(arguments[0], content).strip("/"))

    def _adapter(self, module, call):
        callee = _callee(call)
        if callee is None:
            return False
        head = text(callee, module.content).split(".")[0]
        imported = module.imports.get(head)
        return imported is not None and imported[0].startswith("@trpc/server/adapters")

    def _flat(self, entries):
        for key, entry in entries:
            if entry[0] == "nested":
                yield from self._flat(entry[1])
            else:
                yield key, entry

    def _refs(self, entries):
        for _, entry in self._flat(entries):
            if entry[0] == "ref":
                yield (entry[1], entry[2])

    def _collect(self, entries, prefix, found, depth):
        if depth > _DEPTH:
            return
        for key, entry in entries:
            path = prefix if key is None else (f"{prefix}.{key}" if prefix else key)
            if entry[0] == "procedure":
                found.setdefault(path, (entry[1], entry[2], entry[3]))
            elif entry[0] == "nested":
                self._collect(entry[1], path, found, depth + 1)
            else:
                router = self.routers.get((entry[1], entry[2]))
                if router is not None:
                    self._collect(router, path, found, depth + 1)

    def _client(self, file, name, depth=0):
        """Whether ``name`` in ``file`` is a tRPC value."""
        module = self.module(file)
        if module is None or depth > _DEPTH:
            return False
        imported = module.imports.get(name)
        if imported is not None:
            if imported[0].startswith("@trpc/"):
                return True
            target = self.resolve(file, imported[0])
            return (
                target is not None
                and imported[1] not in (None, "default")
                and self._client(target, imported[1], depth + 1)
            )
        bound = module.bindings.get(name)
        if bound is None:
            return False
        value = _unwrap(bound[0])
        if value is None or value.type not in ("call_expression", "await_expression"):
            return False
        if value.type == "await_expression":
            value = _unwrap(value.named_children[0]) if value.named_children else None
            if value is None or value.type != "call_expression":
                return False
        callee = _callee(value)
        if callee is None or callee.type != "identifier":
            return False
        return self._client(file, text(callee, module.content), depth + 1)

    def route_file_of(self):
        """{file: [(method, path, node)]} of the procedures, by file."""
        found = {}
        for path, (method, node, file) in sorted(self.procedures.items()):
            found.setdefault(file, []).append((method, path, node))
        return found

    def full(self, path):
        return (self.endpoint or "") + "/" + path

    def calls(self, file):
        """(method, procedure path, call node) of the client calls of a file."""
        module = self.module(file)
        if module is None:
            return []
        content = module.content
        found = []
        local_clients = {}
        for node in _walk(module.root):
            if node.type != "call_expression":
                continue
            function = node.child_by_field_name("function")
            if function is None or function.type != "member_expression":
                continue
            terminal = text(function.child_by_field_name("property"), content)
            if terminal in _QUERY or terminal in _SUBSCRIPTION:
                method = "GET"
            elif terminal in _MUTATION:
                method = "POST"
            else:
                continue
            parts, head = [], function.child_by_field_name("object")
            while head is not None and head.type == "member_expression":
                parts.append(text(head.child_by_field_name("property"), content))
                head = head.child_by_field_name("object")
            if head is None or head.type != "identifier" or not parts:
                continue
            name = text(head, content)
            if name not in local_clients:
                local_clients[name] = self._client(file, name) or self._local_client(
                    module, head
                )
            if not local_clients[name]:
                continue
            path = ".".join(reversed(parts))
            if path in self.procedures:
                found.append((method, path, node))
        return found

    def _local_client(self, module, head):
        """A name bound inside a function to a call of a tRPC value
        (``const trpc = useTRPC()`` in a component)."""
        name = text(head, module.content)
        scope = head.parent
        while scope is not None and scope.type not in (
            "function_declaration",
            "arrow_function",
            "function_expression",
            "method_definition",
            "function",
        ):
            scope = scope.parent
        if scope is None:
            return False
        for node in _walk(scope):
            if node.type != "variable_declarator":
                continue
            left = node.child_by_field_name("name")
            value = _unwrap(node.child_by_field_name("value"))
            if (
                left is not None
                and left.type == "identifier"
                and text(left, module.content) == name
                and value is not None
                and value.type == "call_expression"
            ):
                callee = _callee(value)
                return (
                    callee is not None
                    and callee.type == "identifier"
                    and (self._client(module.file, text(callee, module.content)))
                )
        return False


def _innermost(definitions, file, node):
    start = (node.start_point.row + 1, node.start_point.column)
    end = (node.end_point.row + 1, node.end_point.column)
    best = None
    for d in definitions:
        if d.file != file:
            continue
        if (d.line, d.column) <= start and end <= (d.end_line, d.end_column):
            size = (d.end_line - d.line, d.end_column - d.column)
            if best is None or size < best[0]:
                best = (size, d.id)
    return best[1] if best else None


def trpc_routes(trpc, repository_id, definitions):
    routes = []
    by_file = {}
    for d in definitions:
        by_file.setdefault(d.file, []).append(d)
    for file, procedures in trpc.route_file_of().items():
        for method, path, node in procedures:
            full = trpc.full(path)
            routes.append(
                HttpRoute(
                    id=identifier(
                        repository_id, file, f"{method} {full}", "HttpRoute", 0
                    ),
                    file=file,
                    line=node.start_point.row + 1,
                    column=node.start_point.column,
                    handler_id=_innermost(by_file.get(file, ()), file, node),
                    methods=(method,),
                    path=full,
                    framework="trpc",
                    base_unknown=trpc.endpoint is None,
                    # The procedure's resolver is a function literal inside
                    # it: the lines it spans are the handler's.
                    end_line=node.end_point.row + 1,
                )
            )
    return routes


def trpc_requests(trpc, repository_id, file, definitions):
    found, ordinals = [], {}
    own = in_file(definitions, file)
    for method, path, node in trpc.calls(file):
        line = node.start_point.row + 1
        key = f"trpc {line}"
        ordinal = ordinals.get(key, 0)
        ordinals[key] = ordinal + 1
        found.append(
            HttpRequest(
                id=identifier(repository_id, file, key, "HttpRequest", ordinal),
                file=file,
                line=line,
                column=node.start_point.column,
                caller_id=_innermost(own, file, node),
                method=method,
                url=trpc.full(path),
                client="trpc",
            )
        )
    return found


__all__ = ["Trpc", "trpc_routes", "trpc_requests", "PLACEHOLDER"]
