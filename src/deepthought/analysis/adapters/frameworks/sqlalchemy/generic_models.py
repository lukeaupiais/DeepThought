"""Lookups of a model a generic Python class holds, bound to the models
the classes and calls using it name.

A generic repository (``class Repo[S, M]`` or ``class Repo(Generic[S, M])``)
takes the model as a value (``__init__(self, model: type[M])``), keeps it
(``self.model = model``) and queries it (``select(self.model)``): the query
names no model of its own. The model is named where the parameter is bound:
by a class extending the repository, directly or through generic bases
(``class Users(Repo[UserOut, User])``), or by a call constructing it
(``Repo(session, User)``). Every name is resolved through a SCIP index
(``deepthought.analysis.tools.scip.calls.ScipReferences``); nothing is matched by name.

A bound repository is often used far from where it is bound: a property
returns it (``def users(self): return Repo(session, User)``), another
property returns that one, and a handler calls a method on it
(``self.users.create(...)``), or hands it to another object
(``Crud(self.users)``) whose methods call it through a field set from that
constructor parameter (``self.repo.create(...)``). Python code rarely
writes the bound type, so where a typed language's checker would carry it
the value is followed instead: a call's receiver is evaluated through the
functions and properties returning it (their return statements) to the
constructing call, and through a constructed object's ``__init__``
parameters to the fields its methods call. A call whose receiver holds a
bound repository reads or writes the model its method looks up (with the
method's own lookups and those of the methods it calls on ``self``); the
function making the call is linked, at the call.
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
    how: str  # "class", "call" or "value"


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
    """The ``GenericUse`` of each binding of a generic class's model parameter
    that one of its lookups (``accesses``: the SQLAlchemy accesses of
    ``deepthought.analysis.tools.data_contracts.tables.extract_sqlalchemy``,
    those on
    ``self.<attribute>``) reads or writes through; and counts."""
    counts = {
        "lookups": 0,
        "lookups_unbound": 0,
        "classes": 0,
        "calls": 0,
        "values": 0,
        "row_writes": 0,
    }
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
    bodies = {}  # (file, line, column) of a function: (file, content, node)
    init_parameters = {}  # class: names of its __init__ parameters
    held_fields = {}  # SCIP symbol of a self attribute: (class, parameter)
    assigned = defaultdict(list)  # (file, line, column) of a variable: values
    iterated = {}  # (file, line, column) of a loop variable: what it iterates
    row_parameters = defaultdict(set)  # parameter place: {(class, index)}
    mutations = []  # (file, content, variable node, method name node or None)
    limits = []  # (class, index, file, bound or type parameter node, content)
    parameters = {}  # class: its type parameter names
    bases = defaultdict(list)  # class: [(base class, [entries] or None)]
    nodes = []
    roots = {}
    for file, content, tree in python_trees:
        roots[file] = (tree.root_node, content)
        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            stack.extend(node.named_children)
            if node.type == "call":
                nodes.append((file, content, node))
            if node.type == "assignment":
                # ``row = self.model(...)``: an instance of the held model.
                left = node.child_by_field_name("left")
                right = node.child_by_field_name("right")
                if left is not None and right is not None and left.type == "identifier":
                    assigned[(file, *_point(left))].append((file, right, content))
            if node.type in ("assignment", "augmented_assignment"):
                # ``row.name = value``: the object's state changes.
                left = node.child_by_field_name("left")
                held = (
                    left.child_by_field_name("object")
                    if left is not None and left.type == "attribute"
                    else None
                )
                if held is not None and held.type == "identifier":
                    if _text(held, content) not in ("self", "cls"):
                        mutations.append((file, content, held, None))
            if node.type == "for_statement":
                left = node.child_by_field_name("left")
                right = node.child_by_field_name("right")
                if left is not None and right is not None and left.type == "identifier":
                    iterated[(file, *_point(left))] = (file, right, content)
            if node.type == "call":
                function = node.child_by_field_name("function")
                arguments = node.child_by_field_name("arguments")
                first = (
                    arguments.named_children[0]
                    if arguments is not None and arguments.named_children
                    else None
                )
                if (
                    function is not None
                    and function.type == "identifier"
                    and _text(function, content) == "setattr"
                    and first is not None
                    and first.type == "identifier"
                ):
                    # ``setattr(row, name, value)``.
                    mutations.append((file, content, first, None))
                elif function is not None and function.type == "attribute":
                    # ``row.update(...)``: a change where the method sets
                    # the object's own attributes.
                    held = function.child_by_field_name("object")
                    if held is not None and held.type == "identifier":
                        if _text(held, content) not in ("self", "cls"):
                            mutations.append(
                                (
                                    file,
                                    content,
                                    held,
                                    function.child_by_field_name("attribute"),
                                )
                            )
            if node.type == "function_definition":
                bodies[(file, *_point(node))] = (file, content, node)
                if (
                    node.parent is not None
                    and node.parent.type == "decorated_definition"
                ):
                    bodies[(file, *_point(node.parent))] = (file, content, node)
            if node.type != "class_definition":
                continue
            owner = spans.get((file, *_point(node)))
            if owner is None:
                continue
            names = _parameters(node, content)
            parameters[owner] = names
            for index, written in _parameter_bounds(node, content):
                limits.append((owner, index, file, written, content))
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
            # A method parameter typed as an instance of a type parameter
            # (``def update(self, row: M)``).
            for method in body.named_children if body is not None else ():
                if method.type == "decorated_definition":
                    method = method.child_by_field_name("definition")
                if method is None or method.type != "function_definition":
                    continue
                for name, index in _instance_parameters(method, content, names):
                    row_parameters[(file, *_point(name))].add((owner, index))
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
            if init is not None:
                listed = _parameter_names(init, content)
                init_parameters[owner] = listed
                for attribute, parameter in _self_assignments(init, content, listed):
                    line, column = _point(attribute)
                    # An attribute the class body declares is referenced,
                    # not defined, where __init__ sets it.
                    for symbol in (references.defined(file, line, column) or ()) + (
                        references.symbols(file, line, column) or ()
                    ):
                        held_fields[symbol] = (owner, parameter)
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
    own_lookups = defaultdict(set)  # function id: {(generic, index, writes)}
    # The class each type parameter is bound to (``class Repo[M: Base]``,
    # ``M = TypeVar("M", bound=Base)``): where the index cannot type a
    # method called on an instance of it, the method is looked up there.
    upper = {}
    for owner, index, file, written, content in limits:
        if written.type == "identifier":
            for place in references.definition_places(file, *_point(written)) or ():
                for inner_file, value, inner_content in assigned.get(place, ()):
                    bound_to = _typevar_bound(value, inner_content)
                    if bound_to is not None:
                        written, file, content = bound_to, inner_file, inner_content
        if written.type in ("identifier", "attribute"):
            cls = written_class(file, written, content)
            if cls is None and written.type == "identifier" and file in roots:
                # A bound the index leaves unresolved: the name the
                # module binds (its import or class statement).
                binding = _module_binding(*roots[file], _text(written, content))
                if binding is not None:
                    cls = declared(file, binding, _text(written, content))
            if cls is not None:
                upper[(owner, index)] = cls
    below = defaultdict(set)  # class: the classes listing it as a base
    for cls, listed in bases.items():
        for base, _ in listed:
            below[base].add(cls)

    def extending(cls):
        found, stack = [], [cls]
        while stack:
            current = stack.pop()
            if current in found:
                continue
            found.append(current)
            stack.extend(sorted(below.get(current, ()), key=lambda d: d.id))
        return found

    rows = _Rows(references, functions, bodies, fields, parameters, assigned)
    rows.iterated = iterated
    rows.parameters_held = row_parameters
    for access in accesses:
        if access.how == "instance":
            # session.add(row) where row holds instances of the held model:
            # made by it (``self.model(...)``), fetched by a query of it, or
            # returned by a method of the class doing either.
            held = rows.variable(access.file, access.model_line, access.model_column)
        elif access.model.startswith(("self.", "cls.")):
            held = {
                fields[s]
                for s in references.symbols(
                    access.file, access.model_line, access.model_column
                )
                or ()
                if s in fields
            }
        else:
            continue
        if not held:
            continue
        counts["lookups"] += 1
        for owner, index in held:
            lookups[owner].add((index, access.writes))
            own_lookups[access.caller_id].add((owner, index, access.writes))
    # A change to the state of such an instance (``row.name = value``,
    # ``setattr(row, ...)``, a method setting its own attributes) writes the
    # model, whichever method fetched it.
    for file, content, variable, method in mutations:
        held = rows.variable(file, *_point(variable))
        if not held:
            continue
        if method is not None:
            called = [
                d
                for d in references.declarations(
                    file, *_point(method), _text(method, content)
                )
                or ()
                if d.kind != "Class"
            ]
            if not called and not references.symbols(file, *_point(method)):
                # Not typed at all (a method of a type parameter's
                # instance): looked up on the parameter's bound and the
                # classes extending it, one of which the instance is.
                called = [
                    _member(functions, bases, cls, _text(method, content))
                    for h in held
                    if h in upper
                    for cls in extending(upper[h])
                ]
            if not any(d is not None and rows.mutates(d) for d in called):
                continue
        line, column = _point(variable)
        caller = min(
            (
                d
                for d in functions.get(file, ())
                if d.kind != "Class"
                and (d.line, d.column) <= (line, column) <= (d.end_line, d.end_column)
            ),
            key=lambda d: (d.end_line - d.line, d.end_column - d.column),
            default=None,
        )
        counts["row_writes"] += 1
        for owner, index in held:
            lookups[owner].add((index, True))
            own_lookups[caller.id if caller is not None else None].add(
                (owner, index, True)
            )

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
    uses += _value_uses(
        nodes,
        result,
        references,
        functions,
        bodies,
        assigned,
        inits,
        init_parameters,
        held_fields,
        own_lookups,
        lookups,
        bound,
        bases,
        written_class,
        counts,
    )
    counts["lookups_unbound"] = sum(
        1
        for generic in lookups
        if not any(u.generic == generic.symbol.rsplit(".", 1)[-1] for u in uses)
    )
    return uses, counts


def _parameter_bounds(node, content):
    """(index, node) of each type parameter of a class: its bound where the
    class declares one (``class C[M: Base]``), else the parameter's name
    in ``Generic[...]`` (whose ``TypeVar`` may declare it)."""
    own = node.child_by_field_name("type_parameters")
    if own is not None:
        for index, written in enumerate(own.named_children):
            inner = written
            while inner is not None and inner.type == "type":
                inner = inner.named_children[0] if inner.named_children else None
            if inner is not None and inner.type == "constrained_type":
                limit = inner.named_children[-1]
                while limit is not None and limit.type == "type":
                    limit = limit.named_children[0] if limit.named_children else None
                if limit is not None:
                    yield index, limit
        return
    bases = node.child_by_field_name("superclasses")
    for base in bases.named_children if bases is not None else ():
        if base.type != "subscript":
            continue
        value = base.child_by_field_name("value")
        if value is None or _text(value, content).rsplit(".", 1)[-1] not in (
            "Generic",
            "Protocol",
        ):
            continue
        for index, argument in enumerate(base.children_by_field_name("subscript")):
            if argument.type == "identifier":
                yield index, argument
        return


def _module_binding(root, content, name):
    """The name node a module's own top-level import or class statement
    binds ``name`` at, else None."""
    for statement in root.named_children:
        if statement.type == "class_definition":
            written = statement.child_by_field_name("name")
            if written is not None and _text(written, content) == name:
                return written
        if statement.type != "import_from_statement":
            continue
        for imported in statement.children_by_field_name("name"):
            written = imported
            if imported.type == "aliased_import":
                written = imported.child_by_field_name("alias")
            if written is None:
                continue
            if _text(written, content) == name:
                if written.type == "dotted_name" and written.named_children:
                    written = written.named_children[-1]
                return written
    return None


def _typevar_bound(value, content):
    """The ``bound=`` of a ``TypeVar(...)`` call, else None."""
    if value.type != "call":
        return None
    arguments = value.child_by_field_name("arguments")
    for argument in arguments.named_children if arguments is not None else ():
        if argument.type != "keyword_argument":
            continue
        name = argument.child_by_field_name("name")
        if name is not None and _text(name, content) == "bound":
            written = argument.child_by_field_name("value")
            if written is not None and written.type == "string":
                return None
            return written
    return None


def _bare_type(written, content):
    """The name a type annotation names, without ``None`` alternatives
    (``M | None``, ``Optional[M]``) or quotes, else None."""
    text = _text(written, content).replace(" ", "").strip("'\"")
    for wrapper in ("Optional[", "typing.Optional["):
        if text.startswith(wrapper) and text.endswith("]"):
            text = text[len(wrapper) : -1]
    parts = [p for p in text.split("|") if p != "None"]
    return parts[0] if len(parts) == 1 else None


def _instance_parameters(function, content, names):
    """(name node, index) of each parameter of a method typed as an
    instance of one of its class's type parameters ``names``."""
    listed = function.child_by_field_name("parameters")
    for parameter in listed.named_children if listed is not None else ():
        if parameter.type not in ("typed_parameter", "typed_default_parameter"):
            continue
        name = parameter.child_by_field_name("name") or next(
            (c for c in parameter.named_children if c.type == "identifier"), None
        )
        written = parameter.child_by_field_name("type")
        if name is None or written is None:
            continue
        bare = _bare_type(written, content)
        if bare in names:
            yield name, names.index(bare)


