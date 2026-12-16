"""GraphQL root fields that Python servers resolve: Strawberry, Graphene and
Ariadne.

Strawberry and Graphene build the schema from classes, and the schema call
says which class is which root: ``strawberry.Schema(query=Query,
mutation=Mutation)``, ``graphene.Schema(query=Query, ...)`` (Strawberry's
federation ``Schema`` too). The root class's fields, and those of the
classes it inherits from (``class Query(UsersQuery, PostsQuery)``), are its
root fields. A class or base named in another module is followed to its
definition as the scip-python index resolves the name; Strawberry's
``merge_types(name, (A, B))`` merges the fields of its classes.

- Strawberry: a method decorated ``field``, ``mutation``, ``subscription``
  or ``connection`` of ``strawberry`` (or ``strawberry_django`` and the
  other ``strawberry`` packages), and an attribute assigned one of those
  calls (``x: T = strawberry.field(resolver=f)``) or only annotated.
- Graphene: an attribute assigned a call (``users = graphene.List(User)``,
  ``create_user = CreateUser.Field()``), except ``Meta``. Its resolver is
  the ``resolve_<name>`` method of the class or a base, else the
  ``resolver=`` function, else a mutation class's ``mutate``.

Both libraries name a field by converting its Python name to camel case
(their ``to_camel_case``: ``all_users`` is ``allUsers``) unless the schema
turns that off (``auto_camelcase=False``, ``auto_camel_case=False``); a
literal ``name=`` overrides it.

- Ariadne: ``@query.field("name")`` and ``query.set_field("name", fn)`` on a
  name bound to ``QueryType()``, ``MutationType()``, ``SubscriptionType()``
  or ``ObjectType("Query")`` (and the other roots); its schema text in
  ``gql("...")`` declares fields.

Root fields belong to the server of the file's project (``scope``).
"""

from ..values.folding import Folder, text
from .graphql import GraphqlDeclaration, GraphqlResolver, schema_fields
from ..model import Unread
from ..routes.web import _Context, _python_imports, _python_origin, _walk

_SCHEMAS = {
    "strawberry.Schema": "strawberry",
    "strawberry.federation.Schema": "strawberry",
    "strawberry.schema.Schema": "strawberry",
    "graphene.Schema": "graphene",
    "graphene.types.schema.Schema": "graphene",
}
_OPERATIONS = (("query", "Query"), ("mutation", "Mutation"))
_OPERATIONS += (("subscription", "Subscription"),)
_STRAWBERRY_FIELDS = frozenset({"field", "mutation", "subscription", "connection"})
_MERGE_TYPES = "strawberry.tools.merge_types"
_ARIADNE_ROOTS = {
    "ariadne.QueryType": "Query",
    "ariadne.MutationType": "Mutation",
    "ariadne.SubscriptionType": "Subscription",
}
_ARIADNE_OBJECT = "ariadne.ObjectType"
_ARIADNE_GQL = "ariadne.gql"


def to_camel_case(name):
    """Graphene's and Strawberry's ``to_camel_case``: ``a_b`` is ``aB``; a
    doubled underscore keeps one; leading underscores stay."""
    stripped = name.lstrip("_")
    leading = name[: len(name) - len(stripped)]
    parts = stripped.split("_")
    return (
        leading
        + parts[0]
        + "".join(part.capitalize() if part else "_" for part in parts[1:])
    )


def _keywords(arguments, content):
    found, positional = {}, []
    for child in arguments.named_children if arguments is not None else ():
        if child.type == "keyword_argument":
            found[text(child.child_by_field_name("name"), content)] = (
                child.child_by_field_name("value")
            )
        elif child.type != "comment":
            positional.append(child)
    return found, positional


def _camel_off(call, content):
    """Whether a schema call turns camel case off anywhere in its
    arguments (``auto_camelcase=False``, ``StrawberryConfig(auto_camel_case=
    False)`` or ``{"auto_camel_case": False}``)."""
    for node in _walk(call.child_by_field_name("arguments")):
        if node.type == "keyword_argument":
            key = text(node.child_by_field_name("name"), content)
            value = node.child_by_field_name("value")
        elif node.type == "pair":
            key = text(node.child_by_field_name("key"), content).strip("'\"")
            value = node.child_by_field_name("value")
        else:
            continue
        if key in ("auto_camelcase", "auto_camel_case") and value.type == "false":
            return True
    return False


