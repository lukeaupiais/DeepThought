"""Django URLconf routes, identified through the scip-python index.

A route is an entry of a URLconf: a call the index resolves to Django's
``path``, ``re_path`` or ``url`` (``django.urls.conf``, ``django.conf.urls``)
whose view is a function or class of the repository (``View.as_view()``
names its class), or an ``include`` of another URLconf module, whose
entries take the include's pattern as their prefix. The URLconf a
settings module names (``ROOT_URLCONF = "site.urls"``) is mounted at
``/``; another no URLconf includes is included where the code does not
fix (a module imported by a computed name), so its routes keep an unknown
base; without such a setting, every URLconf no other includes is mounted
at ``/``. Entries appended or extended onto the module's list at its top level
count. A list handed through a repository function that returns it,
or a sorted copy of it (``sorted(patterns, key=...)``), holds the same
entries. What a name is (Django's ``path`` or a local one, a view of this
repository or a library's) is the index's answer.

Patterns are read the way Django reverses them: a ``path`` route's
``<converter:name>`` is one parameter; a ``re_path``/``url`` regex is read
with Python's own regular expression parser, its named or numbered groups
become parameters, anchors are dropped and an optional or zero-or-more
part is left out, as ``django.utils.regex_helper.normalize`` takes the
shortest form. A regex with any other construct (alternation, a character
class outside a group) is not read. A function view takes every method. A
class-based view (``View.as_view()``) dispatches each method to the
handler named after it: one route per handler, read by
``DrfRouters.view_methods`` from the class, its repository bases and the
Django and DRF generic views among them (a generic view's handler calls
an action such as ``retrieve``, which the class may override). A class
with a base that is none of these takes every method, as before.

Routes a Django REST framework router registers (``include(router.urls)``)
come from ViewSet actions and are read by ``drf_routers``.
"""

import re

from deepthought.analysis.tools.tree_sitter.syntax import identifier
from deepthought.analysis.adapters.frameworks.django_rest_framework.routers import (
    DrfRouters,
)
from deepthought.analysis.tools.service_contracts.values.folding import (
    Folder,
    name_at,
    text,
)
from deepthought.analysis.tools.service_contracts.routes.http import (
    ANY_METHOD,
    PLACEHOLDER,
    join_paths,
    regex_path,
)
from deepthought.analysis.tools.service_contracts.model import HttpRoute, Unread
from deepthought.analysis.tools.service_contracts.installed import NO_PACKAGES

from .package_urls import package_routes

_DJANGO = re.compile(
    r"^scip-python python [Dd]jango \S+ `django\.(?:urls\.conf|conf\.urls)`/"
    r"(path|re_path|url|include)(?:\(\))?\.$"
)
_CONVERTER = re.compile(r"<(?:[^>:]+:)?[^>]+>")


def _route_path(kind, pattern):
    if kind == "path":
        return _CONVERTER.sub("{var}", pattern)
    return regex_path(pattern)


def _module_file(module, files):
    """The analysed file a dotted URLconf module names: the longest
    directory suffix of the repository that holds it."""
    parts = module.split(".")
    for candidate in ("/".join(parts) + ".py", "/".join(parts) + "/__init__.py"):
        found = sorted(
            f for f in files if f == candidate or f.endswith("/" + candidate)
        )
        if len(found) == 1:
            return found[0]
    return None


def _call_name(call, content):
    function = call.child_by_field_name("function")
    if function is None:
        return None
    if function.type == "attribute":
        return function.child_by_field_name("attribute")
    return function if function.type == "identifier" else None