class _Rows:
    """Where a value holds instances (rows) of a model a generic class
    holds: made from it (``self.model(...)``), fetched by a query naming it
    (``db.query(self.model).get(key)``), returned by a method of the class
    that makes or fetches them (by its return statements, or typed as the
    type parameter: ``def one(self, key) -> M``), a parameter typed as the
    type parameter, or a loop over any of these. Each is followed as a
    value: a variable through what is assigned to it, a call on ``self``
    through the method's returns."""

    def __init__(self, references, functions, bodies, fields, parameters, assigned):
        self.references = references
        self.functions = functions
        self.bodies = bodies
        self.fields = fields
        self.parameters = parameters
        self.assigned = assigned
        self.iterated = {}
        self.parameters_held = {}
        self.memo = {}
        self.changes = {}

    def variable(self, file, line, column, depth=0):
        found = set()
        for place in self.references.definition_places(file, line, column) or ():
            if place in self.memo:
                found |= self.memo[place]
                continue
            self.memo[place] = set()
            held = set(self.parameters_held.get(place, ()))
            sources = list(self.assigned.get(place, ()))
            if place in self.iterated:
                sources.append(self.iterated[place])
            for inner_file, value, content in sources:
                held |= self.expression(inner_file, value, content, depth + 1)
            self.memo[place] = held
            found |= held
        return found

    def expression(self, file, node, content, depth=0):
        if depth > _DEPTH:
            return set()
        if node.type == "identifier":
            return self.variable(file, *_point(node), depth)
        found = set()
        for attribute in _held_attributes(node, content):
            for symbol in self.references.symbols(file, *_point(attribute)) or ():
                if symbol in self.fields:
                    found.add(self.fields[symbol])
        stack = [node]
        while stack:
            current = stack.pop()
            if current.type in ("lambda", "function_definition"):
                continue
            stack.extend(current.named_children)
            if current.type != "call":
                continue
            function = current.child_by_field_name("function")
            if function is None or function.type != "attribute":
                continue
            receiver = function.child_by_field_name("object")
            name = function.child_by_field_name("attribute")
            if receiver is None or name is None:
                continue
            called = [
                d
                for d in self.references.declarations(
                    file, *_point(name), _text(name, content)
                )
                or ()
                if d.kind != "Class"
            ]
            if receiver.type == "identifier" and _text(receiver, content) in (
                "self",
                "cls",
            ):
                for definition in called:
                    found |= self.returned(definition, depth + 1)
                continue
            if receiver.type == "identifier":
                # A query held in a variable (``q.filter(...).first()``).
                found |= self.variable(file, *_point(receiver), depth + 1)
            if not called:
                # A library call handed a query held in a variable
                # (``session.execute(q)``) returns its rows.
                arguments = current.child_by_field_name("arguments")
                for argument in (
                    arguments.named_children if arguments is not None else ()
                ):
                    if argument.type == "identifier":
                        found |= self.variable(file, *_point(argument), depth + 1)
        return found

    def owner(self, definition):
        inside = [
            d
            for d in self.functions.get(definition.file, ())
            if d.kind == "Class"
            and (d.line, d.column) < (definition.line, definition.column)
            and (definition.end_line, definition.end_column)
            <= (d.end_line, d.end_column)
        ]
        return max(inside, key=lambda d: (d.line, d.column), default=None)

    def returned(self, definition, depth):
        held = self.bodies.get((definition.file, definition.line, definition.column))
        if held is None or depth > _DEPTH:
            return set()
        file, content, node = held
        found = set()
        written = node.child_by_field_name("return_type")
        cls = self.owner(definition)
        names = self.parameters.get(cls, ()) if cls is not None else ()
        if written is not None and _bare_type(written, content) in names:
            found.add((cls, names.index(_bare_type(written, content))))
        for expression in _returns(node):
            found |= self.expression(file, expression, content, depth + 1)
        return found

    def mutates(self, definition, depth=0):
        """Whether a method sets its own object's attributes (``self.x =``,
        ``setattr(self, ...)``, ``self.__init__(...)``), directly or through
        another method it calls on ``self``."""
        key = definition.id
        if key in self.changes:
            return self.changes[key]
        self.changes[key] = False
        held = self.bodies.get((definition.file, definition.line, definition.column))
        if held is None or depth > 2:
            return False
        file, content, node = held
        changes = False
        stack = [node.child_by_field_name("body")]
        while stack and not changes:
            current = stack.pop()
            if current is None or current.type in (
                "function_definition",
                "class_definition",
                "lambda",
            ):
                continue
            stack.extend(current.named_children)
            if current.type in ("assignment", "augmented_assignment"):
                left = current.child_by_field_name("left")
                target = (
                    left.child_by_field_name("object")
                    if left is not None and left.type == "attribute"
                    else None
                )
                changes = target is not None and _text(target, content) == "self"
            elif current.type == "call":
                function = current.child_by_field_name("function")
                arguments = current.child_by_field_name("arguments")
                if function is None:
                    continue
                if function.type == "identifier" and _text(function, content) == (
                    "setattr"
                ):
                    first = (
                        arguments.named_children[0]
                        if arguments is not None and arguments.named_children
                        else None
                    )
                    changes = first is not None and _text(first, content) == "self"
                elif function.type == "attribute":
                    receiver = function.child_by_field_name("object")
                    name = function.child_by_field_name("attribute")
                    if receiver is None or _text(receiver, content) != "self":
                        continue
                    if _text(name, content) == "__init__":
                        changes = True
                        continue
                    changes = any(
                        self.mutates(d, depth + 1)
                        for d in self.references.declarations(
                            file, *_point(name), _text(name, content)
                        )
                        or ()
                        if d.kind != "Class"
                    )
        self.changes[key] = changes
        return changes


