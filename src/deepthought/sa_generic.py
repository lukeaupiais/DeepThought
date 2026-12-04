"""Lookups of a model a generic Python class holds, bound to the models
the classes and calls using it name.

A generic repository (``class Repo[S, M]`` or ``class Repo(Generic[S, M])``)
takes the model as a value (``__init__(self, model: type[M])``), keeps it
(``self.model = model``) and queries it (``select(self.model)``): the query
names no model of its own. The model is named where the parameter is bound:
by a class extending the repository, directly or through generic bases
(``class Users(Repo[UserOut, User])``), or by a call constructing it
(``Repo(session, User)``). Every name is resolved through a SCIP index
(``deepthought.scip_calls.ScipReferences``); nothing is matched by name.
"""

from collections import defaultdict
from dataclasses import dataclass


@dataclass(frozen=True)
class GenericUse:
    """A binding of a generic class's model parameter that its lookups
    read or write through: from ``source_id`` (the binding class, or the
    function holding the constructing call; None for a file) in ``file``
    at ``line`` and UTF-8 byte ``column``, to the parsed class ``model``."""

    source_id: str | None
    file: str
    line: int
    column: int
    model: object
    writes: bool
    generic: str  # the generic class's name
    how: str  # "class" or "call"


def _text(node, content):
    return content[node.start_byte : node.end_byte].decode("utf-8", "replace")


def _parameters(node, content):
    """The type parameter names of a class: its own (``class C[S, M]``),
    else those ``Generic[...]`` among its bases lists, in order."""
    own = node.child_by_field_name("type_parameters")
    if own is not None:
        names = []
        for written in own.named_children:
            name = written
            while name is not None and name.type != "identifier":
                name = name.named_children[0] if name.named_children else None
            names.append(_text(name, content) if name is not None else None)
        return names
    bases = node.child_by_field_name("superclasses")
    for base in bases.named_children if bases is not None else ():
        if base.type != "subscript":
            continue
        value = base.child_by_field_name("value")
        if value is not None and _text(value, content).rsplit(".", 1)[-1] in (
            "Generic",
            "Protocol",
        ):
            return [
                _text(a, content) if a.type == "identifier" else None
                for a in base.children_by_field_name("subscript")
            ]
    return []


def _model_parameters(init, content, parameters):
    """(name, positional index or None, type parameter index) of each
    ``__init__`` parameter annotated ``type[P]`` (or ``Type[P]``) for a
    type parameter ``P`` of the class; positions leave out ``self``."""
    found, position, keyword_only = [], -1, False
    listed = init.child_by_field_name("parameters")
    for parameter in listed.named_children if listed is not None else ():
        if parameter.type in ("keyword_separator", "list_splat_pattern"):
            keyword_only = True
            continue
        if parameter.type in ("dictionary_splat_pattern", "comment"):
            continue
        position += 1
        if parameter.type not in ("typed_parameter", "typed_default_parameter"):
            continue
        name = parameter.child_by_field_name("name") or next(
            (c for c in parameter.named_children if c.type == "identifier"), None
        )
        annotation = parameter.child_by_field_name("type")
        written = annotation.named_children[0] if annotation is not None else None
        if (
            name is None
            or written is None
            or written.type not in ("subscript", "generic_type")
        ):
            continue
        index = _held_parameter(written, content, parameters)
        if index is not None:
            found.append(
                (
                    _text(name, content),
                    None if keyword_only else position - 1,
                    index,
                )
            )
    return found


def _held_parameter(written, content, parameters):
    """The index of the type parameter ``P`` a type written ``type[P]`` (or
    ``Type[P]``) holds, else None."""
    text = _text(written, content).replace(" ", "")
    for wrapper in ("type[", "Type[", "typing.Type["):
        if text.startswith(wrapper) and text.endswith("]"):
            inner = text[len(wrapper) : -1]
            return parameters.index(inner) if inner in parameters else None
    return None