def django_routes(
    python_sources,
    references,
    definitions,
    repository_id,
    router_of=None,
    packages=NO_PACKAGES,
):
    """(routes, unread) of the Django URLconfs among ``python_sources``
    ((coverage, content, tree) of each file), through the ``references``
    of the SCIP indexes. ``definitions`` are the parsed declarations, for
    linking a route to its view; ``packages`` the installed packages, whose
    URLconfs an ``include`` of a module the repository does not hold
    mounts (``package_urls``)."""
    by_site = {}
    for d in definitions:
        by_site.setdefault((d.file, d.line, d.symbol), []).append(d)
    files = {coverage.file for coverage, _, _ in python_sources}
    source_of = {coverage.file: content for coverage, content, _ in python_sources}
    entries, unread = {}, []
    drf = DrfRouters(python_sources, references, by_site, regex_path)

    def django_kind(file, call, content):
        name = _call_name(call, content)
        if name is None or not references.covers(file):
            return None
        for symbol in references.symbols(
            file, name.start_point.row + 1, name.start_point.column
        ):
            match = _DJANGO.match(symbol)
            if match:
                return match.group(1)
        return None

    def view_of(file, node):
        """The repository declaration a view argument names."""
        if node.type == "call":
            function = node.child_by_field_name("function")
            if (
                function is not None
                and function.type == "attribute"
                and function.child_by_field_name("attribute") is not None
                and text(function.child_by_field_name("attribute"), content_of[file])
                == "as_view"
            ):
                node = function.child_by_field_name("object")
            else:
                return None
        if node.type == "attribute":
            node = node.child_by_field_name("attribute")
        if node is None or node.type != "identifier":
            return None
        for defined_in, line, column in (
            references.definition_sites(
                file, node.start_point.row + 1, node.start_point.column
            )
            or ()
        ):
            # The name the definition is declared under: an import may bind
            # it to another (``from views import health as health_view``).
            name = name_at(source_of.get(defined_in), line, column)
            found = by_site.get((defined_in, line, name), ())
            if len(found) == 1:
                return found[0]
        return None

    def urlconf_of(file, node):
        """The other analysed file whose module-level ``urlpatterns`` the
        name at ``node`` refers to, per the index, or None."""
        line, column = node.start_point.row + 1, node.start_point.column
        if not any(
            symbol.endswith("`/urlpatterns.")
            for symbol in references.symbols(file, line, column)
        ):
            return None
        found = {
            defined_in
            for defined_in, _, _ in references.definition_sites(file, line, column)
            or ()
            if defined_in != file and defined_in in files
        }
        return found.pop() if len(found) == 1 else None

    trees = {coverage.file: tree for coverage, _, tree in python_sources}

    def handed_through(file, call):
        """The argument of ``call`` a repository function returns, as
        itself or a sorted copy (``return sorted(patterns, key=...)``), or
        None."""
        name = _call_name(call, source_of[file])
        arguments = call.child_by_field_name("arguments")
        positional = [
            c
            for c in (arguments.named_children if arguments else ())
            if c.type not in ("keyword_argument", "comment")
        ]
        if name is None or not positional or not references.covers(file):
            return None
        for defined_in, line, _ in (
            references.definition_sites(
                file, name.start_point.row + 1, name.start_point.column
            )
            or ()
        ):
            function = _function_at(trees.get(defined_in), line)
            index = (
                None
                if function is None
                else _returned_parameter(
                    defined_in, function, source_of[defined_in], references
                )
            )
            if index is not None and index < len(positional):
                return positional[index]
        return None

    roots = {
        root
        for coverage, content, tree in python_sources
        if b"ROOT_URLCONF" in content
        for module in _root_urlconfs(tree, content)
        for root in [_module_file(module, files)]
        if root is not None
    }

    content_of, app_names = {}, {}
    for coverage, content, tree in python_sources:
        if b"urlpatterns" not in content:
            continue
        file = coverage.file
        content_of[file] = content
        folder = Folder("python", tree.root_node, content)
        # Module-level bindings of names to lists of entries, in order
        # (``urlpatterns += [...]``, ``urlpatterns.append(entry)`` and
        # ``.extend([...])`` add to the list).
        bound = {}
        for statement in tree.root_node.named_children:
            if statement.type != "expression_statement" or not statement.named_children:
                continue
            assignment = statement.named_children[0]
            added = _list_addition(assignment, content)
            if added is not None:
                bound.setdefault(added[0], []).append(
                    (statement.end_byte, False, added[1])
                )
                continue
            if assignment.type not in ("assignment", "augmented_assignment"):
                continue
            left = assignment.child_by_field_name("left")
            right = assignment.child_by_field_name("right")
            if left is None or left.type != "identifier" or right is None:
                continue
            bound.setdefault(text(left, content), []).append(
                (statement.end_byte, assignment.type == "assignment", right)
            )

        # The application namespace the URLconf declares (``app_name``),
        # which names its routes for ``reverse("app:name")``.
        declared = [
            folder.evaluate(value)
            for _, assigned, value in bound.get("app_name", ())
            if assigned
        ]
        if len(declared) == 1 and declared[0] and PLACEHOLDER not in declared[0]:
            app_names[file] = declared[0]

        def values_at(name, position, bound=bound):
            """The values ``name`` is bound to where the code at
            ``position`` runs: its last assignment before it and the
            additions since."""
            values = []
            for end, assigned, value in bound.get(name, ()):
                if end > position:
                    break
                values = [value] if assigned else values + [value]
            return values

        def entries_of(node, prefix, depth, file=file, content=content, folder=folder):
            if depth > 8 or node is None:
                return
            if node.type in ("list", "tuple"):
                for element in node.named_children:
                    yield from entries_of(element, prefix, depth + 1)
            elif node.type == "binary_operator":
                yield from entries_of(
                    node.child_by_field_name("left"), prefix, depth + 1
                )
                yield from entries_of(
                    node.child_by_field_name("right"), prefix, depth + 1
                )
            elif node.type == "list_splat":
                for element in node.named_children:
                    yield from entries_of(element, prefix, depth + 1)
            elif node.type == "identifier":
                name = text(node, content)
                if name in bound:
                    for value in values_at(name, node.start_byte):
                        yield from entries_of(value, prefix, depth + 1)
                    return
                # A name imported from another URLconf: its ``urlpatterns``
                # are mounted here, as an ``include`` of that module.
                child = urlconf_of(file, node)
                if child is not None:
                    yield ("include", prefix, child, node, None, file, None)
            elif node.type == "attribute" and drf.is_urls(file, node):
                for path, view, call, methods, site in drf.routes_of(file, node):
                    yield (
                        "view",
                        prefix + path,
                        view,
                        call,
                        methods,
                        site,
                        "django-rest-framework",
                    )
            elif node.type == "call":
                through = (
                    None
                    if django_kind(file, node, content) is not None
                    else handed_through(file, node)
                )
                if through is not None:
                    yield from entries_of(through, prefix, depth + 1)
                else:
                    yield from entry(node, prefix, depth)

        def entry(node, prefix, depth, file=file, content=content, folder=folder):
            if django_kind(file, node, content) not in ("path", "re_path", "url"):
                return
            arguments = node.child_by_field_name("arguments")
            positional = [
                c
                for c in (arguments.named_children if arguments else ())
                if c.type not in ("keyword_argument", "comment")
            ]
            if len(positional) < 2:
                return
            kind = text(_call_name(node, content), content)
            line = node.start_point.row + 1
            pattern = folder.evaluate(positional[0])
            path = (
                None
                if PLACEHOLDER in pattern
                else _route_path("path" if kind == "path" else "regex", pattern)
            )
            target = positional[1]
            if (
                target.type == "call"
                and django_kind(file, target, content) == "include"
            ):
                included = target.child_by_field_name("arguments")
                first = [
                    c
                    for c in (included.named_children if included else ())
                    if c.type not in ("keyword_argument", "comment")
                ]
                if path is None:
                    # Mounted at a pattern the code does not fix: the
                    # included entries keep an unknown base.
                    path = PLACEHOLDER
                if first and first[0].type == "string":
                    module = folder.evaluate(first[0])
                    child = _module_file(module, files)
                    installed = (
                        package_routes(module, packages) if child is None else None
                    )
                    if installed is not None:
                        # A URLconf an installed package ships: its routes
                        # are served through this include.
                        yield (
                            "package",
                            prefix + path,
                            (module.partition(".")[0], installed),
                            node,
                            None,
                            file,
                            "django",
                        )
                    elif child is None:
                        unread.append(
                            Unread(file, line, "route", "include_not_resolved")
                        )
                    else:
                        yield ("include", prefix + path, child, node, None, file, None)
                elif first:
                    patterns = first[0]
                    if patterns.type == "tuple" and patterns.named_children:
                        patterns = patterns.named_children[0]
                    found = list(entries_of(patterns, prefix + path, depth + 1))
                    if not found:
                        unread.append(
                            Unread(file, line, "route", "include_not_resolved")
                        )
                    yield from found
                return
            if path is None:
                unread.append(Unread(file, line, "route", "path_not_literal"))
                return
            view = view_of(file, target)
            if view is None:
                unread.append(Unread(file, line, "route", "view_not_resolved"))
                return
            mapping = _viewset_actions(target, content)
            if view.kind != "Class":
                handlers = None
            elif mapping:
                handlers = drf.view_actions(view, mapping)
            else:
                handlers = drf.view_methods(view)
            if not handlers:
                yield ("view", prefix + path, view, node, None, file, "django")
                return
            # A class-based view: each HTTP method goes to its handler.
            by_handler = {}
            for http, handler in sorted(handlers.items()):
                handler = handler or view
                by_handler.setdefault(handler.id, (handler, []))[1].append(http)
            for handler, verbs in by_handler.values():
                methods = (ANY_METHOD,) if ANY_METHOD in verbs else tuple(verbs)
                yield ("view", prefix + path, handler, node, methods, file, "django")

        found = []
        for value in values_at("urlpatterns", len(content)):
            found.extend(entries_of(value, "", 0))
        if found:
            entries[file] = found

    parents = {}
    for file, found in entries.items():
        for kind, path, child, node, *_ in found:
            if kind == "include":
                namespace = _keyword_string(
                    _include_call(node), "namespace", content_of[file]
                )
                parents.setdefault(child, []).append((file, path, namespace))

    def mounts(file, active):
        """(path prefix, namespace prefix) pairs the URLconf is mounted
        under."""
        own = app_names.get(file)
        if file not in parents:
            # Not the root URLconf and included nowhere the code fixes.
            outer = {PLACEHOLDER} if roots and file not in roots else {""}
            return {(o, f"{own}:" if own else "") for o in outer}
        found = set()
        for parent, path, namespace in parents[file]:
            if parent in active:
                continue
            namespace = namespace or own
            for outer, spaces in mounts(parent, active | {file}):
                found.add(
                    (outer + path, spaces + (f"{namespace}:" if namespace else ""))
                )
        return found

    routes, ordinals = [], {}
    for file in sorted(entries):
        outer = sorted(mounts(file, frozenset({file})))
        for kind, path, view, node, methods, site, framework in entries[file]:
            if kind == "package":
                package, installed = view
                namespace = _keyword_string(
                    _include_call(node), "namespace", content_of[site]
                )
                for segments, name, declared, declared_line in installed:
                    below = [_route_path(style, p) for style, p in segments]
                    if None in below:
                        continue
                    for prefix, spaces in outer:
                        written = prefix + path + "".join(below)
                        base_unknown = PLACEHOLDER in written
                        if base_unknown:
                            written = written.rpartition(PLACEHOLDER)[2]
                        full = join_paths("/" + written)
                        key = f"{ANY_METHOD} {full} {package}"
                        ordinal = ordinals.get((site, key), 0)
                        ordinals[(site, key)] = ordinal + 1
                        named = spaces + (f"{namespace}:" if namespace else "")
                        routes.append(
                            HttpRoute(
                                id=identifier(
                                    repository_id, site, key, "HttpRoute", ordinal
                                ),
                                file=site,
                                line=node.start_point.row + 1,
                                column=node.start_point.column,
                                handler_id=None,
                                methods=(ANY_METHOD,),
                                path=full,
                                framework=framework,
                                base_unknown=base_unknown,
                                base_written=base_unknown,
                                registered_name=(
                                    None if name is None else named + name
                                ),
                                package=package,
                                package_file=f"{declared}:{declared_line}",
                            )
                        )
                continue
            if kind != "view":
                continue
            methods = methods or (ANY_METHOD,)
            name = (
                _keyword_string(node, "name", content_of[site])
                if framework == "django" and site in content_of
                else None
            )
            for prefix, spaces in outer:
                written = prefix + path
                base_unknown = PLACEHOLDER in written
                if base_unknown:
                    written = written.rpartition(PLACEHOLDER)[2]
                full = join_paths("/" + written)
                key = f"{','.join(methods)} {full}"
                ordinal = ordinals.get((site, key), 0)
                ordinals[(site, key)] = ordinal + 1
                routes.append(
                    HttpRoute(
                        id=identifier(repository_id, site, key, "HttpRoute", ordinal),
                        file=site,
                        line=node.start_point.row + 1,
                        column=node.start_point.column,
                        handler_id=view.id,
                        methods=methods,
                        path=full,
                        framework=framework,
                        base_unknown=base_unknown,
                        base_written=base_unknown,
                        registered_name=None if name is None else spaces + name,
                    )
                )
    unread.extend(
        Unread(f, line, "route", reason) for f, line, reason in sorted(set(drf.unread))
    )
    return routes, unread


