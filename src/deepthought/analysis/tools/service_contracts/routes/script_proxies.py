"""Gateway routes a JavaScript or TypeScript server builds in code with
http-proxy-middleware or @fastify/http-proxy.

``createProxyMiddleware(options)`` (``legacyCreateProxyMiddleware``, and
``createProxyMiddleware(context, options)`` before version 3) makes a
middleware that forwards the requests it gets to ``options.target``. Where
it runs is where the server mounts it: ``app.use("/api/users", proxy)`` on
the application object (an Express ``Application`` or a Nest application)
mounts it under ``/api/users``, ``app.use(proxy)`` at the root. Which
calls are the library's and the application's ``use`` is the SCIP index's
to say, and so is the library's version, which decides the path sent on
(the library's documented behaviour):

* version 3 and later forward the path after the mount point:
  ``pathRewrite`` rewrites that path, and ``pathFilter`` (a path prefix or
  a list of them) picks the requests taken;
* earlier versions forward the whole path: ``pathRewrite`` rewrites it,
  and the ``context`` argument (a path prefix or a list of them) picks the
  requests taken.

The target's own path comes first in the path sent. ``pathRewrite`` is read
when it is an object of ``"^/literal/path": "replacement"`` rules or a
function returning its path argument as it is, the request's
``originalUrl``, or ``path.replace(/^\\/literal/, "replacement")``. Any
other rewrite, a filter that is not a literal path, options that are not an
object literal, a middleware mounted on a router (whose own mount the
reader does not follow) or never mounted, are recorded as unread rather
than guessed. A target whose host the source does not fix (an environment
variable) forwards to no named service: the path then picks the route,
with the target's literal path after the unknown text taken as its path.

``register(proxy, {upstream, prefix, rewritePrefix, httpMethods})`` with
@fastify/http-proxy (the module a default import or ``require`` names, or
the package the SCIP index resolves the plugin into) forwards the requests
under ``prefix``, below the prefixes of the Fastify instance it is
registered on, to ``upstream`` with ``prefix`` replaced by
``rewritePrefix``; the path of ``upstream`` is not sent. A prefix with
route parameters, a ``preRewrite`` or ``routes`` option, or an upstream
picked per request (``replyOptions.getUpstream``) is left unread.
"""

import re

from ..values.folding import PLACEHOLDER, Fields, Folder, text
from .gateways import GatewayRoute, GatewayUnread, _segments
from .http import request_target
from ..environment.listeners import LOOPBACK
from deepthought.analysis.adapters.frameworks.ts_rest.contracts import _exported_value

_LIBRARY = "scip-typescript npm http-proxy-middleware "
_FACTORIES = ("createProxyMiddleware().", "legacyCreateProxyMiddleware().")
# The application objects whose ``use`` mounts a middleware at a path of
# the server itself: Express's Application and Nest's application.
# Express declares ``use`` as a property (``#use.``), Nest as a method
# (``#use().``).
_MOUNTS = ("/Application#use.", "/INestApplication#use.", "/INestApplication#use().")
_ROUTER_USE = ("/Router#use.", "/IRouter#use.")
_WRAPPERS = (
    "parenthesized_expression",
    "as_expression",
    "satisfies_expression",
    "non_null_expression",
    "await_expression",
)
_LITERAL_PREFIX = re.compile(r"\^((?:\\?/(?:[A-Za-z0-9_~-]|\\[.-])+)+)(?:\\?/)?")


def _unwrap(node):
    while node is not None and node.type in _WRAPPERS and node.named_children:
        node = node.named_children[0]
    return node


_LOOP_METHODS = ("forEach", "map")
_CALLBACKS = ("arrow_function", "function_expression", "function")


def _loop_callback(node):
    """(callback, iterated value) when the innermost function around
    ``node`` is the callback given first to a ``.forEach`` or ``.map``
    call, else None."""
    current = node.parent
    while current is not None and current.type not in _CALLBACKS + (
        "function_declaration",
        "method_definition",
        "generator_function_declaration",
    ):
        current = current.parent
    if current is None or current.type not in _CALLBACKS:
        return None
    holder = current.parent
    call = holder.parent if holder is not None and holder.type == "arguments" else None
    if (
        call is None
        or call.type != "call_expression"
        or _arguments(call)[:1] != [current]
    ):
        return None
    function = _unwrap(call.child_by_field_name("function"))
    if function is None or function.type != "member_expression":
        return None
    method = function.child_by_field_name("property")
    if method is None or method.text.decode() not in _LOOP_METHODS:
        return None
    return current, function.child_by_field_name("object")