def _class_attributes(body, content, parameters):
    """(name node, type parameter index) of each attribute a class body
    declares holding a type parameter's class (``model: type[M]``)."""
    for statement in body.named_children if body is not None else ():
        if statement.type != "expression_statement":
            continue
        for assignment in statement.named_children:
            if assignment.type != "assignment":
                continue
            left = assignment.child_by_field_name("left")
            annotation = assignment.child_by_field_name("type")
            written = (
                annotation.named_children[0]
                if annotation is not None and annotation.named_children
                else None
            )
            if left is None or left.type != "identifier" or written is None:
                continue
            index = _held_parameter(written, content, parameters)
            if index is not None:
                yield left, index


def _point(node):
    return node.start_point.row + 1, node.start_point.column


def generic_uses(python_trees, result, references, accesses):
    """The ``GenericUse`` of each binding of a generic class's model
    parameter that one of its lookups (``accesses``: the SQLAlchemy
    accesses of ``deepthought.data_contracts.extract_sqlalchemy``, those on
    ``self.<attribute>``) reads or writes through; and counts."""
    counts = {"lookups": 0, "lookups_unbound": 0, "classes": 0, "calls": 0}
    if references is None:
        return [], counts
    spans = {
        (d.file, d.line, d.column): d for d in result.definitions if d.kind == "Class"
    }
    functions = defaultdict(list)
    for d in result.definitions:
        functions[d.file].append(d)

    def declared(file, node, name=None):
        line, column = _point(node)
        found = references.declarations(file, line, column, name) or ()
        classes = [d for d in found if d.kind == "Class"]
        return classes[0] if len(classes) == 1 else None

    def written_class(file, node, content):
        # A model written as a name or a dotted name (``models.User``).
        if node.type == "attribute":
            node = node.child_by_field_name("attribute")
        if node is None or node.type != "identifier":
            return None
        return declared(file, node, _text(node, content))

    fields = {}  # SCIP symbol of the attribute: (generic class, index)
    inits = {}  # generic class: [(name, position, index)]
    parameters = {}  # class: its type parameter names
    bases = defaultdict(list)  # class: [(base class, [entries] or None)]
    nodes = []
    for file, content, tree in python_trees:
        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            stack.extend(node.named_children)
            if node.type == "call":
                nodes.append((file, content, node))
            if node.type != "class_definition":
                continue
            owner = spans.get((file, *_point(node)))
            if owner is None:
                continue
            names = _parameters(node, content)
            parameters[owner] = names
            listed = node.child_by_field_name("superclasses")
            for base in listed.named_children if listed is not None else ():
                written = (
                    base.child_by_field_name("value")
                    if base.type == "subscript"
                    else base
                )
                if written is None or written.type not in ("identifier", "attribute"):
                    continue
                target = written_class(file, written, content)
                if target is None:
                    continue
                if base.type != "subscript":
                    bases[owner].append((target, None))
                    continue
                entries = []
                for argument in base.children_by_field_name("subscript"):
                    text = _text(argument, content)
                    if argument.type == "identifier" and text in names:
                        entries.append(("parameter", names.index(text)))
                    else:
                        entries.append(written_class(file, argument, content))
                bases[owner].append((target, entries))
            body = node.child_by_field_name("body")
            # A class attribute holding the model (model: type[M]), which
            # the binding class sets or the base's type argument gives.
            for attribute, index in _class_attributes(body, content, names):
                line, column = _point(attribute)
                for symbol in references.defined(file, line, column) or ():
                    fields[symbol] = (owner, index)
            init = next(
                (
                    c
                    for c in (body.named_children if body is not None else ())
                    if c.type == "function_definition"
                    and _text(c.child_by_field_name("name"), content) == "__init__"
                ),
                None,
            )
            if init is None or not names:
                continue
            held = _model_parameters(init, content, names)
            if not held:
                continue
            inits[owner] = held
            by_name = {name: index for name, _, index in held}
            inner = [init.child_by_field_name("body")]
            while inner:
                statement = inner.pop()
                if statement is None:
                    continue
                inner.extend(statement.named_children)
                if statement.type != "assignment":
                    continue
                left = statement.child_by_field_name("left")
                right = statement.child_by_field_name("right")
                if (
                    left is None
                    or right is None
                    or left.type != "attribute"
                    or right.type != "identifier"
                    or _text(right, content) not in by_name
                ):
                    continue
                target = left.child_by_field_name("object")
                attribute = left.child_by_field_name("attribute")
                if target is None or _text(target, content) != "self":
                    continue
                line, column = _point(attribute)
                for symbol in references.defined(file, line, column) or ():
                    fields[symbol] = (owner, by_name[_text(right, content)])

    # The lookups of each generic class: (parameter index, writes).
    lookups = defaultdict(set)
    for access in accesses:
        if not access.model.startswith(("self.", "cls.")):
            continue
        symbols = references.symbols(
            access.file, access.model_line, access.model_column
        )
        held = [fields[s] for s in symbols or () if s in fields]
        if not held:
            continue
        counts["lookups"] += 1
        for owner, index in held:
            lookups[owner].add((index, access.writes))

    def bound(cls, generic, seen=()):
        """The entries ``cls`` gives ``generic``'s parameters (a class, a
        ("parameter", index) of ``cls``'s own, or None), else None."""
        if cls == generic:
            return [("parameter", i) for i in range(len(parameters.get(cls, ())))]
        if cls in seen:
            return None
        for base, entries in bases.get(cls, ()):
            inner = bound(base, generic, seen + (cls,))
            if inner is None:
                continue
            if entries is None:
                # A base given no type arguments: its own parameters stay
                # unbound.
                return [e if not isinstance(e, tuple) else None for e in inner]
            return [
                (entries[e[1]] if e[1] < len(entries) else None)
                if isinstance(e, tuple)
                else e
                for e in inner
            ]
        return None

    uses = []
    for cls in sorted(set(bases) | set(parameters), key=lambda d: d.id):
        for generic, wanted in sorted(lookups.items(), key=lambda kv: kv[0].id):
            if cls == generic:
                continue
            entries = bound(cls, generic)
            if not entries:
                continue
            for index, writes in sorted(wanted):
                model = entries[index] if index < len(entries) else None
                if model is None or isinstance(model, tuple):
                    continue
                counts["classes"] += 1
                uses.append(
                    GenericUse(
                        cls.id,
                        cls.file,
                        cls.line,
                        cls.column,
                        model,
                        writes,
                        generic.symbol.rsplit(".", 1)[-1],
                        "class",
                    )
                )
    # Calls constructing a generic class with a model argument.
    for file, content, node in nodes:
        function = node.child_by_field_name("function")
        if function is None or function.type not in ("identifier", "attribute"):
            continue
        constructed = written_class(file, function, content)
        if constructed is None or constructed not in inits:
            continue
        arguments = node.child_by_field_name("arguments")
        positional, keywords = [], {}
        for argument in arguments.named_children if arguments is not None else ():
            if argument.type == "keyword_argument":
                name = argument.child_by_field_name("name")
                value = argument.child_by_field_name("value")
                if name is not None and value is not None:
                    keywords[_text(name, content)] = value
            elif argument.type not in ("comment", "list_splat", "dictionary_splat"):
                positional.append(argument)
        line, column = _point(node)
        source = min(
            (
                d
                for d in functions.get(file, ())
                if (d.line, d.column) <= (line, column) <= (d.end_line, d.end_column)
            ),
            key=lambda d: (d.end_line - d.line, d.end_column - d.column),
            default=None,
        )
        for name, position, own in inits[constructed]:
            value = keywords.get(name)
            if value is None and position is not None and position < len(positional):
                value = positional[position]
            model = written_class(file, value, content) if value is not None else None
            if model is None:
                continue
            for generic, wanted in sorted(lookups.items(), key=lambda kv: kv[0].id):
                entries = bound(constructed, generic)
                if not entries:
                    continue
                for index, writes in sorted(wanted):
                    if index < len(entries) and entries[index] == ("parameter", own):
                        counts["calls"] += 1
                        uses.append(
                            GenericUse(
                                source.id if source is not None else None,
                                file,
                                line,
                                column,
                                model,
                                writes,
                                generic.symbol.rsplit(".", 1)[-1],
                                "call",
                            )
                        )
    counts["lookups_unbound"] = sum(
        1
        for generic in lookups
        if not any(u.generic == generic.symbol.rsplit(".", 1)[-1] for u in uses)
    )
    return uses, counts