def _include_call(node):
    """The ``include(...)`` call a ``path()`` entry mounts, else None."""
    if node is None or node.type != "call":
        return None
    arguments = node.child_by_field_name("arguments")
    positional = [
        c
        for c in (arguments.named_children if arguments else ())
        if c.type not in ("keyword_argument", "comment")
    ]
    if len(positional) > 1 and positional[1].type == "call":
        return positional[1]
    return None


def _keyword_string(call, keyword, content):
    """The string literal given to ``keyword`` in ``call``, else None."""
    arguments = None if call is None else call.child_by_field_name("arguments")
    for argument in arguments.named_children if arguments else ():
        if argument.type != "keyword_argument":
            continue
        key, value = (
            argument.child_by_field_name("name"),
            argument.child_by_field_name("value"),
        )
        if key is None or text(key, content) != keyword or value is None:
            continue
        parts = [] if value.type != "string" else value.named_children
        if [c.type for c in parts] == ["string_start", "string_content", "string_end"]:
            return text(parts[1], content)
        return None
    return None


def _list_addition(call, content):
    """(name, value added) of ``name.append(entry)`` or
    ``name.extend(entries)``, or None."""
    if call.type != "call":
        return None
    function = call.child_by_field_name("function")
    if function is None or function.type != "attribute":
        return None
    holder = function.child_by_field_name("object")
    method = function.child_by_field_name("attribute")
    arguments = call.child_by_field_name("arguments")
    values = [
        c
        for c in (arguments.named_children if arguments else ())
        if c.type not in ("keyword_argument", "comment")
    ]
    if (
        holder is None
        or holder.type != "identifier"
        or method is None
        or text(method, content) not in ("append", "extend")
        or len(values) != 1
    ):
        return None
    return text(holder, content), values[0]