# A ``use`` call's first argument that is text, or may name text (a
# constant, a loop's element): the mount path, when it folds to text.
_TEXT_NODES = ("string", "template_string", "binary_expression")
_PATH_NODES = _TEXT_NODES + ("identifier", "member_expression", "subscript_expression")


def _arguments(call):
    arguments = call.child_by_field_name("arguments")
    if arguments is None or arguments.type != "arguments":
        return []
    return [c for c in arguments.named_children if c.type != "comment"]


def _version(symbol):
    """The library's major version a SCIP symbol names, or None."""
    rest = symbol[len(_LIBRARY) :]
    major = rest.split(".", 1)[0]
    return int(major) if major.isdigit() else None


def _members(obj, content, folder=None):
    """An object literal's members by key. A computed key (``[expr]``) is
    the text ``folder`` folds it to, when it folds to one; otherwise, like
    a spread, it is the None key: the options are not all written."""
    found = {}
    for pair in obj.named_children:
        if pair.type == "pair":
            key = pair.child_by_field_name("key")
            if key is None:
                continue
            name = text(key, content)
            if key.type == "string":
                name = name[1:-1]
            elif key.type == "computed_property_name":
                inner = key.named_children[0] if key.named_children else None
                name = folder.evaluate(inner) if folder and inner else None
                if not isinstance(name, str) or PLACEHOLDER in name:
                    name = None
            found[name] = pair.child_by_field_name("value")
        elif pair.type == "method_definition":
            key = pair.child_by_field_name("name")
            if key is not None:
                found[text(key, content)] = pair
        elif pair.type == "shorthand_property_identifier":
            found[text(pair, content)] = pair
        elif pair.type != "comment":
            # A spread or computed key: the options are not all written.
            found[None] = pair
    return found


def _paths(value):
    """The literal path prefixes a filter value gives, or None."""
    values = value if isinstance(value, list) else [value]
    found = []
    for item in values:
        if not isinstance(item, str) or PLACEHOLDER in item:
            return None
        if not item.startswith("/") or any(c in item for c in "*?{}[]!"):
            return None
        found.append(_segments(item))
    return found


def _filter(node, folder):
    """The literal path prefixes a ``context`` or ``pathFilter`` value
    (a path or a list of paths) gives, or None."""
    node = _unwrap(node)
    if node is not None and node.type == "array":
        items = [c for c in node.named_children if c.type != "comment"]
        return _paths([folder.evaluate(c) for c in items]) if items else None
    return _paths(folder.evaluate(node)) if node is not None else None


def _regex_prefix(pattern):
    """The literal path a ``^/a/b`` pattern matches at the start, as
    segments, or None for any other pattern."""
    match = _LITERAL_PREFIX.fullmatch(pattern)
    if match is None:
        return None
    return _segments(match.group(1).replace("\\", ""))


