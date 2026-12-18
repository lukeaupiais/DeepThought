"""The names pydantic writes and reads model fields under: a literal
alias given by ``Field(...)``, else the name the model's alias generator
gives (a name converter some plugin contributes, pydantic's own
``pydantic.alias_generators`` among them, run from the installed
library), else the attribute name."""

from deepthought.analysis.tools.service_contracts.contributions import (
    NameConverters,
    WireNames,
    name_converter,
)
from deepthought.analysis.tools.tree_sitter.tree_memo import (
    declaration_on_row,
    per_tree,
)

# Modules whose ``Field`` takes pydantic's alias arguments.
_FIELD_MODULES = ("pydantic", "pydantic.fields", "sqlmodel")
# pydantic's own alias generators, contributed as name converters.
CONVERTERS = NameConverters(
    "pydantic",
    tuple(
        f"pydantic.alias_generators.{name}"
        for name in ("to_camel", "to_pascal", "to_snake")
    ),
)
_ALIASES = {
    True: ("serialization_alias", "alias"),
    False: ("validation_alias", "alias"),
}


def _text(node, content):
    return content[node.start_byte : node.end_byte].decode(errors="replace")


def _imports(root, content):
    """{local name: (module, name)} of the module's ``from m import n``
    imports, and {local name: module} of its ``import m`` imports."""
    names, modules = {}, {}
    for statement in root.named_children:
        if statement.type == "import_from_statement":
            module = statement.child_by_field_name("module_name")
            if module is None:
                continue
            origin = _text(module, content)
            for item in statement.children_by_field_name("name"):
                if item.type == "aliased_import":
                    name = item.child_by_field_name("name")
                    alias = item.child_by_field_name("alias")
                    names[_text(alias, content)] = (origin, _text(name, content))
                else:
                    names[_text(item, content)] = (origin, _text(item, content))
        elif statement.type == "import_statement":
            for item in statement.named_children:
                if item.type == "aliased_import":
                    modules[_text(item.child_by_field_name("alias"), content)] = _text(
                        item.child_by_field_name("name"), content
                    )
                elif item.type == "dotted_name":
                    text = _text(item, content)
                    modules[text.split(".")[0]] = text.split(".")[0]
                    modules[text] = text
    return names, modules


def _refers(node, content, imports, modules, name):
    """Whether an expression names ``name`` of one of ``modules``."""
    names, imported = imports
    if node is None:
        return False
    if node.type == "identifier":
        return names.get(_text(node, content)) in {(m, name) for m in modules}
    if node.type == "attribute":
        owner = node.child_by_field_name("object")
        attribute = node.child_by_field_name("attribute")
        return (
            _text(attribute, content) == name
            and owner is not None
            and imported.get(_text(owner, content)) in modules
        )
    return False


def _reference(node, content, imports):
    """(module, name) an imported name or a module attribute stands for."""
    names, imported = imports
    if node.type == "identifier":
        return names.get(_text(node, content))
    if node.type == "attribute":
        owner = node.child_by_field_name("object")
        module = None if owner is None else imported.get(_text(owner, content))
        if module is not None:
            return module, _text(node.child_by_field_name("attribute"), content)
    return None


def _keywords(call, content):
    arguments = call.child_by_field_name("arguments")
    found = {}
    for argument in [] if arguments is None else arguments.named_children:
        if argument.type == "keyword_argument":
            found[_text(argument.child_by_field_name("name"), content)] = (
                argument.child_by_field_name("value")
            )
    return found


def _string(node, content):
    if node is None or node.type != "string":
        return None
    parts = [c for c in node.named_children if c.type == "interpolation"]
    if parts:
        return None
    return "".join(
        _text(c, content) for c in node.named_children if c.type == "string_content"
    )


_UNKNOWN = object()


def _generator(node, content, imports, sending):
    """The function a generator expression stands for when writing
    (``sending``) or reading: a contributed name converter, or _UNKNOWN."""
    if node is None:
        return None
    if node.type == "call" and _refers(
        node.child_by_field_name("function"),
        content,
        imports,
        ("pydantic",),
        "AliasGenerator",
    ):
        keywords = _keywords(node, content)
        arguments = node.child_by_field_name("arguments")
        positional = [
            a for a in arguments.named_children if a.type != "keyword_argument"
        ]
        chosen = (
            keywords.get("serialization_alias" if sending else "validation_alias")
            or keywords.get("alias")
            or (positional[0] if positional else None)
        )
        return None if chosen is None else _generator(chosen, content, imports, sending)
    reference = _reference(node, content, imports)
    found = None if reference is None else name_converter(*reference)
    return _UNKNOWN if found is None else found