def _member(functions, bases, cls, name, seen=()):
    """The method ``name`` of the parsed class ``cls``, else of its bases in
    order, as Python looks it up."""
    if cls in seen:
        return None
    inside = [
        d
        for d in functions.get(cls.file, ())
        if d.kind != "Class"
        and (cls.line, cls.column) < (d.line, d.column)
        and (d.end_line, d.end_column) <= (cls.end_line, cls.end_column)
        and d.symbol.rsplit(".", 1)[-1] == name
    ]
    if inside:
        return min(inside, key=lambda d: (d.line, d.column))
    for base, _ in bases.get(cls, ()):
        found = _member(functions, bases, base, name, seen + (cls,))
        if found is not None:
            return found
    return None


def _parameter_names(function, content):
    """The parameter names of a method, without its first (``self``)."""
    names = []
    listed = function.child_by_field_name("parameters")
    for parameter in listed.named_children if listed is not None else ():
        if parameter.type == "identifier":
            names.append(_text(parameter, content))
            continue
        name = parameter.child_by_field_name("name") or next(
            (c for c in parameter.named_children if c.type == "identifier"), None
        )
        if name is not None and parameter.type in (
            "typed_parameter",
            "default_parameter",
            "typed_default_parameter",
        ):
            names.append(_text(name, content))
    return names[1:]


