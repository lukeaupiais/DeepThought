"""ts-rest routes: the contract a server implements gives each handler its
HTTP method and path.

A ts-rest contract is an object of routes, ``{method: "GET", path:
"/posts/:id", ...}``, made with the ``router`` of ``initContract()`` from
``@ts-rest/core``; a key holding another contract nests it, and the
``pathPrefix`` option of ``router`` prefixes every path below it. A server
implements a contract with ``router(contract, implementation)`` of a server
package of ts-rest (``initServer()`` of ``@ts-rest/express`` or
``@ts-rest/fastify``, ``tsr`` of ``@ts-rest/serverless``): each key of the
implementation that holds a function handles the contract's route of that
key, and a key holding an object implements the nested contract.

Which functions are ts-rest's, and where a contract named in another module
is declared, is the SCIP index's to say (``ScipReferences``): the reader
follows names, member reads and imports to their definitions, so a contract
split over files and packages is read whole. A contract or implementation
built any other way (a spread, a computed key, a value from a call of
another function) is not followed.
"""

from deepthought.analysis.tools.service_contracts.values.folding import text

_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
_DEPTH = 24
_WRAPPERS = (
    "parenthesized_expression",
    "as_expression",
    "satisfies_expression",
    "non_null_expression",
)


def _is_route_maker(symbol):
    """A function returning the route object it is given, with its method
    and path: @hono/zod-openapi's ``createRoute``."""
    return symbol.startswith("scip-typescript npm @hono/zod-openapi ") and (
        symbol.endswith(("/createRoute.", ":createRoute."))
    )


def _is_core_router(symbol):
    return symbol.startswith("scip-typescript npm @ts-rest/core ") and (
        symbol.endswith(":router.") or symbol.endswith("#router().")
    )


# ts-rest packages that serve no routes: the contract and client core, the
# query-library clients and the OpenAPI document generator.
_NOT_SERVERS = ("core", "react-query", "vue-query", "solid-query", "open-api")


def _is_server(symbol):
    if not symbol.startswith("scip-typescript npm @ts-rest/"):
        return False
    package = symbol.split(" ", 3)[2]
    # Major-version packages carry a suffix: @ts-rest/react-query-v5.
    name = package.split("/", 1)[1]
    return not any(name == n or name.startswith(n + "-") for n in _NOT_SERVERS)


def _unwrap(node):
    while node is not None and node.type in _WRAPPERS and node.named_children:
        node = node.named_children[0]
    return node


def _arguments(call):
    arguments = call.child_by_field_name("arguments")
    if arguments is None or arguments.type != "arguments":
        return []
    return [c for c in arguments.named_children if c.type != "comment"]


def _key(pair, content):
    """The name of an object literal member: ``a: ...``, ``"a": ...``,
    a method ``a() {}`` or shorthand ``a``."""
    if pair.type == "shorthand_property_identifier":
        return text(pair, content)
    name = pair.child_by_field_name("key") or pair.child_by_field_name("name")
    if name is None:
        return None
    if name.type in ("property_identifier", "identifier"):
        return text(name, content)
    if name.type == "string":
        return text(name, content)[1:-1]
    return None


def _members(obj, content):
    """{key: (member node, value node)} of an object literal; the value of a
    method is the method, of shorthand ``a`` the identifier."""
    found = {}
    for pair in obj.named_children:
        key = _key(pair, content)
        if key is None:
            continue
        if pair.type == "pair":
            found[key] = (pair, pair.child_by_field_name("value"))
        elif pair.type in ("method_definition", "shorthand_property_identifier"):
            found[key] = (pair, pair)
    return found


def _exported_value(source, exported):
    """The expression a module exports as ``exported`` ("default" for
    ``export default``): the exported expression, a const's initializer, or
    the local name an ``export { a as b }`` list exports."""
    root, content = source[0].root_node, source[1]
    for statement in root.named_children:
        if statement.type != "export_statement":
            continue
        value = statement.child_by_field_name("value")
        if exported == "default" and value is not None:
            return value
        declaration = statement.child_by_field_name("declaration")
        if declaration is not None and declaration.type == "lexical_declaration":
            for declarator in declaration.named_children:
                name = declarator.child_by_field_name("name")
                if name is not None and text(name, content) == exported:
                    return declarator.child_by_field_name("value")
        for clause in statement.named_children:
            if clause.type != "export_clause":
                continue
            for spec in clause.named_children:
                name = spec.child_by_field_name("name")
                alias = spec.child_by_field_name("alias") or name
                if name is not None and text(alias, content) == exported:
                    return name
    return None