def _rewrite(node, content, folder, request_path=False):
    """How a ``pathRewrite`` value rewrites the path it is given: a list of
    (literal prefix segments, replacement segments) rules, the first match
    applying; ``"original"`` for a function giving the request's whole
    original URL; ``("constant", segments)`` for a function giving one
    literal path; None when it cannot be read. With ``request_path`` the
    function is given the request, whose ``url`` (or ``path``) is the path
    (express-http-proxy's ``proxyReqPathResolver``); otherwise the path and
    then the request."""
    node = _unwrap(node)
    if node is None:
        return []
    if node.type == "object" and not request_path:
        rules = []
        for key, value in _members(node, content, folder).items():
            if key is None:
                return None
            prefix = _regex_prefix(key)
            replacement = folder.evaluate(value) if value is not None else None
            if (
                prefix is None
                or not isinstance(replacement, str)
                or PLACEHOLDER in replacement
            ):
                return None
            rules.append((prefix, _segments(replacement)))
        for i, (prefix, _) in enumerate(rules):
            for later, _ in rules[i + 1 :]:
                if later[: len(prefix)] == prefix:
                    # A later rule under an earlier one never applies to
                    # the paths it names: first match wins.
                    return None
        return rules
    if node.type not in (
        "arrow_function",
        "function_expression",
        "function",
        "method_definition",
    ):
        return None
    parameters = node.child_by_field_name("parameters") or node.child_by_field_name(
        "parameter"
    )
    if parameters is None:
        return None
    body = _returned(node.child_by_field_name("body"), content)
    if body is None:
        return None
    if body.type in ("string", "template_string"):
        written = folder.evaluate(body)
        if (
            isinstance(written, str)
            and PLACEHOLDER not in written
            and written.startswith("/")
        ):
            return ("constant", _segments(written.split("?", 1)[0]))
    names = [
        text(p.child_by_field_name("pattern") or p, content)
        for p in (
            parameters.named_children
            if parameters.type == "formal_parameters"
            else [parameters]
        )
    ]
    if not names:
        return None
    if request_path:
        paths, request = {f"{names[0]}.url", f"{names[0]}.path"}, names[0]
    else:
        paths, request = {names[0]}, names[1] if len(names) > 1 else None
    if body.type in ("identifier", "member_expression") and text(body, content) in (
        paths
    ):
        return []
    prepended = _prepended(body, paths, content, folder)
    if prepended is not None:
        return [((), prepended)]
    if (
        body.type == "member_expression"
        and request is not None
        and text(body.child_by_field_name("object"), content) == request
        and text(body.child_by_field_name("property"), content) == "originalUrl"
    ):
        return "original"
    if body.type != "call_expression":
        return None
    function = body.child_by_field_name("function")
    if (
        function is None
        or function.type != "member_expression"
        or text(function.child_by_field_name("object"), content) not in paths
        or text(function.child_by_field_name("property"), content) != "replace"
    ):
        return None
    arguments = _arguments(body)
    if len(arguments) != 2 or arguments[0].type != "regex":
        return None
    flags = arguments[0].child_by_field_name("flags")
    if flags is not None:
        return None
    pattern = arguments[0].child_by_field_name("pattern")
    prefix = _regex_prefix(text(pattern, content)) if pattern is not None else None
    replacement = folder.evaluate(arguments[1])
    if prefix is None or not isinstance(replacement, str) or PLACEHOLDER in replacement:
        return None
    return [(prefix, _segments(replacement))]


def _returned(body, content):
    """The expression a function body returns: an expression body, or a
    block whose last statement returns it, before which only declarations
    and calls run (logging); a name declared there with ``const`` stands
    for its value. None for any other body."""
    if body is None or body.type != "statement_block":
        return _unwrap(body)
    statements = [c for c in body.named_children if c.type != "comment"]
    if not statements or statements[-1].type != "return_statement":
        return None
    values = [c for c in statements[-1].named_children if c.type != "comment"]
    if len(values) != 1:
        return None
    constants = {}
    for statement in statements[:-1]:
        if (
            statement.type == "lexical_declaration"
            and text(statement.children[0], content) == "const"
        ):
            for declarator in statement.named_children:
                name = declarator.child_by_field_name("name")
                if name is not None and name.type == "identifier":
                    constants[text(name, content)] = declarator.child_by_field_name(
                        "value"
                    )
        elif not (
            statement.type == "expression_statement"
            and statement.named_children
            and _unwrap(statement.named_children[0]).type == "call_expression"
        ):
            return None
    value = _unwrap(values[0])
    if value is not None and value.type == "identifier":
        value = _unwrap(constants.get(text(value, content), value))
    return value


def _prepended(body, paths, content, folder):
    """The literal path a rewrite puts before the path it is given (one of
    the expressions ``paths``: ``"/x" + path``, `` `/x${path}` ``), as
    segments, or None."""
    if body.type == "binary_expression":
        operator = body.child_by_field_name("operator")
        left = body.child_by_field_name("left")
        right = _unwrap(body.child_by_field_name("right"))
        if (
            operator is None
            or operator.type != "+"
            or right is None
            or text(right, content) not in paths
        ):
            return None
        written = folder.evaluate(left)
    elif body.type == "template_string":
        parts = [c for c in body.named_children if c.type != "comment"]
        if not parts or parts[-1].type != "template_substitution":
            return None
        inner = [c for c in parts[-1].named_children if c.type != "comment"]
        if len(inner) != 1 or text(inner[0], content) not in paths:
            return None
        if any(p.type == "template_substitution" for p in parts[:-1]):
            return None
        written = "".join(text(p, content) for p in parts[:-1])
    else:
        return None
    if not isinstance(written, str) or PLACEHOLDER in written:
        return None
    if not written.startswith("/") or written.endswith("/"):
        return None
    return _segments(written)