def _root_urlconfs(tree, content):
    """The dotted modules a settings module's top-level ``ROOT_URLCONF``
    assignments name."""
    for statement in tree.root_node.named_children:
        if statement.type != "expression_statement" or not statement.named_children:
            continue
        assignment = statement.named_children[0]
        left = assignment.child_by_field_name("left")
        right = assignment.child_by_field_name("right")
        if (
            assignment.type == "assignment"
            and left is not None
            and text(left, content) == "ROOT_URLCONF"
            and right is not None
            and right.type == "string"
        ):
            value = _string(right, content)
            if value:
                yield value


def _function_at(tree, line):
    """The function definition whose name is on ``line`` (1-based)."""
    if tree is None:
        return None
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type == "function_definition":
            name = node.child_by_field_name("name")
            if name is not None and name.start_point.row + 1 == line:
                return node
        if node.start_point.row + 1 <= line <= node.end_point.row + 1:
            stack.extend(node.named_children)
    return None


# Python's builtins returning a sequence of the items they are given.
_COPIES = re.compile(
    r"^scip-python python python-stdlib \S+ builtins/(?:sorted|list|tuple)(?:#|\(\)\.)$"
)


def _returned_parameter(file, function, content, references):
    """The position of the parameter every return of ``function`` gives
    back, as itself or a copy a builtin makes (``sorted(p, key=...)``), or
    None."""
    parameters = function.child_by_field_name("parameters")
    names = []
    for parameter in parameters.named_children if parameters else ():
        if parameter.type == "identifier":
            names.append(text(parameter, content))
        elif parameter.type in (
            "typed_parameter",
            "default_parameter",
            "typed_default_parameter",
        ):
            first = parameter.named_children[0] if parameter.named_children else None
            name = parameter.child_by_field_name("name") or first
            names.append(text(name, content) if name is not None else None)
        else:
            names.append(None)
    returned, stack = set(), [function.child_by_field_name("body")]
    while stack:
        node = stack.pop()
        if node is None or node.type in (
            "function_definition",
            "lambda",
            "class_definition",
        ):
            continue
        if node.type != "return_statement":
            stack.extend(node.named_children)
            continue
        value = node.named_children[0] if node.named_children else None
        if value is not None and value.type == "call":
            callee = value.child_by_field_name("function")
            arguments = value.child_by_field_name("arguments")
            first = [
                c
                for c in (arguments.named_children if arguments else ())
                if c.type not in ("keyword_argument", "comment")
            ]
            symbols = (
                references.symbols(
                    file, callee.start_point.row + 1, callee.start_point.column
                )
                if callee is not None and callee.type == "identifier"
                else ()
            )
            value = (
                first[0]
                if first and any(_COPIES.match(s) for s in symbols or ())
                else None
            )
        if value is None or value.type != "identifier":
            return None
        returned.add(text(value, content))
    if len(returned) != 1:
        return None
    name = returned.pop()
    return names.index(name) if name in names else None


