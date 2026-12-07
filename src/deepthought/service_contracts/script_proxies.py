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

from .folding import PLACEHOLDER, Folder, text
from .gateways import GatewayRoute, GatewayUnread, _segments
from .ts_rest import _exported_value

_LIBRARY = "scip-typescript npm http-proxy-middleware "
_FACTORIES = ("createProxyMiddleware().", "legacyCreateProxyMiddleware().")
# The application objects whose ``use`` mounts a middleware at a path of
# the server itself: Express's Application and Nest's application.
_MOUNTS = ("/Application#use.", "/INestApplication#use.")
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


def _members(obj, content):
    found = {}
    for pair in obj.named_children:
        if pair.type == "pair":
            key = pair.child_by_field_name("key")
            if key is None:
                continue
            name = text(key, content)
            if key.type == "string":
                name = name[1:-1]
            found[name] = pair.child_by_field_name("value")
        elif pair.type == "method_definition":
            key = pair.child_by_field_name("name")
            if key is not None:
                found[text(key, content)] = pair
        elif pair.type == "shorthand_property_identifier":
            found[text(pair, content)] = pair
        else:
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


def _rewrite(node, content, folder):
    """How a ``pathRewrite`` value rewrites the path it is given: a list of
    (literal prefix segments, replacement segments) rules, the first match
    applying; ``"original"`` for a function giving the request's whole
    original URL; None when it cannot be read."""
    node = _unwrap(node)
    if node is None:
        return []
    if node.type == "object":
        rules = []
        for key, value in _members(node, content).items():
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
    if node.type not in ("arrow_function", "function_expression", "function"):
        return None
    parameters = node.child_by_field_name("parameters") or node.child_by_field_name(
        "parameter"
    )
    if parameters is None:
        return None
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
    body = node.child_by_field_name("body")
    if body is not None and body.type == "statement_block":
        statements = [c for c in body.named_children if c.type != "comment"]
        if len(statements) != 1 or statements[0].type != "return_statement":
            return None
        values = [c for c in statements[0].named_children if c.type != "comment"]
        body = values[0] if len(values) == 1 else None
    body = _unwrap(body)
    if body is None:
        return None
    if body.type == "identifier" and text(body, content) == names[0]:
        return []
    prepended = _prepended(body, names[0], content, folder)
    if prepended is not None:
        return [((), prepended)]
    if (
        body.type == "member_expression"
        and len(names) > 1
        and text(body.child_by_field_name("object"), content) == names[1]
        and text(body.child_by_field_name("property"), content) == "originalUrl"
    ):
        return "original"
    if body.type != "call_expression":
        return None
    function = body.child_by_field_name("function")
    if (
        function is None
        or function.type != "member_expression"
        or text(function.child_by_field_name("object"), content) != names[0]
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


def _prepended(body, name, content, folder):
    """The literal path a rewrite puts before its path argument
    (``"/x" + path``, `` `/x${path}` ``), as segments, or None."""
    if body.type == "binary_expression":
        operator = body.child_by_field_name("operator")
        left = body.child_by_field_name("left")
        right = _unwrap(body.child_by_field_name("right"))
        if (
            operator is None
            or operator.type != "+"
            or right is None
            or right.type != "identifier"
            or text(right, content) != name
        ):
            return None
        written = folder.evaluate(left)
    elif body.type == "template_string":
        parts = [c for c in body.named_children if c.type != "comment"]
        if not parts or parts[-1].type != "template_substitution":
            return None
        inner = [c for c in parts[-1].named_children if c.type != "comment"]
        if len(inner) != 1 or text(inner[0], content) != name:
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
            if b"http-proxy-middleware" not in content and b"use(" not in content:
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
            if factory is not None:
                factories.append((file, call, factory))
                continue
            routed = any(s.endswith(_ROUTER_USE) for s in symbols)
            if not routed and not any(s.endswith(_MOUNTS) for s in symbols):
                continue
            arguments = [_unwrap(a) for a in _arguments(call)]
            mount = ()
            if arguments and arguments[0].type in ("string", "template_string"):
                folder = self._folder(file)
                path = _paths(folder.evaluate(arguments[0]))
                mount = path[0] if path and len(path) == 1 else None
                arguments = arguments[1:]
            for argument in arguments:
                place = None if routed else mount
                if argument.type == "call_expression":
                    mounts[(file, argument.id)] = place
                elif argument.type == "identifier":
                    declared = self._declared(
                        file, text(argument, self.sources[file][1])
                    )
                    if declared is not None:
                        key = (declared[0], declared[1].id)
                        by_value.setdefault(key, []).append(place)
        routes, unread = [], []
        for file, call, factory in factories:
            line = call.start_point.row + 1
            places = None
            if (file, call.id) in mounts:
                places = [mounts[(file, call.id)]]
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
            if None in places:
                unread.append(GatewayUnread(file, line, "proxy_mount_unknown"))
                continue
            found = self._routes(file, call, factory, places)
            if found is None:
                unread.append(GatewayUnread(file, line, "proxy_not_read"))
            else:
                routes.extend(found)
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
        target = _target(folder.evaluate(given["upstream"]))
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
            )
            for mount in prefixes
        ]

    def _routes(self, file, call, factory, places):
        content = self.sources[file][1]
        folder = self._folder(file)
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
                for prefix, replacement in found_rules(rewrite, given, taken):
                    found.add((prefix, base + replacement))
        return [
            GatewayRoute(file, line, "http-proxy-middleware", prefix, replacement, host)
            for prefix, replacement in sorted(found)
        ]


def found_rules(rewrite, given, taken):
    """(prefix of the whole path, what it becomes) for the paths under
    ``taken`` a middleware forwards, its rewrite given the path after
    ``given``: each rule whose prefix meets ``taken``, then the path kept as
    it is where no rule covers every path taken."""
    if rewrite == "original":
        return [(taken, taken)]
    found, covered = [], False
    for prefix, replacement in rewrite:
        full = given + prefix
        if taken[: len(full)] == full:
            # Every path taken starts with the rule's prefix.
            found.append((taken, replacement + taken[len(full) :]))
            covered = True
        elif full[: len(taken)] == taken:
            found.append((full, replacement))
    if not covered:
        found.append((taken, taken[len(given) :]))
    return found