def _loopback_port(value):
    """The port of a loopback URL (``http://localhost:3001``), or None."""
    if not isinstance(value, str) or value.startswith(PLACEHOLDER):
        return None
    target = request_target(value)
    return target.port if target.host in LOOPBACK else None


def _target(value):
    """(service or host, path segments) of a ``target`` URL; the host is
    None when the source does not fix it, and the path is then the literal
    text after the unknown part. None when no path can be read."""
    if not isinstance(value, str):
        return None
    if value.startswith(PLACEHOLDER):
        rest = value[len(PLACEHOLDER) :]
        if PLACEHOLDER in rest or (rest and not rest.startswith("/")):
            return None
        return None, _segments(rest.split("?", 1)[0])
    match = re.match(r"(?i)^(?:https?|wss?)://([^/:?#]+)(?::[^/?#]*)?(/[^?#]*)?", value)
    if match is None or PLACEHOLDER in (match.group(2) or ""):
        return None
    host = match.group(1)
    return (None if PLACEHOLDER in host else host.lower()), _segments(
        match.group(2) or ""
    )


# @fastify/http-proxy (and its earlier name): ``register(proxy, {upstream,
# prefix, rewritePrefix, httpMethods})`` forwards the requests under
# ``prefix`` (below the prefixes of the instance it is registered on) to
# ``upstream`` with ``prefix`` replaced by ``rewritePrefix``; the path of
# ``upstream`` is not sent (the library's documented behaviour).
_FASTIFY_PROXIES = ("@fastify/http-proxy", "fastify-http-proxy")
# Options that compute the path or the upstream per request, or change the
# routes taken: such a proxy is left unread.
_FASTIFY_UNREAD = ("preRewrite", "routes")


def _fastify_path(folder, node):
    """Literal segments of a ``prefix``/``rewritePrefix`` value (absent:
    none), or None when not a literal path without parameters."""
    if node is None:
        return ()
    value = folder.evaluate(node)
    if not isinstance(value, str) or PLACEHOLDER in value:
        return None
    if value and not value.startswith("/"):
        return None
    segments = _segments(value)
    if any(s.startswith(":") or "*" in s for s in segments):
        return None
    return segments


def _methods(folder, node):
    """HTTP methods an ``httpMethods`` value (a method or a list) names, or
    None when not literal."""
    node = _unwrap(node)
    if node is not None and node.type == "array":
        values = [folder.evaluate(c) for c in node.named_children]
    else:
        values = [folder.evaluate(node)] if node is not None else []
    if not values or not all(isinstance(v, str) and v.isalpha() for v in values):
        return None
    return tuple(sorted({v.upper() for v in values}))


# express-http-proxy: ``proxy(host, options)`` forwards the path after the
# mount point to ``host`` (its own path is not sent), or the path
# ``options.proxyReqPathResolver(req)`` gives (the library's documented
# behaviour).
_EXPRESS_PROXY = "express-http-proxy"
_EXPRESS_PROXY_PACKAGES = ("express-http-proxy",)
_EXPRESS_PROXY_SYMBOLS = tuple(
    f"scip-typescript npm {p} "
    for p in ("express-http-proxy", "@types/express-http-proxy")
)
_UNKNOWN = object()


def _module_binding(root, content, name):
    """The module a module-level name is the default import or the
    ``require`` of, or None."""
    for statement in root.named_children:
        if statement.type == "import_statement":
            source = statement.child_by_field_name("source")
            clause = next(
                (c for c in statement.named_children if c.type == "import_clause"),
                None,
            )
            if source is None or clause is None:
                continue
            if any(
                c.type == "identifier" and text(c, content) == name
                for c in clause.named_children
            ):
                return text(source, content)[1:-1]
        elif statement.type in ("lexical_declaration", "variable_declaration"):
            for declarator in statement.named_children:
                found = declarator.child_by_field_name("name")
                value = _unwrap(declarator.child_by_field_name("value"))
                if (
                    found is None
                    or text(found, content) != name
                    or value is None
                    or value.type != "call_expression"
                ):
                    continue
                function = value.child_by_field_name("function")
                arguments = _arguments(value)
                if (
                    function is not None
                    and text(function, content) == "require"
                    and len(arguments) == 1
                    and arguments[0].type == "string"
                ):
                    return text(arguments[0], content)[1:-1]
    return None