def _viewset_actions(target, content):
    """{HTTP method: action} of a ViewSet's ``as_view({"get": "list"})``
    (the actions a DRF ViewSet binds each method to), when every key and
    value is a plain string literal; None for any other view argument."""
    if target.type != "call":
        return None
    arguments = target.child_by_field_name("arguments")
    given = [
        c
        for c in (arguments.named_children if arguments else ())
        if c.type != "comment"
    ]
    if len(given) != 1:
        return None
    actions = given[0]
    if actions.type == "keyword_argument":
        if text(actions.child_by_field_name("name"), content) != "actions":
            return None
        actions = actions.child_by_field_name("value")
    if actions is None or actions.type != "dictionary":
        return None
    mapping = {}
    for pair in actions.named_children:
        if pair.type == "comment":
            continue
        if pair.type != "pair":
            return None
        key, value = (
            _string(pair.child_by_field_name(side), content)
            for side in ("key", "value")
        )
        if key is None or value is None:
            return None
        mapping[key.upper()] = value
    return mapping or None


def _string(node, content):
    """The text of a plain string literal (no interpolation), or None."""
    if node is None or node.type != "string":
        return None
    parts = [c for c in node.named_children if c.type == "string_content"]
    if any(c.type == "interpolation" for c in node.named_children) or len(parts) > 1:
        return None
    return text(parts[0], content) if parts else ""