def _config_generator(node, content):
    """The alias generator expression a class body or class keywords set,
    or None."""
    superclasses = node.child_by_field_name("superclasses")
    for argument in [] if superclasses is None else superclasses.named_children:
        if (
            argument.type == "keyword_argument"
            and _text(argument.child_by_field_name("name"), content)
            == "alias_generator"
        ):
            return argument.child_by_field_name("value")
    body = node.child_by_field_name("body")
    for statement in [] if body is None else body.named_children:
        if statement.type == "class_definition":
            if _text(statement.child_by_field_name("name"), content) == "Config":
                found = _assigned(statement.child_by_field_name("body"), content)
                if found is not None:
                    return found
            continue
        if statement.type != "expression_statement" or not statement.named_children:
            continue
        assignment = statement.named_children[0]
        left = assignment.child_by_field_name("left")
        right = assignment.child_by_field_name("right")
        if (
            assignment.type != "assignment"
            or left is None
            or right is None
            or _text(left, content) != "model_config"
        ):
            continue
        if right.type == "call":
            value = _keywords(right, content).get("alias_generator")
            if value is not None:
                return value
        elif right.type == "dictionary":
            for pair in right.named_children:
                if (
                    pair.type == "pair"
                    and _string(pair.child_by_field_name("key"), content)
                    == "alias_generator"
                ):
                    return pair.child_by_field_name("value")
    return None


def _assigned(body, content):
    for statement in [] if body is None else body.named_children:
        if statement.type == "expression_statement" and statement.named_children:
            assignment = statement.named_children[0]
            left = assignment.child_by_field_name("left")
            if (
                assignment.type == "assignment"
                and left is not None
                and _text(left, content) == "alias_generator"
            ):
                return assignment.child_by_field_name("right")
    return None


def _classes(tree, content):
    """{name: class} of the classes ``tree`` declares; for a name declared
    more than once, the first a walk that takes later statements first
    meets."""

    def classes():
        found = {}
        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            if node.type == "class_definition":
                found.setdefault(_text(node.child_by_field_name("name"), content), node)
            stack.extend(node.named_children)
        return found

    return per_tree(tree, "pydantic-classes", classes)


def _model_generator(node, content, classes, bases, seen=()):
    """(generator expression, content it is written in, imports of that
    file or None for this one) of a class: its own, else the first of its
    bases' (declared in the same file by name, or resolved by the index
    in another file), or None."""
    found = _config_generator(node, content)
    if found is not None:
        return found, content, None
    superclasses = node.child_by_field_name("superclasses")
    for base in [] if superclasses is None else superclasses.named_children:
        if base.type != "identifier":
            continue
        name = _text(base, content)
        parent = classes.get(name)
        if parent is not None and name not in seen and parent is not node:
            found = _model_generator(
                parent, content, classes, lambda: [], (*seen, name)
            )
            if found is not None:
                return found
    for tree, base_content, line, base_bases in bases():
        parent = declaration_on_row(tree, ("class_definition",), line - 1)
        if parent is None:
            continue
        found = _model_generator(
            parent, base_content, _classes(tree, base_content), base_bases
        )
        if found is not None:
            expression, written, imports = found
            return (
                expression,
                written,
                imports or _imports(tree.root_node, base_content),
            )
    return None


def _field_calls(statement, content, imports):
    """The ``Field(...)`` calls of an annotated attribute: its default, and
    those inside an ``Annotated[...]`` annotation."""
    assignment = statement.named_children[0]
    found = []
    for part in (
        assignment.child_by_field_name("right"),
        assignment.child_by_field_name("type"),
    ):
        stack = [] if part is None else [part]
        while stack:
            node = stack.pop()
            if node.type == "call" and _refers(
                node.child_by_field_name("function"),
                content,
                imports,
                _FIELD_MODULES,
                "Field",
            ):
                found.append(node)
                continue
            stack.extend(node.named_children)
    return found


def _uses_pydantic(imports):
    names, modules = imports
    return any(
        module.split(".")[0] in ("pydantic", "sqlmodel") for module, _ in names.values()
    ) or any(m.split(".")[0] in ("pydantic", "sqlmodel") for m in modules.values())


def rename(tree, content, line, members, sending, bases=lambda: []):
    """The members of the class named on ``line`` with the names pydantic
    writes (``sending``) or reads them under."""
    root = tree.root_node
    imports = _imports(root, content)
    node = declaration_on_row(tree, ("class_definition",), line - 1)
    if node is None:
        return members
    found = _model_generator(node, content, _classes(tree, content), bases)
    if found is None and not _uses_pydantic(imports):
        return members
    generator = None
    if found is not None:
        expression, written, base_imports = found
        generator = _generator(expression, written, base_imports or imports, sending)
    body = node.child_by_field_name("body")
    statements = {}
    for statement in [] if body is None else body.named_children:
        if statement.type == "expression_statement" and statement.named_children:
            statements[statement.start_point[0] + 1] = statement
    renamed = []
    for member, at, name, *where in members:
        if name is None or member is None:
            renamed.append((member, at, name, *where))
            continue
        given = None
        statement = statements.get(at)
        for call in (
            [] if statement is None else _field_calls(statement, content, imports)
        ):
            keywords = _keywords(call, content)
            for key in _ALIASES[sending]:
                given = given or _string(keywords.get(key), content)
        if given is not None:
            renamed.append((member, at, given, *where))
        elif generator is _UNKNOWN:
            continue
        elif generator is not None:
            renamed.append((member, at, generator(member), *where))
        else:
            renamed.append((member, at, name, *where))
    return renamed


WIRE_NAMES = WireNames(rename=rename)
