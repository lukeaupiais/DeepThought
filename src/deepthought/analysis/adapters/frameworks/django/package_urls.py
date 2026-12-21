"""URLconfs of installed packages an application includes.

``include("allauth.urls")`` mounts a URLconf a dependency ships. Its module
is read from the installed package's source (``InstalledPackages``), where
no SCIP index runs, so what each name is comes from the module's own
imports: ``path``, ``re_path`` and ``include`` imported from
``django.urls``, ``url`` and ``include`` from ``django.conf.urls``. Its
top-level ``urlpatterns`` (with additions made at the top level or inside
module-level ``if`` blocks, as settings decide at run time) give the
entries; an ``include`` of another installed module by its dotted name is
followed, and a relative one (``.views``) is never a URLconf name. A view
is the package's, so each entry takes every method.
"""

from deepthought.analysis.tools.service_contracts.values.folding import text

_URLS = {
    "django.urls": ("path", "re_path", "include"),
    "django.conf.urls": ("url", "include", "re_path"),
}
_DEPTH = 6


def _parser():
    from deepthought.analysis.tools.tree_sitter.syntax import make_parser

    return make_parser("python", ".py")


def _string(node, content):
    if node is None or node.type != "string":
        return None
    parts = node.named_children
    if any(c.type == "interpolation" for c in parts):
        return None
    contents = [c for c in parts if c.type == "string_content"]
    if len(contents) > 1:
        return None
    return text(contents[0], content) if contents else ""


def _arguments(call):
    arguments = call.child_by_field_name("arguments")
    positional, keywords = [], {}
    for c in arguments.named_children if arguments else ():
        if c.type == "keyword_argument":
            name = c.child_by_field_name("name")
            if name is not None:
                keywords[name.text.decode()] = c.child_by_field_name("value")
        elif c.type != "comment":
            positional.append(c)
    return positional, keywords


def _imports(root, content):
    """{local name: kind} of the Django URL functions the module imports."""
    kinds = {}
    for statement in root.named_children:
        if statement.type != "import_from_statement":
            continue
        module = statement.child_by_field_name("module_name")
        allowed = _URLS.get(text(module, content) if module is not None else "")
        if allowed is None:
            continue
        for child in statement.named_children:
            if child is module:
                continue
            if child.type == "dotted_name":
                name = local = text(child, content)
            elif child.type == "aliased_import":
                name = text(child.child_by_field_name("name"), content)
                local = text(child.child_by_field_name("alias"), content)
            else:
                continue
            if name in allowed:
                kinds[local] = name
    return kinds


def _top_statements(block):
    """Module-level statements, those inside module-level ``if`` blocks
    (nested ones too) included, in order."""
    for statement in block.named_children:
        if statement.type == "if_statement":
            for inner in [statement.child_by_field_name("consequence")] + [
                c.child_by_field_name("body") or c.child_by_field_name("consequence")
                for c in statement.named_children
                if c.type in ("elif_clause", "else_clause")
            ]:
                if inner is not None:
                    yield from _top_statements(inner)
        else:
            yield statement


def package_routes(dotted, packages, seen=None, depth=0):
    """[(segments, name, package file, line)] of the routes the installed
    URLconf module ``dotted`` declares: ``segments`` are the (style,
    pattern) of the entry and of the includes it is reached through inside
    the package, outermost first, style "path" or "regex"; ``name`` is the
    entry's ``name``. None when the module is not installed."""
    seen = set() if seen is None else seen
    if dotted in seen or depth > _DEPTH:
        return []
    found = packages.python_module(dotted)
    if found is None:
        return None
    seen = seen | {dotted}
    relative, content = found
    root = _parser().parse(content).root_node
    kinds = _imports(root, content)
    if not kinds:
        return []
    values = []
    for statement in _top_statements(root):
        if statement.type != "expression_statement" or not statement.named_children:
            continue
        node = statement.named_children[0]
        if node.type in ("assignment", "augmented_assignment"):
            left, right = (
                node.child_by_field_name("left"),
                node.child_by_field_name("right"),
            )
            if left is not None and text(left, content) == "urlpatterns" and right:
                if node.type == "assignment":
                    values = []
                values.append(right)
        elif node.type == "call":
            function = node.child_by_field_name("function")
            if (
                function is not None
                and function.type == "attribute"
                and text(function.child_by_field_name("object"), content)
                == "urlpatterns"
                and text(function.child_by_field_name("attribute"), content)
                in ("append", "extend")
            ):
                values.extend(_arguments(node)[0][:1])

    routes = []

    def entries(node, prefix):
        if node is None:
            return
        if node.type in ("list", "tuple", "list_splat"):
            for element in node.named_children:
                entries(element, prefix)
        elif node.type == "binary_operator":
            entries(node.child_by_field_name("left"), prefix)
            entries(node.child_by_field_name("right"), prefix)
        elif node.type == "call":
            function = node.child_by_field_name("function")
            kind = (
                kinds.get(text(function, content))
                if function is not None and function.type == "identifier"
                else None
            )
            positional, keywords = _arguments(node)
            if kind not in ("path", "re_path", "url") or len(positional) < 2:
                return
            pattern = _string(positional[0], content)
            if pattern is None:
                return
            style = "path" if kind == "path" else "regex"
            target = positional[1]
            inner = (
                target.child_by_field_name("function")
                if target.type == "call"
                else None
            )
            if (
                inner is not None
                and inner.type == "identifier"
                and kinds.get(text(inner, content)) == "include"
            ):
                given, _ = _arguments(target)
                module = _string(given[0], content) if given else None
                if module is not None:
                    below = package_routes(module, packages, seen, depth + 1)
                    for segments, *rest in below or ():
                        routes.append((prefix + [(style, pattern)] + segments, *rest))
                elif given:
                    entries(given[0], prefix + [(style, pattern)])
                return
            name = _string(keywords.get("name"), content)
            routes.append(
                (prefix + [(style, pattern)], name, relative, node.start_point.row + 1)
            )

    for value in values:
        entries(value, [])
    return routes