class PythonGraphql:
    def __init__(self, sources, indexed, repository_id, definitions):
        """``sources`` {file: (tree, content)} are the analyzed Python
        files, ``indexed`` the run's ``ScipReferences`` (or None)."""
        self.sources = sources
        self.indexed = indexed
        self.repository_id = repository_id
        self.definitions = definitions
        self.imports = {}
        self.contexts = {}
        self.splat_bases = []
        self.classes = {}  # (file, line, column of the name) -> class node
        self.top_classes = {}  # (file, name) -> class node, defined once
        for file, (tree, content) in sources.items():
            if not any(
                key in content for key in (b"strawberry", b"graphene", b"ariadne")
            ):
                continue
            counts = {}
            for node in _walk(tree.root_node):
                if node.type != "class_definition":
                    continue
                name = node.child_by_field_name("name")
                self.classes[
                    (file, name.start_point.row + 1, name.start_point.column)
                ] = node
                if node.parent is not None and node.parent.type in (
                    "module",
                    "decorated_definition",
                ):
                    key = (file, text(name, content))
                    counts[key] = counts.get(key, 0) + 1
                    self.top_classes[key] = node
            for key, count in counts.items():
                if count > 1:
                    del self.top_classes[key]

    def _imports(self, file):
        if file not in self.imports:
            tree, content = self.sources[file]
            self.imports[file] = _python_imports(tree.root_node, content)
        return self.imports[file]

    def _context(self, file):
        if file not in self.contexts:
            tree, content = self.sources[file]
            self.contexts[file] = _Context(
                tree, content, self.repository_id, file, self.definitions, "python"
            )
        return self.contexts[file]

    def _handler(self, file, node):
        """The definition id of a function or method node of ``file``."""
        context = self._context(file)
        found = context.definition_of(node)
        if found is None and node.parent is not None:
            if node.parent.type == "decorated_definition":
                found = context.definition_of(node.parent)
        return found

    def _class(self, file, node):
        """(file, class node) a name or attribute of ``file`` refers to."""
        if node is None:
            return None
        _, content = self.sources[file]
        if node.type == "identifier":
            local = self.top_classes.get((file, text(node, content)))
            if local is not None:
                return file, local
            target = node
        elif node.type == "attribute":
            target = node.child_by_field_name("attribute")
        else:
            return None
        if self.indexed is None:
            return None
        sites = self.indexed.definition_sites(
            file, target.start_point.row + 1, target.start_point.column
        )
        found = {
            (defined, self.classes[(defined, line, column)])
            for defined, line, column in sites or ()
            if (defined, line, column) in self.classes
        }
        return next(iter(found)) if len(found) == 1 else None

    def _function(self, file, node):
        """The handler id of a function a name of ``file`` refers to."""
        if node is None or node.type not in ("identifier", "attribute"):
            return None
        tree, content = self.sources[file]
        if node.type == "identifier":
            for child in tree.root_node.named_children:
                if child.type == "decorated_definition":
                    child = child.child_by_field_name("definition")
                if child.type == "function_definition" and text(
                    child.child_by_field_name("name"), content
                ) == text(node, content):
                    return self._handler(file, child)
        return None

    def _members(self, file, node):
        """(name, statement node) of a class body's direct members."""
        _, content = self.sources[file]
        body = node.child_by_field_name("body")
        for statement in body.named_children if body is not None else ():
            inner = statement
            if statement.type == "decorated_definition":
                inner = statement.child_by_field_name("definition")
            if inner.type in ("function_definition", "class_definition"):
                yield text(inner.child_by_field_name("name"), content), statement
            elif statement.type == "expression_statement":
                assignment = statement.named_children[0]
                if assignment.type != "assignment":
                    continue
                left = assignment.child_by_field_name("left")
                if left.type == "identifier":
                    yield text(left, content), assignment

    def _lineage(self, file, node, seen=None):
        """(file, class node) of the class and every class it inherits
        from that the index or the file resolves, nearest first."""
        seen = set() if seen is None else seen
        if (file, node.id) in seen:
            return []
        seen.add((file, node.id))
        found = [(file, node)]
        bases = node.child_by_field_name("superclasses")
        for base in bases.named_children if bases is not None else ():
            if base.type == "list_splat":
                # class Query(*plugin_queries): bases known only at run time.
                self.splat_bases.append(
                    Unread(file, base.start_point.row + 1, "graphql", "bases_not_read")
                )
                continue
            resolved = self._class(file, base)
            if resolved is not None:
                found += self._lineage(*resolved, seen)
        return found

    def _roots(self, file, value):
        """(file, class node) of a schema argument: a class, or
        ``merge_types(name, (A, B))``; None when not resolved."""
        if value is None:
            return None
        _, content = self.sources[file]
        if value.type == "call":
            origin = _python_origin(
                value.child_by_field_name("function"), self._imports(file), content
            )
            if origin != _MERGE_TYPES:
                return None
            _, positional = _keywords(value.child_by_field_name("arguments"), content)
            if len(positional) < 2 or positional[1].type not in ("tuple", "list"):
                return None
            found = []
            for item in positional[1].named_children:
                resolved = self._class(file, item)
                if resolved is None:
                    return None
                found.append(resolved)
            return found
        resolved = self._class(file, value)
        if resolved is None and value.type == "identifier":
            # Root = merge_types(...): a name bound once at the top level.
            tree, _ = self.sources[file]
            bound = [
                statement.named_children[0].child_by_field_name("right")
                for statement in tree.root_node.named_children
                if statement.type == "expression_statement"
                and statement.named_children[0].type == "assignment"
                and text(
                    statement.named_children[0].child_by_field_name("left"), content
                )
                == text(value, content)
            ]
            if len(bound) == 1 and bound[0] is not None and bound[0].type == "call":
                return self._roots(file, bound[0])
        return None if resolved is None else [resolved]

    def _strawberry_origin(self, file, node):
        """Whether ``node`` (a decorator or callee) is a Strawberry field
        maker; the call node when it is called."""
        _, content = self.sources[file]
        call = node if node.type == "call" else None
        function = node.child_by_field_name("function") if call else node
        origin = _python_origin(function, self._imports(file), content) or ""
        if origin.split(".")[0].startswith("strawberry") and (
            origin.rsplit(".", 1)[-1] in _STRAWBERRY_FIELDS
        ):
            return True, call
        return False, None

    def _named(self, file, call, python_name, camel):
        """The field name: a literal ``name=`` of the call, else the
        Python name (camel-cased unless turned off); None if not literal."""
        _, content = self.sources[file]
        if call is not None:
            keywords, _ = _keywords(call.child_by_field_name("arguments"), content)
            if "name" in keywords:
                value = keywords["name"]
                if value.type != "string":
                    return None
                return Folder(
                    "python", self.sources[file][0].root_node, content
                ).evaluate(value)
        return to_camel_case(python_name) if camel else python_name

    def _strawberry_fields(self, lineage, camel):
        """(file, node, field, handler id) of Strawberry fields."""
        found = {}
        for file, node in reversed(lineage):
            _, content = self.sources[file]
            for name, statement in self._members(file, node):
                if statement.type == "decorated_definition":
                    for decorator in statement.children:
                        if decorator.type != "decorator":
                            continue
                        expression = decorator.named_children[0]
                        matched, call = self._strawberry_origin(file, expression)
                        if matched:
                            definition = statement.child_by_field_name("definition")
                            found[name] = (
                                file,
                                decorator,
                                self._named(file, call, name, camel),
                                self._handler(file, definition),
                            )
                elif statement.type == "assignment":
                    value = statement.child_by_field_name("right")
                    if value is None:
                        if statement.child_by_field_name("type") is not None:
                            found[name] = (
                                file,
                                statement,
                                self._named(file, None, name, camel),
                                None,
                            )
                        continue
                    if value.type != "call":
                        continue
                    matched, call = self._strawberry_origin(file, value)
                    if not matched:
                        continue
                    keywords, _ = _keywords(
                        call.child_by_field_name("arguments"), content
                    )
                    found[name] = (
                        file,
                        statement,
                        self._named(file, call, name, camel),
                        self._function(file, keywords.get("resolver")),
                    )
        return found.values()

    def _graphene_fields(self, lineage, camel):
        """(file, node, field, handler id) of Graphene fields."""
        resolvers = {}
        for file, node in reversed(lineage):
            _, content = self.sources[file]
            for name, statement in self._members(file, node):
                inner = statement
                if statement.type == "decorated_definition":
                    inner = statement.child_by_field_name("definition")
                if inner.type == "function_definition" and name.startswith("resolve_"):
                    resolvers[name[len("resolve_") :]] = self._handler(file, inner)
        found = {}
        for file, node in reversed(lineage):
            _, content = self.sources[file]
            for name, statement in self._members(file, node):
                if statement.type != "assignment" or name.startswith("_"):
                    continue
                value = statement.child_by_field_name("right")
                if value is None or value.type != "call":
                    continue
                keywords, _ = _keywords(value.child_by_field_name("arguments"), content)
                handler = resolvers.get(name) or self._function(
                    file, keywords.get("resolver")
                )
                function = value.child_by_field_name("function")
                if handler is None and function.type == "attribute":
                    # CreateUser.Field(): the mutation class's mutate.
                    mutation = self._class(file, function.child_by_field_name("object"))
                    if mutation is not None:
                        for member, method in self._members(*mutation):
                            if member == "mutate":
                                if method.type == "decorated_definition":
                                    method = method.child_by_field_name("definition")
                                handler = self._handler(mutation[0], method)
                found[name] = (
                    file,
                    statement,
                    self._named(file, value, name, camel),
                    handler,
                )
        return found.values()

    def read(self):
        """(resolvers, declarations, unread) of the Python files."""
        resolvers, declared, unread = [], [], []
        for file, (tree, content) in self.sources.items():
            if not any(
                key in content for key in (b"strawberry", b"graphene", b"ariadne")
            ):
                continue
            imports = self._imports(file)
            if any(o.startswith("ariadne") for o in imports.values()):
                found = self._ariadne(file)
                resolvers += found[0]
                declared += found[1]
                unread += found[2]
            for call in _walk(tree.root_node):
                if call.type != "call":
                    continue
                library = _SCHEMAS.get(
                    _python_origin(
                        call.child_by_field_name("function"), imports, content
                    )
                )
                if library is None:
                    continue
                camel = not _camel_off(call, content)
                keywords, positional = _keywords(
                    call.child_by_field_name("arguments"), content
                )
                for index, (keyword, operation) in enumerate(_OPERATIONS):
                    value = keywords.get(keyword)
                    if value is None and index == 0 and positional:
                        value = positional[0]
                    if value is None or value.type == "none":
                        continue
                    roots = self._roots(file, value)
                    if roots is None:
                        unread.append(
                            Unread(
                                file,
                                value.start_point.row + 1,
                                "graphql",
                                "root_type_not_resolved",
                            )
                        )
                        continue
                    fields = []
                    for root_file, root in roots:
                        lineage = self._lineage(root_file, root)
                        fields += (
                            self._strawberry_fields(lineage, camel)
                            if library == "strawberry"
                            else self._graphene_fields(lineage, camel)
                        )
                    for field_file, node, field, handler in fields:
                        line = node.start_point.row + 1
                        if field is None:
                            unread.append(
                                Unread(field_file, line, "graphql", "field_not_literal")
                            )
                            continue
                        resolvers.append(
                            GraphqlResolver(
                                field_file,
                                line,
                                node.start_point.column,
                                handler,
                                operation,
                                field,
                                library,
                            )
                        )
        unread += dict.fromkeys(self.splat_bases)
        return list(dict.fromkeys(resolvers)), declared, unread

    def _ariadne(self, file):
        tree, content = self.sources[file]
        imports = self._imports(file)
        folder = Folder("python", tree.root_node, content)
        roots, counts = {}, {}
        resolvers, declared, unread = [], [], []
        for node in _walk(tree.root_node):
            if node.type != "assignment":
                continue
            left = node.child_by_field_name("left")
            value = node.child_by_field_name("right")
            if left.type != "identifier" or value is None:
                continue
            name = text(left, content)
            counts[name] = counts.get(name, 0) + 1
            if value.type != "call":
                continue
            origin = _python_origin(
                value.child_by_field_name("function"), imports, content
            )
            operation = _ARIADNE_ROOTS.get(origin)
            if origin == _ARIADNE_OBJECT:
                _, positional = _keywords(
                    value.child_by_field_name("arguments"), content
                )
                given = folder.evaluate(positional[0]) if positional else None
                operation = (
                    given if given in ("Query", "Mutation", "Subscription") else None
                )
            if operation is not None:
                roots[name] = operation
        roots = {name: op for name, op in roots.items() if counts[name] == 1}
        for node in _walk(tree.root_node):
            if node.type != "call":
                continue
            function = node.child_by_field_name("function")
            origin = _python_origin(function, imports, content)
            keywords, positional = _keywords(
                node.child_by_field_name("arguments"), content
            )
            if origin == _ARIADNE_GQL and positional and positional[0].type == "string":
                source = folder.evaluate(positional[0])
                found = schema_fields(source, file)
                offset = positional[0].start_point.row
                declared += [
                    GraphqlDeclaration(d.file, d.line + offset, d.operation, d.field)
                    for d in found[0]
                ]
                unread += found[1]
                continue
            if function.type != "attribute":
                continue
            owner = function.child_by_field_name("object")
            method = text(function.child_by_field_name("attribute"), content)
            operation = (
                roots.get(text(owner, content)) if owner.type == "identifier" else None
            )
            if (
                operation is None
                or method not in ("field", "set_field")
                or not positional
            ):
                continue
            field = folder.evaluate(positional[0])
            line = node.start_point.row + 1
            if positional[0].type != "string":
                unread.append(Unread(file, line, "graphql", "field_not_literal"))
                continue
            if method == "field":
                decorated = node.parent.parent if node.parent is not None else None
                handler = (
                    self._handler(file, decorated.child_by_field_name("definition"))
                    if decorated is not None
                    and decorated.type == "decorated_definition"
                    else None
                )
            else:
                handler = self._function(
                    file, positional[1] if len(positional) > 1 else None
                )
            resolvers.append(
                GraphqlResolver(
                    file,
                    line,
                    node.start_point.column,
                    handler,
                    operation,
                    field,
                    "ariadne",
                )
            )
        return resolvers, declared, unread