def _self_assignments(function, content, parameters):
    """(attribute node, parameter name) of each ``self.x = p`` in a method's
    body for one of its ``parameters``."""
    stack = [function.child_by_field_name("body")]
    while stack:
        node = stack.pop()
        if node is None:
            continue
        if node.type in ("function_definition", "class_definition", "lambda"):
            continue
        stack.extend(node.named_children)
        if node.type != "assignment":
            continue
        left = node.child_by_field_name("left")
        right = node.child_by_field_name("right")
        if (
            left is None
            or right is None
            or left.type != "attribute"
            or right.type != "identifier"
            or _text(right, content) not in parameters
        ):
            continue
        target = left.child_by_field_name("object")
        if target is not None and _text(target, content) == "self":
            yield left.child_by_field_name("attribute"), _text(right, content)


def _held_attributes(node, content):
    """The attribute names of each ``self.x``/``cls.x`` written in an
    expression, outside nested functions."""
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type in ("lambda", "function_definition"):
            continue
        if current.type == "attribute":
            owner = current.child_by_field_name("object")
            if owner is not None and _text(owner, content) in ("self", "cls"):
                yield current.child_by_field_name("attribute")
                continue
        stack.extend(current.named_children)


def _returns(function):
    """The expressions a function's own return statements return."""
    stack = [function.child_by_field_name("body")]
    while stack:
        node = stack.pop()
        if node is None:
            continue
        if node.type in ("function_definition", "class_definition", "lambda"):
            continue
        if node.type == "return_statement":
            if node.named_children:
                yield node.named_children[0]
            continue
        stack.extend(node.named_children)