class ProxyRoutes:
    """Reads the http-proxy-middleware gateways of the script ``sources``
    ({file: (tree, content)}); ``indexed`` is ``ScipReferences`` and
    ``externals(file)`` the values imported names of a file take (or
    None)."""

    def __init__(self, sources, indexed, externals=None, resolve=None, fastify=None):
        self.sources = sources
        # FastifyPlugins of the scripts: the register calls and the prefixes
        # of the instances they are made on.
        self.fastify = fastify
        self.indexed = indexed
        self.externals = externals or (lambda file: None)
        # resolve(file, specifier): the repository file a module specifier
        # names, or None.
        self.resolve = resolve

    def _declared(self, file, name):
        """(file, value node) of the module-level const ``name`` of
        ``file`` holds, following an import binding to the module that
        exports it; None when not found."""
        root, content = self.sources[file][0].root_node, self.sources[file][1]
        for statement in root.named_children:
            declaration = statement
            if statement.type == "export_statement":
                declaration = statement.child_by_field_name("declaration")
            if declaration is None or declaration.type not in (
                "lexical_declaration",
                "variable_declaration",
            ):
                continue
            for declarator in declaration.named_children:
                found = declarator.child_by_field_name("name")
                if found is not None and text(found, content) == name:
                    value = _unwrap(declarator.child_by_field_name("value"))
                    return (file, value) if value is not None else None
        if self.resolve is None:
            return None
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
                if part.type == "identifier" and text(part, content) == name:
                    exported = "default"
                elif part.type == "named_imports":
                    for spec in part.named_children:
                        local = spec.child_by_field_name("alias") or (
                            spec.child_by_field_name("name")
                        )
                        if local is not None and text(local, content) == name:
                            exported = text(spec.child_by_field_name("name"), content)
            if exported is None:
                continue
            other = self.resolve(file, text(source, content)[1:-1])
            if other is None or other not in self.sources or other == file:
                return None
            value = _unwrap(_exported_value(self.sources[other], exported))
            if value is not None and value.type == "identifier":
                return self._declared(other, text(value, self.sources[other][1]))
            return (other, value) if value is not None else None
        return None

    def _folder(self, file):
        tree, content = self.sources[file]
        return Folder("typescript", tree.root_node, content, self.externals(file))

    def _iterations(self, file, node):
        """Folders for ``node``: one, of the file, when the function around
        it is not a loop's callback; one per element of the table a
        ``table.forEach(cb)`` / ``.map(cb)`` iterates (an array literal, or
        ``Object.entries``/``keys``/``values`` of an object literal, held
        by a const of the module or one it imports), the callback's first
        parameter taking the element (an entry as ``[key, value]``); None
        for a loop over any other table."""
        found = _loop_callback(node)
        if found is None:
            return [self._folder(file)]
        callback, receiver = found
        elements = self._table(file, receiver)
        if elements is None:
            return None
        folder = self._folder(file)
        return [folder.with_arguments(callback, {0: e}) for e in elements]

    def _table(self, file, node, depth=0):
        """The folded elements a loop over ``node`` takes, or None."""
        node = _unwrap(node)
        if node is None or depth > 3:
            return None
        content = self.sources[file][1]
        if node.type == "identifier":
            declared = self._declared(file, text(node, content))
            if declared is None or declared[1].type not in ("array", "object"):
                return None
            if declared[1].type == "object":
                return None  # iterating an object needs Object.entries
            return self._table(declared[0], declared[1], depth + 1)
        if node.type == "array":
            folder = self._folder(file)
            items = [c for c in node.named_children if c.type != "comment"]
            if any(c.type == "spread_element" for c in items):
                return None
            return [folder.argument(c) for c in items]
        if node.type != "call_expression":
            return None
        function = _unwrap(node.child_by_field_name("function"))
        arguments = _arguments(node)
        if (
            function is None
            or text(function, content)
            not in ("Object.entries", "Object.keys", "Object.values")
            or len(arguments) != 1
        ):
            return None
        table = _unwrap(arguments[0])
        where = file
        if table is not None and table.type == "identifier":
            declared = self._declared(file, text(table, content))
            if declared is None:
                return None
            where, table = declared[0], _unwrap(declared[1])
        if table is None or table.type != "object":
            return None
        members = _members(table, self.sources[where][1])
        if None in members:
            return None  # a spread or computed key
        folder = self._folder(where)
        kind = text(function, content)
        elements = []
        for key, pair in members.items():
            value = (
                pair.child_by_field_name("value")
                if pair.type == "pair"
                else pair  # ``{ name }``
            )
            given = folder.argument(value)
            if kind == "Object.keys":
                elements.append(key)
            elif kind == "Object.values":
                elements.append(given)
            else:
                entry = Fields({"0": key, "1": given})
                elements.append(entry)
        return elements

    def _symbols(self, file, node):
        found = self.indexed.symbols(
            file, node.start_point.row + 1, node.start_point.column
        )
        return found or ()

    def _callee_symbols(self, file, call):
        function = _unwrap(call.child_by_field_name("function"))
        if function is None:
            return ()
        if function.type == "member_expression":
            function = function.child_by_field_name("property")
        return self._symbols(file, function) if function is not None else ()

    def _calls(self):
        for file in sorted(self.sources):
            tree, content = self.sources[file]
            if b"proxy" not in content and b"use(" not in content:
                continue
            stack = [tree.root_node]
            while stack:
                node = stack.pop()
                if node.type == "call_expression":
                    yield file, node
                stack.extend(reversed(node.named_children))

    def read(self):
        """(GatewayRoutes, GatewayUnreads)."""
        factories, mounts, by_value = [], {}, {}
        for file, call in self._calls():
            symbols = self._callee_symbols(file, call)
            factory = next(
                (
                    s
                    for s in symbols
                    if s.startswith(_LIBRARY) and s.endswith(_FACTORIES)
                ),
                None,
            )
            if factory is None and self._express_proxy(file, call, symbols):
                factory = _EXPRESS_PROXY
            if factory is not None:
                factories.append((file, call, factory))
                continue
            routed = any(s.endswith(_ROUTER_USE) for s in symbols)
            if not routed and not any(s.endswith(_MOUNTS) for s in symbols):
                continue
            arguments = [_unwrap(a) for a in _arguments(call)]
            # One folder per element of the route table a loop mounts from,
            # else one: None when the table is not read.
            folders = self._iterations(file, call)
            first = arguments[0] if arguments else None
            for folder in folders if folders is not None else [None]:
                mount, path = (), False
                if first is not None and first.type in _PATH_NODES:
                    value = folder.evaluate(first) if folder is not None else None
                    # Text is the path; a name a loop over a table not read
                    # gives may be one.
                    path = (
                        first.type in _TEXT_NODES
                        or isinstance(value, str)
                        or folders is None
                    )
                    if path:
                        found = _paths(value) if isinstance(value, str) else None
                        mount = found[0] if found and len(found) == 1 else None
                for argument in arguments[1:] if path else arguments:
                    place = None if routed else mount
                    if argument.type == "call_expression":
                        mounts.setdefault((file, argument.id), []).append(
                            (place, folder)
                        )
                    elif argument.type == "identifier":
                        declared = self._declared(
                            file, text(argument, self.sources[file][1])
                        )
                        if declared is not None:
                            key = (declared[0], declared[1].id)
                            by_value.setdefault(key, []).append((place, None))
        routes, unread = [], []
        for file, call, factory in factories:
            line = call.start_point.row + 1
            places = None
            if (file, call.id) in mounts:
                places = mounts[(file, call.id)]
            else:
                # The value a name holds: the call, or a list of middleware
                # holding it.
                value = call
                while value.parent is not None and (
                    value.parent.type in _WRAPPERS or value.parent.type == "array"
                ):
                    value = value.parent
                places = by_value.get((file, value.id))
            if not places:
                unread.append(GatewayUnread(file, line, "proxy_not_mounted"))
                continue
            if any(place is None for place, _ in places):
                unread.append(GatewayUnread(file, line, "proxy_mount_unknown"))
                continue
            # The mounts of one folder (one element of a route table) are
            # read together.
            groups = {}
            for place, folder in places:
                groups.setdefault(id(folder), (folder, []))[1].append(place)
            missed = False
            for folder, mounted in groups.values():
                found = (
                    self._express_routes(file, call, mounted, folder)
                    if factory == _EXPRESS_PROXY
                    else self._routes(file, call, factory, mounted, folder)
                )
                if found is None:
                    missed = True
                else:
                    routes.extend(found)
            if missed:
                unread.append(GatewayUnread(file, line, "proxy_not_read"))
        if self.fastify is not None:
            for file, call, options, prefixes in self.fastify.registrations(
                _FASTIFY_PROXIES
            ):
                if file not in self.sources:
                    continue
                found = self._fastify_routes(file, call, options, prefixes)
                if isinstance(found, str):
                    line = call.start_point.row + 1
                    unread.append(GatewayUnread(file, line, found))
                else:
                    routes.extend(found)
        return routes, unread

    def _fastify_routes(self, file, call, options, prefixes):
        """The gateway routes of a ``register(proxy, options)`` call, or the
        reason it is not read."""
        content = self.sources[file][1]
        options = _unwrap(options)
        if options is None or options.type != "object":
            return "proxy_not_read"
        given = _members(options, content)
        if None in given or "upstream" not in given:
            return "proxy_not_read"
        if any(name in given for name in _FASTIFY_UNREAD):
            # The path or the target is computed per request.
            return "proxy_not_read"
        reply = _unwrap(given.get("replyOptions"))
        if reply is not None and (
            reply.type != "object" or "getUpstream" in _members(reply, content)
        ):
            # ``replyOptions.getUpstream`` picks the upstream per request.
            return "proxy_not_read"
        folder = self._folder(file)
        upstream = folder.evaluate(given["upstream"])
        target = _target(upstream)
        prefix = _fastify_path(folder, given.get("prefix"))
        replacement = _fastify_path(folder, given.get("rewritePrefix"))
        methods = ()
        if "httpMethods" in given:
            methods = _methods(folder, given["httpMethods"])
        if target is None or prefix is None or replacement is None or methods is None:
            return "proxy_not_read"
        if any(PLACEHOLDER in p for p in prefixes):
            return "proxy_mount_unknown"
        line = call.start_point.row + 1
        return [
            GatewayRoute(
                file,
                line,
                "fastify-http-proxy",
                _segments(mount) + prefix,
                replacement,
                target[0],
                methods,
                port=_loopback_port(upstream),
            )
            for mount in prefixes
        ]

    def _express_proxy(self, file, call, symbols):
        """Whether a call is express-http-proxy's ``proxy(host, options)``:
        the SCIP index resolves it into the package (or its types), or the
        name called is the module's default import or ``require``."""
        if any(s.startswith(_EXPRESS_PROXY_SYMBOLS) for s in symbols):
            return True
        function = _unwrap(call.child_by_field_name("function"))
        if function is None or function.type != "identifier":
            return False
        content = self.sources[file][1]
        return (
            _module_binding(
                self.sources[file][0].root_node, content, text(function, content)
            )
            in _EXPRESS_PROXY_PACKAGES
        )

    def _express_options(self, file, node, depth=0):
        """The object literal an options argument is, names, or is returned
        by the one-return module function called there; None if not."""
        node = _unwrap(node)
        if node is None or depth > 3:
            return None
        if node.type == "object":
            return file, node
        content = self.sources[file][1]
        if node.type == "identifier":
            declared = self._declared(file, text(node, content))
            return (
                None
                if declared is None
                else self._express_options(declared[0], declared[1], depth + 1)
            )
        if node.type == "call_expression":
            function = _unwrap(node.child_by_field_name("function"))
            if function is None or function.type != "identifier":
                return None
            declared = self._declared(file, text(function, content))
            if declared is None or declared[1].type not in (
                "arrow_function",
                "function_expression",
                "function",
            ):
                return None
            body = declared[1].child_by_field_name("body")
            if body is not None and body.type == "statement_block":
                returns = [c for c in body.named_children if c.type != "comment"]
                if len(returns) != 1 or returns[0].type != "return_statement":
                    return None
                values = [c for c in returns[0].named_children if c.type != "comment"]
                body = values[0] if len(values) == 1 else None
            body = _unwrap(body)
            if body is None or body.type != "object":
                return None
            return declared[0], body
        return None

    def _express_routes(self, file, call, places, folder=None):
        """express-http-proxy: the host of the first argument (its path is
        not sent), the path after the mount kept unless the options'
        ``proxyReqPathResolver`` rewrites it."""
        folder = folder or self._folder(file)
        arguments = [_unwrap(a) for a in _arguments(call)]
        if not arguments or len(arguments) > 2:
            return None
        host = folder.evaluate(arguments[0])
        if (
            isinstance(host, str)
            and "://" not in host
            and not host.startswith(PLACEHOLDER)
        ):
            host = "http://" + host
        target = _target(host)
        if target is None:
            return None
        resolver = None
        if len(arguments) == 2:
            found = self._express_options(file, arguments[1])
            if found is None:
                return None
            where, options = found
            content = self.sources[where][1]
            for member in options.named_children:
                if member.type == "comment":
                    continue
                key = member.child_by_field_name("key") or member.child_by_field_name(
                    "name"
                )
                name = text(key, content).strip("'\"") if key is not None else None
                if name == "proxyReqPathResolver":
                    resolver = member
                elif name == "filter":
                    # Requests it turns away go on to the next middleware.
                    return None
                elif member.type == "spread_element" or name is None:
                    # Options written elsewhere may set the resolver or a
                    # filter, unless an explicit resolver follows.
                    resolver = _UNKNOWN
            if resolver is _UNKNOWN:
                return None
            if resolver is not None:
                if resolver.type == "pair":
                    resolver = resolver.child_by_field_name("value")
                if where != file:
                    folder = self._folder(where)
                resolver = _rewrite(resolver, content, folder, request_path=True)
                if resolver is None:
                    return None
        rewrite = resolver if resolver is not None else []
        line = call.start_point.row + 1
        found = set()
        for mount in places:
            found.update(found_rules(rewrite, mount, mount))
        return _gateway_routes(
            file, line, "express-http-proxy", found, target[0], _loopback_port(host)
        )

    def _routes(self, file, call, factory, places, folder=None):
        content = self.sources[file][1]
        folder = folder or self._folder(file)
        version = _version(factory)
        whole = version is not None and version < 3
        arguments = [_unwrap(a) for a in _arguments(call)]
        if not arguments or arguments[-1] is None or arguments[-1].type != "object":
            return None
        options = _members(arguments[-1], content)
        if None in options:
            return None
        filters = [()]
        if whole and len(arguments) == 2:
            filters = _filter(arguments[0], folder)
        elif "pathFilter" in options and not whole:
            # Matched against the path the middleware is given; only read at
            # the root, where that is the whole path.
            if any(places):
                return None
            filters = _filter(options["pathFilter"], folder)
        elif len(arguments) != 1:
            return None
        target = _target(
            folder.evaluate(options["target"]) if "target" in options else None
        )
        rewrite = _rewrite(options.get("pathRewrite"), content, folder)
        if filters is None or target is None or rewrite is None:
            return None
        host, base = target
        line = call.start_point.row + 1
        found = set()
        for mount in places:
            # The part of the path before what the rewrite is given: the
            # mount from version 3 on, nothing before.
            given = () if whole else mount
            for kept in filters:
                if kept[: len(mount)] == mount:
                    taken = kept
                elif mount[: len(kept)] == kept:
                    taken = mount
                else:
                    continue
                for prefix, replacement, rest in found_rules(rewrite, given, taken):
                    found.add((prefix, base + replacement, rest))
        return _gateway_routes(
            file,
            line,
            "http-proxy-middleware",
            found,
            host,
            _loopback_port(folder.evaluate(options["target"])),
        )


def _gateway_routes(file, line, kind, found, host, port=None):
    return [
        GatewayRoute(
            file, line, kind, prefix, replacement, host, max_rest=rest, port=port
        )
        for prefix, replacement, rest in sorted(
            found, key=lambda f: (f[0], f[1], -1 if f[2] is None else f[2])
        )
    ]


def found_rules(rewrite, given, taken):
    """(prefix of the whole path, what it becomes, the most segments after
    the prefix or None for any) for the paths under ``taken`` a middleware
    forwards, its rewrite given the path after ``given``: each rule whose
    prefix meets ``taken``, then the path kept as it is where no rule covers
    every path taken. A rewrite giving one literal path takes only
    ``taken`` itself to it."""
    if rewrite == "original":
        return [(taken, taken, None)]
    if isinstance(rewrite, tuple):
        return [(taken, rewrite[1], 0)]
    found, covered = [], False
    for prefix, replacement in rewrite:
        full = given + prefix
        if taken[: len(full)] == full:
            # Every path taken starts with the rule's prefix.
            found.append((taken, replacement + taken[len(full) :], None))
            covered = True
        elif full[: len(taken)] == taken:
            found.append((full, replacement, None))
    if not covered:
        found.append((taken, taken[len(given) :], None))
    return found