def _declared_value(name):
    """The value a definition gives: a const's initializer, or the expression
    an ``export default`` statement exports."""
    node = name
    while node is not None and node.type not in (
        "variable_declarator",
        "export_statement",
        "program",
    ):
        node = node.parent
    if node is None or node.type == "program":
        return None
    if node.type == "variable_declarator":
        if node.child_by_field_name("name") != name:
            return None
        return node.child_by_field_name("value")
    return node.child_by_field_name("value")


class TsRest:
    """Reads ts-rest server routes; ``sources`` maps each script file to
    (tree, content) and ``indexed`` is ``ScipReferences``."""

    def __init__(self, sources, indexed, resolve=None):
        self.sources = sources
        self.indexed = indexed
        # resolve(file, specifier): the repository file a module specifier
        # names, or None.
        self.resolve = resolve
        # {file: {router key: full prefixes}} of mounted Express routers
        # (``web.compose_express_prefixes``), set once they are composed.
        self.mounts = {}
        self._mounted = None

    # -- the index --------------------------------------------------------

    def _symbols(self, file, node):
        found = self.indexed.symbols(
            file, node.start_point.row + 1, node.start_point.column
        )
        return found or ()

    def _definition(self, file, node):
        """The node naming the one definition the index gives for ``node``,
        with its file; None when there is not exactly one in the sources."""
        sites = self.indexed.definition_sites(
            file, node.start_point.row + 1, node.start_point.column
        )
        sites = [s for s in sites or () if s[0] in self.sources]
        if len(sites) != 1:
            return None
        other, line, column = sites[0]
        root = self.sources[other][0].root_node
        found = root.descendant_for_point_range((line - 1, column), (line - 1, column))
        return (other, found) if found is not None else None

    # -- contracts --------------------------------------------------------

    def _contract(self, file, node, prefix="", depth=0):
        """(file, object literal node, path prefix) of the contract
        ``node`` gives, or (file, None, (method, path)) for one route;
        None when not followed."""
        node = _unwrap(node)
        if node is None or depth > _DEPTH:
            return None
        content = self.sources[file][1]
        if node.type == "object":
            members = _members(node, content)
            if "method" in members and "path" in members:
                method = members["method"][1]
                path = members["path"][1]
                if (
                    method is None
                    or path is None
                    or method.type != "string"
                    or path.type not in ("string", "template_string")
                ):
                    return None
                verb = text(method, content)[1:-1].upper()
                written = text(path, content)[1:-1]
                if verb not in _METHODS or "${" in written:
                    return None
                return file, None, (verb, prefix + written)
            return file, node, prefix
        if node.type == "call_expression":
            function = node.child_by_field_name("function")
            named = (
                function.child_by_field_name("property")
                if function is not None and function.type == "member_expression"
                else function
            )
            given = _arguments(node)
            if (
                named is not None
                and given
                and any(_is_route_maker(s) for s in self._symbols(file, named))
            ):
                return self._contract(file, given[0], prefix, depth + 1)
            if function is None or function.type != "member_expression":
                return None
            name = function.child_by_field_name("property")
            if not any(_is_core_router(s) for s in self._symbols(file, name)):
                return None
            given = _arguments(node)
            if not given:
                return None
            added = ""
            if len(given) > 1 and _unwrap(given[1]).type == "object":
                option = _members(_unwrap(given[1]), content).get("pathPrefix")
                if option is not None:
                    value = option[1]
                    if value is None or value.type != "string":
                        return None
                    added = text(value, content)[1:-1]
            return self._contract(file, given[0], prefix + added, depth + 1)
        if node.type == "member_expression":
            # A member the index resolves to its own definition: an export
            # read through a namespace import (``routes.getUser``).
            found = self._definition(file, node.child_by_field_name("property"))
            if (
                found is not None
                and found[1].parent is not None
                and found[1].parent.type == "variable_declarator"
            ):
                value = _declared_value(found[1])
                if value is not None:
                    return self._contract(found[0], value, prefix, depth + 1)
            outer = self._contract(
                file, node.child_by_field_name("object"), prefix, depth + 1
            )
            if outer is None or outer[1] is None:
                return None
            other, obj, outer_prefix = outer
            member = _members(obj, self.sources[other][1]).get(
                text(node.child_by_field_name("property"), content)
            )
            if member is None or member[1] is None:
                return None
            return self._value(other, member[1], outer_prefix, depth + 1)
        if node.type == "identifier":
            return self._value(file, node, prefix, depth + 1)
        return None

    def _value(self, file, node, prefix, depth):
        """The contract a name or a member's value gives: a shorthand member
        or a name is followed to its definition (a const, an import)."""
        if node.type not in ("identifier", "shorthand_property_identifier"):
            return self._contract(file, node, prefix, depth)
        found = self._definition(file, node)
        if found is None:
            # A default import or a renamed one, which the index names with
            # a symbol local to the importing file: the module it names.
            return self._imported(
                file, text(node, self.sources[file][1]), prefix, depth
            )
        other, name = found
        value = _declared_value(name)
        if value is None:
            return None
        return self._contract(other, value, prefix, depth)

    def _imported(self, file, local, prefix, depth):
        """The contract the import binding ``local`` of ``file`` names:
        the default export or named export of the module it imports."""
        if self.resolve is None or depth > _DEPTH:
            return None
        root, content = self.sources[file][0].root_node, self.sources[file][1]
        for statement in root.named_children:
            if statement.type != "import_statement":
                continue
            source = statement.child_by_field_name("source")
            clause = next(
                (c for c in statement.named_children if c.type == "import_clause"),
                None,
            )
            if source is None or clause is None:
                continue
            exported = None
            for part in clause.named_children:
                if part.type == "identifier" and text(part, content) == local:
                    exported = "default"
                elif part.type == "named_imports":
                    for spec in part.named_children:
                        if spec.type != "import_specifier":
                            continue
                        name = spec.child_by_field_name("name")
                        alias = spec.child_by_field_name("alias") or name
                        if text(alias, content) == local:
                            exported = text(name, content)
            if exported is None:
                continue
            other = self.resolve(file, text(source, content)[1:-1])
            if other is None or other not in self.sources:
                return None
            value = _exported_value(self.sources[other], exported)
            if value is None:
                return None
            if value.type == "identifier":
                return self._value(other, value, prefix, depth + 1)
            return self._contract(other, value, prefix, depth + 1)
        return None

    def route_object(self, file, node):
        """(method, path) of the one route object ``node`` gives, as a
        contract route is read: an object literal ``{method, path}``, a
        call of a function returning the object it is given, or a name or
        member followed to its declaration; None when not one route."""
        if self.indexed is None or not self.indexed.covers(file):
            return None
        found = self._contract(file, node)
        if found is None or found[1] is not None:
            return None
        return found[2]

    # -- servers ----------------------------------------------------------

    def _serves(self, file, function):
        """Whether ``x.router`` is a ts-rest server's: the index gives
        ``router`` or ``x`` (a call of initServer(), a name bound to one, or
        an imported server object) a symbol of a ts-rest server package."""
        named = function.child_by_field_name("property")
        if any(_is_server(s) for s in self._symbols(file, named)):
            return True
        if text(named, self.sources[file][1]) != "router":
            return False
        owner = _unwrap(function.child_by_field_name("object"))
        if owner is not None and owner.type == "call_expression":
            owner = owner.child_by_field_name("function")
        if owner is None or owner.type not in ("identifier", "member_expression"):
            return False
        named = (
            owner.child_by_field_name("property")
            if owner.type == "member_expression"
            else owner
        )
        if any(_is_server(s) for s in self._symbols(file, named)):
            return True
        if owner.type != "identifier":
            return False
        found = self._definition(file, owner)
        if found is None:
            return False
        other, name = found
        declarator = name.parent
        if declarator is None or declarator.type != "variable_declarator":
            return False
        value = _unwrap(declarator.child_by_field_name("value"))
        if value is None or value.type != "call_expression":
            return False
        called = value.child_by_field_name("function")
        if called is not None and called.type == "member_expression":
            called = called.child_by_field_name("property")
        return called is not None and any(
            _is_server(s) for s in self._symbols(other, called)
        )

    def routes(self, file, call):
        """[(member node, handler node, method, path)] of the routes a call
        of a ts-rest server implements: ``router(contract, implementation)``
        of a server object, or a server package's function taking the
        contract and its implementation (``createNextHandler``,
        ``createLambdaHandler``, ``tsRestHandler``, ...); None when the call
        is not one."""
        function = _unwrap(call.child_by_field_name("function"))
        if (
            function is None
            or function.type not in ("member_expression", "identifier")
            or self.indexed is None
            or not self.indexed.covers(file)
        ):
            return None
        given = _arguments(call)
        if len(given) < 2:
            return None
        if function.type == "identifier":
            if not any(_is_server(s) for s in self._symbols(file, function)):
                return None
        elif not self._serves(file, function):
            return None
        implementation = _unwrap(given[1])
        if implementation is None or implementation.type != "object":
            # An implementation built elsewhere (``router(...)`` passed on
            # to ``createExpressEndpoints``) is read where it is built.
            return None
        contract = self._contract(file, given[0])
        if contract is None:
            return []
        found = []
        self._implemented(file, implementation, contract, found, 0)
        mounted = self._endpoints()
        return [
            (member, value, method, path, mounted.get(leaf, ("",)))
            for member, value, method, path, leaf in found
        ]

    # -- mounts -----------------------------------------------------------

    def _endpoints(self):
        """{contract route: sorted prefixes} of the routes a server
        package's function mounts on an Express app or router: a call
        given the contract first, the implementation second and the app
        third (``createExpressEndpoints(contract, router, app)``) adds each
        route of the contract under the prefixes the app is mounted at. A
        contract route is (file, start byte) of its value in the contract
        that declares it."""
        if self._mounted is not None:
            return self._mounted
        from deepthought.analysis.tools.service_contracts.values.folding import Folder
        from deepthought.analysis.tools.service_contracts.routes.web import router_key

        found = {}
        for file, (tree, content) in self.sources.items():
            if b"@ts-rest/" not in content or self.indexed is None:
                continue
            if not self.indexed.covers(file):
                continue
            folder = None
            stack = [tree.root_node]
            while stack:
                node = stack.pop()
                stack.extend(node.named_children)
                if node.type != "call_expression":
                    continue
                given = _arguments(node)
                function = _unwrap(node.child_by_field_name("function"))
                if (
                    len(given) < 3
                    or function is None
                    or function.type != "identifier"
                    or _unwrap(given[2]).type != "identifier"
                    or not any(_is_server(s) for s in self._symbols(file, function))
                ):
                    continue
                contract = self._contract(file, given[0])
                if contract is None:
                    continue
                if folder is None:
                    folder = Folder("javascript", tree.root_node, content)
                key = router_key(folder, _unwrap(given[2]), content)
                prefixes = self.mounts.get(file, {}).get(key, [""])
                leaves = set()
                self._leaves(contract, leaves, 0)
                for leaf in leaves:
                    found.setdefault(leaf, set()).update(prefixes)
        self._mounted = {leaf: tuple(sorted(p)) for leaf, p in found.items()}
        return self._mounted

    def _leaves(self, contract, leaves, depth):
        other, obj, prefix = contract
        if obj is None or depth > _DEPTH:
            return
        for _, target in _members(obj, self.sources[other][1]).values():
            if target is None:
                continue
            nested = self._value(other, target, prefix, depth + 1)
            if nested is None:
                continue
            if nested[1] is None:
                leaves.add((other, target.start_byte))
            else:
                self._leaves(nested, leaves, depth + 1)

    def _implemented(self, file, implementation, contract, found, depth):
        if implementation.type != "object" or contract[1] is None or depth > _DEPTH:
            return
        content = self.sources[file][1]
        other, obj, prefix = contract
        routes = _members(obj, self.sources[other][1])
        for key, (member, value) in _members(implementation, content).items():
            if key not in routes or value is None:
                continue
            target = routes[key][1]
            if target is None:
                continue
            nested = self._value(other, target, prefix, depth + 1)
            if nested is None:
                continue
            value = _unwrap(value)
            if nested[1] is None and value.type == "object":
                # A route given with its options: {middleware, handler}.
                handler = _members(value, content).get("handler")
                if handler is None or handler[1] is None:
                    continue
                value = _unwrap(handler[1])
            if nested[1] is None:
                if value.type in (
                    "arrow_function",
                    "function_expression",
                    "function",
                    "method_definition",
                    "identifier",
                    "shorthand_property_identifier",
                ):
                    method, path = nested[2]
                    found.append(
                        (member, value, method, path, (other, target.start_byte))
                    )
            elif value.type == "object":
                self._implemented(file, value, nested, found, depth + 1)