def _calls(function):
    """The call nodes of a function's own body."""
    stack = [function.child_by_field_name("body")]
    while stack:
        node = stack.pop()
        if node is None:
            continue
        if node.type in ("function_definition", "class_definition", "lambda"):
            continue
        if node.type == "call":
            yield node
        stack.extend(node.named_children)


_DEPTH = 6


def _value_uses(
    nodes,
    result,
    references,
    functions,
    bodies,
    assigned,
    inits,
    init_parameters,
    held_fields,
    own_lookups,
    lookups,
    bound,
    bases,
    written_class,
    counts,
):
    """``GenericUse`` ("value") of each call whose receiver holds a bound
    repository, directly or through a field of an object it was handed to
    (see the module's docstring)."""
    counts["values"] = 0
    if not lookups:
        return []

    def resolved(file, node, content):
        """The parsed declarations a name node resolves to."""
        if node.type == "attribute":
            node = node.child_by_field_name("attribute")
        if node is None or node.type != "identifier":
            return ()
        line, column = _point(node)
        return references.declarations(file, line, column, _text(node, content)) or ()

    def body(definition):
        return bodies.get((definition.file, definition.line, definition.column))

    def kinds(definition, depth=0, seen=()):
        """{(generic, index, writes)} a method looks up, with the methods it
        calls on ``self``."""
        found = set(own_lookups.get(definition.id, ()))
        held = body(definition)
        if held is None or depth > 3 or definition.id in seen:
            return found
        file, content, node = held
        for call in _calls(node):
            function = call.child_by_field_name("function")
            receiver = (
                function.child_by_field_name("object")
                if function is not None and function.type == "attribute"
                else None
            )
            if receiver is None or _text(receiver, content) != "self":
                continue
            for inner in resolved(file, function, content):
                if inner.kind != "Class":
                    found |= kinds(inner, depth + 1, seen + (definition.id,))
        return found

    def member(cls, name):
        # A receiver whose class the value flow found, though the index
        # could not type it, looks its method up as Python does.
        return _member(functions, bases, cls, name)

    def methods_of(file, function, content, value):
        """The methods a call ``x.name(...)`` on ``value`` runs."""
        found = [m for m in resolved(file, function, content) if m.kind != "Class"]
        if found:
            return found
        name = function.child_by_field_name("attribute")
        if name is None:
            return []
        method = member(value[0], _text(name, content))
        return [method] if method is not None else []

    memo = {}

    def values(file, node, content, depth=0):
        """The objects an expression can hold: (class, {(generic, index):
        model}, {__init__ parameter: (file, argument node, content)})."""
        key = (file, node.start_byte, node.end_byte)
        if key in memo:
            return memo[key]
        memo[key] = []
        if depth > _DEPTH:
            return []
        found = []
        if node.type == "parenthesized_expression" and node.named_children:
            found = values(file, node.named_children[0], content, depth + 1)
        elif node.type == "call":
            function = node.child_by_field_name("function")
            if function is not None and function.type == "subscript":
                # A generic class given type arguments: Crud[A, B](...).
                function = function.child_by_field_name("value")
            if function is not None and function.type in ("identifier", "attribute"):
                for target in resolved(file, function, content):
                    if target.kind == "Class":
                        found.append(constructed(file, node, content, target))
                    else:
                        found += returned(target, depth)
        elif node.type in ("identifier", "attribute"):
            for target in resolved(file, node, content):
                if target.kind != "Class":
                    found += returned(target, depth)
            # A variable: the values assigned to it (``users = Crud(User)``).
            name = (
                node.child_by_field_name("attribute")
                if node.type == "attribute"
                else node
            )
            if name is not None and name.type == "identifier":
                for place in references.definition_places(file, *_point(name)) or ():
                    for inner_file, value, inner_content in assigned.get(place, ()):
                        found += values(inner_file, value, inner_content, depth + 1)
        memo[key] = found
        return found

    def returned(definition, depth):
        held = body(definition)
        if held is None:
            return []
        file, content, node = held
        found = []
        for expression in _returns(node):
            found += values(file, expression, content, depth + 1)
        return found

    def constructed(file, call, content, cls):
        arguments = call.child_by_field_name("arguments")
        positional, keywords = [], {}
        for argument in arguments.named_children if arguments is not None else ():
            if argument.type == "keyword_argument":
                name = argument.child_by_field_name("name")
                value = argument.child_by_field_name("value")
                if name is not None and value is not None:
                    keywords[_text(name, content)] = value
            elif argument.type not in ("comment", "list_splat", "dictionary_splat"):
                positional.append(argument)
        given = {}
        for position, name in enumerate(init_parameters.get(cls, ())):
            value = keywords.get(name)
            if value is None and position < len(positional):
                value = positional[position]
            if value is not None:
                given[name] = (file, value, content)
        models = {}
        for generic in lookups:
            entries = bound(cls, generic)
            if not entries:
                continue
            for index, entry in enumerate(entries):
                if isinstance(entry, tuple):
                    for name, _, own in inits.get(cls, ()):
                        if own == entry[1] and name in given:
                            model = written_class(*given[name][:2], given[name][2])
                            if model is not None:
                                models[(generic, index)] = model
                elif entry is not None:
                    models[(generic, index)] = entry
        return cls, models, given

    def reached(method, value, depth=0):
        """{(model, writes, generic)} a call of ``method`` on ``value`` looks
        up, directly or through fields set from its constructor."""
        cls, models, given = value
        found = set()
        for generic, index, writes in kinds(method):
            model = models.get((generic, index))
            if model is not None:
                found.add((model, writes, generic))
        held = body(method)
        if held is None or depth > 2 or not given:
            return found
        file, content, node = held
        for call in _calls(node):
            function = call.child_by_field_name("function")
            if function is None or function.type != "attribute":
                continue
            receiver = function.child_by_field_name("object")
            if receiver is None or receiver.type != "attribute":
                continue
            owner = receiver.child_by_field_name("object")
            field = receiver.child_by_field_name("attribute")
            if owner is None or field is None or _text(owner, content) != "self":
                continue
            line, column = _point(field)
            parameters = {
                held_fields[s]
                for s in references.symbols(file, line, column) or ()
                if s in held_fields
            }
            for _, parameter in parameters:
                if parameter not in given:
                    continue
                inner_file, argument, inner_content = given[parameter]
                for inner in values(inner_file, argument, inner_content):
                    for target in methods_of(file, function, content, inner):
                        found |= reached(target, inner, depth + 1)
        return found

    uses = []
    for file, content, node in nodes:
        function = node.child_by_field_name("function")
        if function is None or function.type != "attribute":
            continue
        receiver = function.child_by_field_name("object")
        if receiver is None or _text(receiver, content) in ("self", "cls"):
            continue
        held = values(file, receiver, content)
        if not held:
            continue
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
        found = set()
        for value in held:
            for method in methods_of(file, function, content, value):
                found |= reached(method, value)
        for model, writes, generic in sorted(found, key=lambda f: (f[0].id, f[1])):
            counts["values"] += 1
            uses.append(
                GenericUse(
                    source.id if source is not None else None,
                    file,
                    line,
                    column,
                    model,
                    writes,
                    generic.symbol.rsplit(".", 1)[-1],
                    "value",
                )
            )
    return uses
